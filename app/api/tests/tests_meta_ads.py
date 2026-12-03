import io
import json
import urllib.error
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.core.cache import cache
from django.core.management import call_command

from api.tests.tests_commissions import Base
from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Account, Contact, Group, Transaction, TransactionStatus, TransactionType
from apps.integrations.models import MetaAdsConfig
from apps.sales.models import Sale, SaleStatus
from apps.users.models import Role, User


class Response:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.data


def charge(transaction_id, event_time, cents, currency='BRL'):
    return {'event_time': event_time, 'event_type': 'ad_account_billing_charge', 'extra_data': json.dumps({
        'currency': currency, 'new_value': cents, 'transaction_id': transaction_id, 'action': 67, 'type': 'payment_amount'})}


def insight(campaign, name, spend, impressions, clicks, leads=0, conversations=0, month='2026-11'):
    actions = [{'action_type': 'lead', 'value': str(leads)}, {'action_type': 'onsite_conversion.lead_grouped', 'value': str(leads)}]
    if conversations:  # messaging actions come only with the attribution windows
        actions.append({'action_type': 'onsite_conversion.messaging_conversation_started_7d', '7d_click': str(conversations)})
    return {'campaign_id': campaign, 'campaign_name': name, 'spend': spend, 'impressions': str(impressions),
            'clicks': str(clicks), 'actions': actions, 'date_start': f'{month}-01', 'date_stop': f'{month}-28'}


class FakeMeta:
    """Answers the Graph API: `pages` of activities (linked by paging.next), insights (`monthly` when time_increment)."""

    def __init__(self):
        self.pages, self.insights, self.monthly, self.error, self.calls = [[]], [], [], None, []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append(url)
        if self.error:
            body = json.dumps({'error': {'message': self.error, 'code': 190}}).encode()
            raise urllib.error.HTTPError(url, 400, 'Bad Request', {}, io.BytesIO(body))
        parsed, query = urlparse(url), parse_qs(urlparse(url).query)
        assert query['access_token'] == ['token']
        if parsed.path.endswith('/activities'):
            page = int(query.get('page', ['1'])[0])
            paging = {'paging': {'next': f'{url.split("?")[0]}?page={page + 1}&access_token=token'}} if page < len(self.pages) else {}
            return Response({'data': self.pages[page - 1], **paging})
        assert parsed.path.endswith('/insights')
        return Response({'data': self.monthly if 'time_increment' in query else self.insights})


class MetaAdsBase(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.expense = finance.create_subgroup_service(name='Marketing', group=Group.VARIABLE_COSTS)
        self.card = Account.objects.create(company=self.company, name='Cartão')
        self.meta = Contact.objects.create(name='Meta')
        self.config = MetaAdsConfig.objects.create(
            pk=1, access_token='token', ad_account_id='1234', company=self.company, account=self.card,
            subgroup=self.expense, contact=self.meta, tax_rate=Decimal('12.15'), start_date=date(2026, 11, 1))
        self.fake = FakeMeta()
        patcher = patch('urllib.request.urlopen', self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def sync(self):
        return self.api('post', '/integrations/meta-ads/sync')


class MetaChargesTests(MetaAdsBase):
    def test_creates_a_realized_outflow_per_charge(self):
        self.fake.pages = [[charge('1-1', '2026-12-01T01:30:00+0000', 200322), {'event_type': 'ad_account_update_status'}]]

        r = self.sync()

        self.assertEqual((r.status_code, r.json()), (200, {'created': 1}))
        tx = Transaction.objects.get(meta_charge_id='1-1')
        self.assertEqual(tx.amount, Decimal('2280.27'))  # 2.003,22 / (1 - 12,15%): the taxes are inside the card total
        self.assertEqual(tx.date, date(2026, 11, 30))  # 01:30 UTC is still the 30th in São Paulo
        self.assertEqual((tx.type, tx.status, tx.notes), (TransactionType.OUTFLOW, TransactionStatus.REALIZED, 'Cobrança Meta Ads'))
        self.assertEqual((tx.company, tx.account, tx.subgroup, tx.contact), (self.company, self.card, self.expense, self.meta))
        self.assertTrue(self.fake.calls[0].startswith('https://graph.facebook.com/v25.0/act_1234/activities?'))
        config = MetaAdsConfig.get()
        self.assertIsNotNone(config.last_sync_at)
        self.assertEqual(config.last_error, '')

    def test_duplicated_charge_and_second_run_create_nothing_more(self):
        self.fake.pages = [[charge('1-1', '2026-12-01T12:00:00+0000', 10000), charge('1-1', '2026-12-01T12:00:00+0000', 10000)]]

        self.assertEqual(self.sync().json(), {'created': 1})
        self.assertEqual(self.sync().json(), {'created': 0})
        self.assertEqual(Transaction.objects.exclude(meta_charge_id='').count(), 1)

    def test_old_and_foreign_currency_charges_are_ignored(self):
        self.fake.pages = [[charge('1-1', '2026-10-31T12:00:00+0000', 10000), charge('1-2', '2026-12-01T12:00:00+0000', 10000, 'USD'),
                            charge('1-3', '2026-11-01T02:00:00+0000', 10000), charge('1-4', '2026-11-01T04:00:00+0000', 10000)]]

        self.assertEqual(self.sync().json(), {'created': 1})  # 1-3 is Oct 31 23:00 in São Paulo
        self.assertEqual(Transaction.objects.get(meta_charge_id='1-4').date, date(2026, 11, 1))

    def test_follows_pagination(self):
        self.fake.pages = [[charge('1-1', '2026-12-01T12:00:00+0000', 10000)], [charge('1-2', '2026-12-02T12:00:00+0000', 10000)]]

        self.assertEqual(self.sync().json(), {'created': 2})

    def test_rereads_a_window_before_the_last_sync(self):
        self.sync()
        MetaAdsConfig.objects.filter(pk=1).update(last_sync_at='2026-12-10T12:00:00Z')

        self.sync()

        self.assertIn('since=2026-12-07', self.fake.calls[-1])

    def test_not_configured(self):
        MetaAdsConfig.objects.filter(pk=1).update(subgroup=None)

        r = self.sync()

        self.assertEqual((r.status_code, r.json()['detail']), (400, ['Configure a integração com o Meta Ads']))

    def test_meta_error_is_stored_and_returned(self):
        self.fake.error = 'Invalid OAuth access token.'

        r = self.sync()

        self.assertEqual((r.status_code, r.json()['detail']), (400, ['Meta Ads: Invalid OAuth access token.']))
        self.assertEqual(MetaAdsConfig.get().last_error, 'Meta Ads: Invalid OAuth access token.')

    def test_command_runs_without_config_and_with_it(self):
        out = StringIO()
        MetaAdsConfig.objects.filter(pk=1).update(access_token='')
        call_command('sync_meta_ads', stdout=out)
        self.assertIn('not configured', out.getvalue())
        self.assertEqual(self.fake.calls, [])

        MetaAdsConfig.objects.filter(pk=1).update(access_token='token')
        self.fake.pages = [[charge('1-1', '2026-12-01T12:00:00+0000', 10000)]]
        out = StringIO()
        call_command('sync_meta_ads', stdout=out)
        self.assertIn('created: 1', out.getvalue())


class MetaAdsConfigTests(MetaAdsBase):
    def body(self, **values):
        return {'access_token': None, 'ad_account_id': 'act_1', 'company_id': self.company.pk, 'account_id': self.card.pk,
                'subgroup_id': self.expense.pk, 'contact_id': None, 'tax_rate': '10', 'start_date': '2026-11-01', **values}

    def test_get_never_returns_the_token(self):
        r = self.api('get', '/integrations/meta-ads')

        self.assertEqual(r.status_code, 200)
        self.assertNotIn('token', json.dumps(r.json()).replace('has_token', ''))
        self.assertTrue(r.json()['has_token'])
        self.assertEqual((r.json()['company_name'], r.json()['account_name'], r.json()['contact_name']), ('A', 'Cartão', 'Meta'))

    def test_put_keeps_the_token_when_empty(self):
        r = self.api('put', '/integrations/meta-ads', self.body(access_token=''))

        self.assertEqual((r.status_code, r.json()['contact_id'], r.json()['tax_rate']), (200, None, '10'))
        self.assertEqual(MetaAdsConfig.get().access_token, 'token')

        self.api('put', '/integrations/meta-ads', self.body(access_token=' new '))
        self.assertEqual(MetaAdsConfig.get().access_token, 'new')

    def test_put_rejects_bad_tax_and_references(self):
        for body in (self.body(tax_rate='100'), self.body(tax_rate='-1'), self.body(subgroup_id=999999), self.body(company_id=999999)):
            self.assertEqual(self.api('put', '/integrations/meta-ads', body).status_code, 400, body)

    def test_config_needs_the_users_permission(self):
        finance_user = User.objects.create_user(email='fin@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        finance_user.companies.add(self.company)

        self.assertEqual(self.api('get', '/integrations/meta-ads', user=finance_user).status_code, 403)
        self.assertEqual(self.sync().status_code, 200)


class TrafficTests(MetaAdsBase):
    def setUp(self):
        super().setUp()
        self.fake.insights = [insight('1', 'Leads', '300.50', 10000, 200, leads=10, conversations=5),
                              insight('2', 'WhatsApp', '700.00', 20000, 400, leads=0, conversations=20)]
        self.fake.monthly = [insight('1', 'Leads', '100.00', 4000, 80, leads=4, month='2026-10'),
                             insight('1', 'Leads', '200.50', 6000, 120, leads=6, conversations=5),
                             insight('2', 'WhatsApp', '700.00', 20000, 400, conversations=20)]
        Transaction.objects.all().delete()
        Sale.objects.all().delete()
        Sale.objects.create(company=self.company, date=date(2026, 11, 5), amount=Decimal('3000'))
        Sale.objects.create(company=self.company, date=date(2026, 11, 20), amount=Decimal('1000'))
        Sale.objects.create(company=self.company, date=date(2026, 11, 21), amount=Decimal('9999'), status=SaleStatus.CANCELED)
        Sale.objects.create(company=self.company, date=date(2026, 10, 3), amount=Decimal('500'))
        Transaction.objects.create(company=self.company, subgroup=self.expense, date=date(2026, 11, 7), amount=Decimal('1122.00'),
                                   type=TransactionType.OUTFLOW, status=TransactionStatus.REALIZED, meta_charge_id='1-1')

    def summary(self, query='start=2026-10-01&end=2026-11-30', user=None):
        return self.api('get', f'/traffic/summary?{query}', user=user)

    def test_totals_campaigns_and_months(self):
        r = self.summary()

        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual(data['totals'], {
            'spend': '1000.50', 'impressions': 30000, 'clicks': 600, 'leads': 10, 'conversations': 25, 'cost_per_lead': '100.05',
            'sales_count': 3, 'sales_amount': '4500.00', 'roas': '4.50', 'cost_per_sale': '333.50', 'charged': '1122.00'})
        self.assertEqual([c['name'] for c in data['campaigns']], ['WhatsApp', 'Leads'])
        self.assertEqual(data['campaigns'][0], {'id': '2', 'name': 'WhatsApp', 'spend': '700.00', 'impressions': 20000,
                                                'clicks': 400, 'leads': 0, 'conversations': 20, 'cost_per_lead': None})
        self.assertEqual(data['months'], [
            {'month': '2026-10', 'spend': '100.00', 'leads': 4, 'conversations': 0, 'sales_count': 1, 'sales_amount': '500.00', 'roas': '5.00'},
            {'month': '2026-11', 'spend': '900.50', 'leads': 6, 'conversations': 25, 'sales_count': 2, 'sales_amount': '4000.00', 'roas': '4.44'},
        ])

    def test_company_filter_applies_to_sales_and_charges_only(self):
        company = Company.objects.create(name='B', cnpj='11222333000181')

        totals = self.summary(f'start=2026-10-01&end=2026-11-30&company_id={company.pk}').json()['totals']

        self.assertEqual((totals['spend'], totals['sales_count'], totals['charged'], totals['roas']), ('1000.50', 0, '0', '0.00'))
        self.assertIsNone(totals['cost_per_sale'])

    def test_zero_divisions_are_null(self):
        self.fake.insights = self.fake.monthly = []

        data = self.summary().json()

        self.assertEqual((data['totals']['spend'], data['totals']['roas'], data['totals']['cost_per_lead']), ('0', None, None))
        self.assertEqual(data['campaigns'], [])
        self.assertIsNone(data['months'][0]['roas'])

    def test_meta_responses_are_cached(self):
        self.summary()
        calls = len(self.fake.calls)

        self.summary()

        self.assertEqual(len(self.fake.calls), calls)

    def test_defaults_to_the_current_month_and_checks_the_period(self):
        self.assertEqual(self.summary('').status_code, 200)
        self.assertEqual(self.summary('start=2026-11-30&end=2026-11-01').status_code, 400)

    def test_not_configured(self):
        MetaAdsConfig.objects.filter(pk=1).update(access_token='')

        r = self.summary()

        self.assertEqual((r.status_code, r.json()['detail']), (400, ['Configure a integração com o Meta Ads']))

    def test_permissions(self):
        for role, status in ((Role.FINANCE, 200), (Role.MANAGER, 200), (Role.ACCOUNTANT, 403), (Role.LEGAL, 403), (Role.SELLER, 403)):
            user = User.objects.create_user(email=f'{role}@test.com', password='Str@ngPassw8rd2026', role=role)
            user.companies.add(self.company)
            with self.subTest(role=role):
                self.assertEqual(self.summary(user=user).status_code, status)
