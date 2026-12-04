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
from django.test import SimpleTestCase

from api.tests.tests_commissions import Base
from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Account, Contact, Group, Transaction, TransactionStatus, TransactionType
from apps.integrations.meta_ads import extract_ad_id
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
        self.ads = {}  # ad id -> campaign {id, name}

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
        if 'ids' in query:  # like Meta: one unknown id fails the whole call
            ids = query['ids'][0].split(',')
            assert len(ids) <= 50
            if any(i not in self.ads for i in ids):
                body = json.dumps({'error': {'message': 'Object does not exist', 'code': 100}}).encode()
                raise urllib.error.HTTPError(url, 400, 'Bad Request', {}, io.BytesIO(body))
            return Response({i: {'campaign': self.ads[i], 'id': i} for i in ids})
        assert parsed.path.endswith('/insights')
        return Response({'data': self.monthly if 'time_increment' in query else self.insights})


AD_1, AD_2, AD_GONE = '120212345678901001', '120212345678901002', '120212345678901999'


class ExtractAdIdTests(SimpleTestCase):
    def test_extract_ad_id(self):
        for utm, expected in (
            ('Criativo 03--120212345678901234', '120212345678901234'),  # `{{ad.name}}--{{ad.id}}`
            ('Criativo 03--120212345678901234  ', '120212345678901234'),
            ('Criativo%2003--120212345678901234', '120212345678901234'),  # URL-encoded
            ('Criativo+03--120212345678901234', '120212345678901234'),
            ('120212345678901234-video', '120212345678901234'),  # typed by hand: lone long number anywhere
            ('video-120212345678901234', '120212345678901234'),
            ('Criativo 2026', ''), ('Criativo 03', ''), ('x--12345', ''), ('', ''), (None, ''),
        ):
            with self.subTest(utm=utm):
                self.assertEqual(extract_ad_id(utm), expected)  # type:ignore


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
        self.fake.ads = {AD_1: {'id': '1', 'name': 'Leads'}, AD_2: {'id': '2', 'name': 'WhatsApp'}}
        for day, amount, extra in (
            (date(2026, 11, 5), '3000', {'fbclid': 'f1', 'ad_id': AD_1}),
            (date(2026, 11, 20), '1000', {'fbclid': 'f2'}),  # click without a known ad
            (date(2026, 11, 21), '9999', {'ad_id': AD_1, 'status': SaleStatus.CANCELED}),
            (date(2026, 10, 3), '500', {'ad_id': AD_2}),
            (date(2026, 11, 25), '2000', {}),  # organic
            (date(2026, 11, 26), '700', {'ad_id': AD_GONE}),  # Meta does not return the ad
        ):
            Sale.objects.create(company=self.company, date=day, amount=Decimal(amount), **extra)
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
            'sales_count': 4, 'sales_amount': '5200.00', 'roas': '5.20', 'cost_per_sale': '250.12', 'charged': '1122.00',
            'all_sales_count': 5, 'all_sales_amount': '7200.00', 'all_roas': '7.20'})
        self.assertEqual([c['name'] for c in data['campaigns']], ['WhatsApp', 'Leads', 'Sem anúncio identificado'])
        self.assertEqual(data['campaigns'][0], {'id': '2', 'name': 'WhatsApp', 'spend': '700.00', 'impressions': 20000,
                                                'clicks': 400, 'leads': 0, 'conversations': 20, 'cost_per_lead': None,
                                                'sales_count': 1, 'sales_amount': '500.00'})
        self.assertEqual((data['campaigns'][1]['sales_count'], data['campaigns'][1]['sales_amount']), (1, '3000.00'))
        self.assertEqual(data['campaigns'][2], {'id': '', 'name': 'Sem anúncio identificado', 'spend': '0', 'impressions': 0,
                                                'clicks': 0, 'leads': 0, 'conversations': 0, 'cost_per_lead': None,
                                                'sales_count': 2, 'sales_amount': '1700.00'})  # the click-only sale + the gone ad
        self.assertEqual(data['months'], [
            {'month': '2026-10', 'spend': '100.00', 'leads': 4, 'conversations': 0, 'sales_count': 1, 'sales_amount': '500.00', 'roas': '5.00'},
            {'month': '2026-11', 'spend': '900.50', 'leads': 6, 'conversations': 25, 'sales_count': 3, 'sales_amount': '4700.00', 'roas': '5.22'},
        ])

    def test_no_unidentified_row_without_such_sales(self):
        Sale.objects.filter(ad_id=AD_GONE).delete()
        Sale.objects.filter(fbclid='f2').delete()

        names = [c['name'] for c in self.summary().json()['campaigns']]

        self.assertEqual(names, ['WhatsApp', 'Leads'])

    def test_campaign_with_sales_but_no_spend_in_the_period_is_listed(self):
        self.fake.insights = [insight('2', 'WhatsApp', '700.00', 20000, 400, conversations=20)]

        campaigns = self.summary().json()['campaigns']

        self.assertEqual([(c['name'], c['spend'], c['sales_count']) for c in campaigns],
                         [('WhatsApp', '700.00', 1), ('Leads', '0', 1), ('Sem anúncio identificado', '0', 2)])

    def test_ad_campaigns_are_cached_and_asked_in_one_call(self):
        self.summary()
        ad_calls = [u for u in self.fake.calls if 'ids=' in u]

        self.assertIn('fields=campaign%7Bid%2Cname%7D', ad_calls[0])
        self.assertEqual(urlparse(ad_calls[0]).path, '/v25.0/')
        self.assertEqual(sorted(parse_qs(urlparse(ad_calls[0]).query)['ids'][0].split(',')), sorted([AD_1, AD_2, AD_GONE]))
        self.assertEqual(len(ad_calls), 1 + 3)  # one for the batch (fails on the gone ad), then one per ad
        before = len(self.fake.calls)

        self.summary()

        self.assertEqual(len(self.fake.calls), before)  # the gone ad is remembered too

    def test_company_filter_applies_to_sales_and_charges_only(self):
        company = Company.objects.create(name='B', cnpj='11222333000181')

        totals = self.summary(f'start=2026-10-01&end=2026-11-30&company_id={company.pk}').json()['totals']

        self.assertEqual((totals['spend'], totals['sales_count'], totals['charged'], totals['roas']), ('1000.50', 0, '0', '0.00'))
        self.assertEqual((totals['all_sales_count'], totals['all_roas']), (0, '0.00'))
        self.assertIsNone(totals['cost_per_sale'])

    def test_sales_list_matches_every_count(self):
        data = self.summary().json()
        sales = data['sales']

        self.assertEqual([s['date'] for s in sales], sorted((s['date'] for s in sales), reverse=True))
        self.assertEqual(set(sales[0]), {'id', 'date', 'contact_name', 'amount', 'is_traffic', 'campaign_id', 'campaign_name', 'month'})
        self.assertEqual(len(sales), data['totals']['all_sales_count'])
        self.assertEqual(sum(Decimal(s['amount']) for s in sales), Decimal(data['totals']['all_sales_amount']))
        traffic = [s for s in sales if s['is_traffic']]
        self.assertEqual((len(traffic), sum(Decimal(s['amount']) for s in traffic)),
                         (data['totals']['sales_count'], Decimal(data['totals']['sales_amount'])))
        for c in data['campaigns']:
            mine = [s for s in traffic if s['campaign_id'] == c['id']]
            self.assertEqual((len(mine), sum(Decimal(s['amount']) for s in mine)), (c['sales_count'], Decimal(c['sales_amount'])), c['name'])
        for m in data['months']:
            mine = [s for s in traffic if s['month'] == m['month']]
            self.assertEqual((len(mine), sum(Decimal(s['amount']) for s in mine)), (m['sales_count'], Decimal(m['sales_amount'])), m['month'])

    def test_sales_list_campaigns(self):
        by_amount = {s['amount']: s for s in self.summary().json()['sales']}

        self.assertEqual((by_amount['3000.00']['campaign_id'], by_amount['3000.00']['campaign_name']), ('1', 'Leads'))
        self.assertEqual((by_amount['2000.00']['is_traffic'], by_amount['2000.00']['campaign_id'], by_amount['2000.00']['campaign_name']),
                         (False, '', ''))
        for amount in ('1000.00', '700.00'):  # click without a known ad / ad Meta does not return
            self.assertEqual((by_amount[amount]['is_traffic'], by_amount[amount]['campaign_id'], by_amount[amount]['campaign_name']),
                             (True, '', 'Sem anúncio identificado'))
        self.assertNotIn('9999.00', by_amount)

    def test_charges_list_sums_to_charged_and_skips_other_transactions(self):
        Transaction.objects.create(company=self.company, subgroup=self.expense, date=date(2026, 11, 8), amount=Decimal('50.00'),
                                   type=TransactionType.OUTFLOW, status=TransactionStatus.REALIZED)

        data = self.summary().json()

        self.assertEqual([c['amount'] for c in data['charges']], ['1122.00'])
        self.assertEqual(set(data['charges'][0]), {'id', 'date', 'amount'})
        self.assertEqual(data['totals']['charged'], '1122.00')

    def test_company_filter_applies_to_both_lists(self):
        company = Company.objects.create(name='B', cnpj='11222333000181')

        data = self.summary(f'start=2026-10-01&end=2026-11-30&company_id={company.pk}').json()

        self.assertEqual((data['sales'], data['charges']), ([], []))

    def test_zero_divisions_are_null(self):
        self.fake.insights = self.fake.monthly = []
        Sale.objects.all().delete()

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
