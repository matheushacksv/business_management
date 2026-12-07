import importlib
from datetime import date
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from ninja_jwt.tokens import AccessToken

from api.tests import tests_commissions
from apps.companies.models import Company
from apps.finance import selectors, services
from apps.finance.models import Account, Group, Transaction, TransactionStatus, TransactionType
from apps.users.models import User

NOV, DEC, JAN = date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1)


class CompetenceTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.auth = {'Authorization': f'Bearer {AccessToken.for_user(self.admin)}'}  # type:ignore
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.account = Account.objects.create(company=self.company, name='Banco')
        self.revenue = services.create_subgroup_service(name='Vendas', group=Group.OPERATING_REVENUE)

    def create(self, day=date(2026, 11, 20), **extra):
        return services.create_transaction_service(
            user=self.admin, company_id=self.company.pk, subgroup_id=self.revenue.pk, date=day,
            amount=Decimal('100'), type=TransactionType.INFLOW, **extra)

    def api(self, method, path, body=None):
        return getattr(self.client, method)(f'/api{path}', data=body, content_type='application/json', headers=self.auth)

    def test_backfill_sets_first_day_of_the_date_month(self):
        tx = self.create(date(2026, 11, 20))
        Transaction.objects.filter(pk=tx.pk).update(competence=date(2000, 1, 1))
        migration = importlib.import_module('apps.finance.migrations.0034_transaction_competence')
        with connection.cursor() as cursor:
            cursor.execute(migration.BACKFILL_SQL[0])
        tx.refresh_from_db()
        self.assertEqual(tx.competence, NOV)

    def test_create_defaults_to_the_date_month_and_api_returns_it(self):
        r = self.api('post', '/transaction', {
            'company_id': self.company.pk, 'subgroup_id': self.revenue.pk, 'date': '2026-11-20', 'amount': '100', 'type': 'inflow'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['competence'], '2026-11-01')
        self.assertEqual(self.api('get', f'/transaction/{r.json()["id"]}').json()['competence'], '2026-11-01')

    def test_explicit_competence_wins_and_is_normalized_to_the_first_day(self):
        tx = self.create(competence=date(2026, 10, 17))
        self.assertEqual(tx.competence, date(2026, 10, 1))
        r = self.api('patch', f'/transaction/{tx.pk}', {'date': '2026-12-05', 'competence': '2027-02-10'})
        self.assertEqual((r.json()['date'], r.json()['competence']), ('2026-12-05', '2027-02-01'))

    def test_planned_date_change_moves_competence(self):
        tx = self.create()
        r = self.api('patch', f'/transaction/{tx.pk}', {'date': '2026-12-05'})
        self.assertEqual(r.json()['competence'], '2026-12-01')

    def test_realizing_keeps_competence_while_the_date_changes(self):
        tx = self.create()
        r = self.api('patch', f'/transaction/{tx.pk}', {'status': 'realized', 'date': '2027-01-05'})
        self.assertEqual((r.json()['date'], r.json()['competence']), ('2027-01-05', '2026-11-01'))
        r = self.api('patch', f'/transaction/{tx.pk}', {'date': '2027-02-09'})  # realized: later changes keep it too
        self.assertEqual(r.json()['competence'], '2026-11-01')

    def test_bulk_realize_keeps_competence_and_planned_shift_moves_it(self):
        paid, moved, set_ = self.create(), self.create(), self.create()
        r = self.api('post', '/transaction/bulk-update', {'ids': [paid.pk], 'status': 'realized', 'date': '2027-01-05'})
        self.assertEqual(r.status_code, 200, r.content)
        self.api('post', '/transaction/bulk-update', {'ids': [moved.pk], 'shift_days': 30})
        self.api('post', '/transaction/bulk-update', {'ids': [set_.pk], 'competence': '2026-09-15'})
        paid.refresh_from_db(), moved.refresh_from_db(), set_.refresh_from_db()
        self.assertEqual((paid.date, paid.competence), (date(2027, 1, 5), NOV))
        self.assertEqual((moved.date, moved.competence), (date(2026, 12, 20), DEC))
        self.assertEqual(set_.competence, date(2026, 9, 1))

    def test_split_keeps_competence_on_both_parts(self):
        tx = self.create()
        r = self.api('post', f'/transaction/{tx.pk}/split', {'amount': '40', 'date': '2027-01-05', 'paid': True, 'rest_date': '2027-01-20'})
        self.assertEqual(r.status_code, 200, r.content)
        part, rest = r.json()
        self.assertEqual((part['date'], part['competence'], part['status']), ('2027-01-05', '2026-11-01', 'realized'))
        self.assertEqual((rest['date'], rest['competence']), ('2027-01-20', '2026-11-01'))

    def test_list_filters_and_orders_by_competence(self):
        late = self.create(date(2027, 1, 5), competence=NOV)
        self.create(date(2026, 12, 5))
        ids = lambda q: [t['id'] for t in self.api('get', f'/transaction?{q}').json()['items']]  # noqa: E731
        self.assertEqual(ids('competence_from=2026-11-01&competence_to=2026-11-01'), [late.pk])
        self.assertEqual(ids('date_from=2027-01-01&date_to=2027-01-31'), [late.pk])
        self.assertEqual(ids('competence_from=2026-12-01&competence_to=2026-12-01&ordering=-competence').count(late.pk), 0)

    def test_dre_by_competence_and_cash_flow_by_date(self):
        tx = self.create()
        self.api('patch', f'/transaction/{tx.pk}', {'status': 'realized', 'date': '2027-01-05'})
        revenue = lambda year: selectors.dre_selector(user=self.admin, year=year)['lines']  # noqa: E731
        line = lambda year: next(l for l in revenue(year) if l['key'] == 'group:operating_revenue')['months']  # noqa: E731
        self.assertEqual(line(2026)[10], Decimal('100'))  # November
        self.assertEqual(line(2027)[0], Decimal('0'))
        flow = selectors.cash_flow_selector(user=self.admin, start=NOV, end=date(2027, 1, 31))['periods']
        self.assertEqual([(p['period'], p['inflow']) for p in flow], [(NOV, Decimal('0')), (DEC, Decimal('0')), (JAN, Decimal('100'))])


class PaymentCompetenceTests(tests_commissions.Base):
    def test_commission_payment_is_dated_on_payment_and_competent_in_the_sales_month(self):
        a = self.add(self.matheus, 'advisor', percent='5')
        r = self.api('post', '/commission/pay', {'ids': [a['id']], 'date': '2026-11-10', 'month': '2026-11-01',
                                                 'subgroup_id': self.subgroup.pk})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()[0]['date'], r.json()[0]['competence']), ('2026-11-10', '2026-10-01'))

    def test_commission_payment_without_month_uses_the_commission_sales_month(self):
        a = self.add(self.matheus, 'advisor', percent='5')
        r = self.api('post', '/commission/pay', {'ids': [a['id']], 'date': '2026-12-03', 'subgroup_id': self.subgroup.pk})
        self.assertEqual((r.json()[0]['date'], r.json()[0]['competence']), ('2026-12-03', '2026-10-01'))

    def test_salary_and_adjustment_payments(self):
        from apps.sales.models import Salesperson
        Salesperson.objects.filter(pk=self.matheus.pk).update(monthly_salary=Decimal('3000'))
        r = self.api('post', '/salary/pay', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01', 'date': '2026-12-02',
                                             'company_id': self.company.pk, 'subgroup_id': self.subgroup.pk})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['date'], r.json()['competence']), ('2026-12-02', '2026-10-01'))
        self.api('post', '/adjustment', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01', 'description': 'Bônus',
                                         'amount': '800', 'kind': 'bonus'})
        r = self.api('post', '/adjustment/pay', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01', 'date': '2026-12-02',
                                                 'company_id': self.company.pk, 'subgroup_id': self.subgroup.pk})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()[0]['date'], r.json()[0]['competence']), ('2026-12-02', '2026-10-01'))
