from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase

from api.tests.tests_attachment import auth_for
from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Group, Transaction
from apps.finance.selectors import dre_selector
from apps.users.models import Role, User


class InvestmentTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.other = Company.objects.create(name='B', cnpj='11222333000181')
        self.account = finance.create_account_service(user=self.admin, company_id=self.company.pk, name='Banco')

    def api(self, method, path, body=None, user=None):
        return getattr(self.client, method)(f'/api{path}', data=body, content_type='application/json',
                                            headers=auth_for(user or self.admin))

    def create(self, **extra):
        r = self.api('post', '/investment', {'company_id': self.company.pk, 'institution': 'XP', 'kind': 'cdb', **extra})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def move(self, inv, kind, amount, day, **extra):
        return self.api('post', f'/investment/{inv["id"]}/movements',
                        {'date': day, 'kind': kind, 'amount': amount, **extra})

    def test_position_and_cash_legs_out_of_dre(self):
        inv = self.create()
        self.assertEqual(self.move(inv, 'application', '10000', '2026-01-10', account_id=self.account.pk).status_code, 201)
        self.move(inv, 'balance', '10300', '2026-06-30')
        self.move(inv, 'redemption', '3000', '2026-07-05', account_id=self.account.pk)
        self.assertEqual(self.move(inv, 'redemption', '99999', '2026-07-06').status_code, 400)
        got = self.api('get', f'/investment/{inv["id"]}').json()
        self.assertEqual((Decimal(got['balance']), Decimal(got['yield_amount']), Decimal(got['yield_percent'])),
                         (Decimal('7300'), Decimal('300'), Decimal('4.29')))
        legs = Transaction.objects.order_by('date')
        self.assertEqual([(t.type, t.amount, t.subgroup.group) for t in legs],
                         [('outflow', Decimal('10000'), Group.TRANSFER), ('inflow', Decimal('3000'), Group.TRANSFER)])
        dre = dre_selector(user=self.admin, year=2026)
        self.assertTrue(all(sum(Decimal(v) for v in line['months']) == 0 for line in dre['lines']))
        # the leg is changed through the investment only
        self.assertEqual(self.api('delete', f'/transaction/{legs[0].pk}').status_code, 400)
        movement = self.api('get', f'/investment/{inv["id"]}/movements').json()[-1]
        self.assertEqual(self.api('delete', f'/investment-movement/{movement["id"]}').status_code, 204)
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(self.api('delete', f'/investment/{inv["id"]}').status_code, 400)  # still has movements

    def test_personal_has_no_cash_leg_and_filters(self):
        inv = self.create(holder='personal', institution='Nubank')
        self.assertEqual(self.move(inv, 'application', '500', '2026-02-01', account_id=self.account.pk).status_code, 400)
        self.assertEqual(self.move(inv, 'application', '500', '2026-02-01').status_code, 201)
        self.assertEqual(Transaction.objects.count(), 0)
        self.create()
        self.assertEqual([i['institution'] for i in self.api('get', '/investment?holder=personal').json()], ['Nubank'])
        self.assertEqual(len(self.api('get', '/investment?as_of=2026-01-01').json()), 2)
        self.assertEqual(Decimal(self.api('get', '/investment?holder=personal&as_of=2026-01-01').json()[0]['balance']), 0)

    def test_profit_distribution_moves_company_cash(self):
        inv = self.create(holder='profit')
        self.assertEqual(self.move(inv, 'application', '20000', '2026-11-20', account_id=self.account.pk).status_code, 201)
        self.move(inv, 'balance', '20500', '2026-11-30')
        got = self.api('get', f'/investment/{inv["id"]}').json()
        self.assertEqual((Decimal(got['balance']), Decimal(got['yield_amount'])), (Decimal('20500'), Decimal('500')))
        self.assertEqual(Transaction.objects.get().subgroup.group, Group.TRANSFER)

    def test_company_reserve_moves_company_cash(self):
        inv = self.create(holder='reserve')
        self.assertEqual(self.move(inv, 'application', '5000', '2026-11-20', account_id=self.account.pk).status_code, 201)
        self.assertEqual(Transaction.objects.get().subgroup.group, Group.TRANSFER)
        self.assertEqual([i['institution'] for i in self.api('get', '/investment?holder=reserve').json()], [inv['institution']])

    def test_profit_applications_split_yield_and_cash_redemption_preserves_it(self):
        inv = self.create()
        self.move(inv, 'application', '30000', '2026-10-07')
        profit = self.move(inv, 'application', '10000', '2026-11-04').json()
        self.assertFalse(profit['profit'])
        self.assertTrue(self.api('patch', f'/investment-movement/{profit["id"]}', {'profit': True}).json()['profit'])
        self.move(inv, 'balance', '40800', '2026-11-30')  # +2%: shared by both
        got = self.api('get', f'/investment/{inv["id"]}').json()
        self.assertEqual((Decimal(got['balance']), Decimal(got['profit_balance'])), (Decimal('40800'), Decimal('10200')))
        redemption = self.move(inv, 'redemption', '20400', '2026-12-01').json()
        self.assertFalse(redemption['profit'])
        got = self.api('get', f'/investment/{inv["id"]}').json()
        self.assertEqual((Decimal(got['balance']), Decimal(got['profit_balance'])), (Decimal('20400'), Decimal('10200')))
        balance = next(m for m in self.api('get', f'/investment/{inv["id"]}/movements').json() if m['kind'] == 'balance')
        r = self.api('patch', f'/investment-movement/{balance["id"]}', {'profit': True})
        self.assertEqual((r.status_code, r.json()['detail']), (400, ['Só aplicação ou resgate é de caixa ou de lucros']))

    def test_profit_redemption_reduces_profit_and_excess_uses_cash(self):
        inv = self.create()
        self.move(inv, 'application', '30000', '2026-10-07')
        profit = self.move(inv, 'application', '10000', '2026-11-04').json()
        self.api('patch', f'/investment-movement/{profit["id"]}', {'profit': True})
        redemption = self.move(inv, 'redemption', '2000', '2026-12-01').json()
        self.assertTrue(self.api('patch', f'/investment-movement/{redemption["id"]}', {'profit': True}).json()['profit'])
        got = self.api('get', f'/investment/{inv["id"]}').json()
        self.assertEqual((Decimal(got['balance']), Decimal(got['profit_balance'])), (Decimal('38000'), Decimal('8000')))
        excess = self.move(inv, 'redemption', '9000', '2026-12-02').json()
        self.api('patch', f'/investment-movement/{excess["id"]}', {'profit': True})
        got = self.api('get', f'/investment/{inv["id"]}').json()
        self.assertEqual((Decimal(got['balance']), Decimal(got['profit_balance'])), (Decimal('29000'), Decimal('0')))

    def test_cash_redemption_uses_profit_only_after_company_cash(self):
        inv = self.create()
        self.move(inv, 'application', '100', '2026-10-07')
        profit = self.move(inv, 'application', '100', '2026-11-04').json()
        self.api('patch', f'/investment-movement/{profit["id"]}', {'profit': True})
        self.move(inv, 'redemption', '150', '2026-12-01')  # 100 of cash, then 50 of profit
        got = self.api('get', f'/investment/{inv["id"]}').json()
        self.assertEqual((Decimal(got['balance']), Decimal(got['profit_balance'])), (Decimal('50'), Decimal('50')))
        self.move(inv, 'redemption', '50', '2026-12-02')
        got = self.api('get', f'/investment/{inv["id"]}').json()
        self.assertEqual((Decimal(got['balance']), Decimal(got['profit_balance'])), (Decimal('0'), Decimal('0')))

    def test_redemption_profit_patch_checks_role_and_company(self):
        inv = self.create()
        self.move(inv, 'application', '100', '2026-10-07')
        redemption = self.move(inv, 'redemption', '20', '2026-12-01').json()
        path = f'/investment-movement/{redemption["id"]}'
        finance = User.objects.create_user(email='finance@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        finance.companies.add(self.company)
        outsider = User.objects.create_user(email='outsider@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        outsider.companies.add(self.other)
        reader = User.objects.create_user(email='reader@test.com', password='Str@ngPassw8rd2026', role=Role.MANAGER)
        reader.companies.add(self.company)
        self.assertEqual(self.api('patch', path, {'profit': True}, user=reader).status_code, 403)
        self.assertEqual(self.api('patch', path, {'profit': True}, user=outsider).status_code, 404)
        r = self.api('patch', path, {'profit': True}, user=finance)
        self.assertEqual((r.status_code, r.json()['profit']), (200, True))

    def test_scoped_by_company_and_role(self):
        self.create()
        legal = User.objects.create_user(email='j@test.com', password='Str@ngPassw8rd2026', role=Role.LEGAL)
        self.assertEqual(self.api('get', '/investment', user=legal).status_code, 403)
        manager = User.objects.create_user(email='g@test.com', password='Str@ngPassw8rd2026', role=Role.MANAGER)
        manager.companies.add(self.other)
        self.assertEqual(self.api('get', '/investment', user=manager).json(), [])
        self.assertEqual(self.api('post', '/investment', {'company_id': self.other.pk, 'institution': 'X'}, user=manager).status_code, 403)

    def test_audit_targets(self):
        inv = self.create()
        self.move(inv, 'application', '100', '2026-01-10')
        feed = self.api('get', '/history/feed?target=movement').json()
        self.assertEqual([e['target'] for e in feed['items']], ['movement'])
        self.assertEqual(len(self.api('get', f'/history?target=investment&target_id={inv["id"]}').json()), 1)
        self.assertEqual(self.api('get', '/history/feed?target=commission').status_code, 200)

    def test_export(self):
        self.create()
        r = self.api('get', '/investment/export')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'PK'))


class ReportGeneratorTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.other = User.objects.create_user(email='o@test.com', password='Str@ngPassw8rd2026', role=Role.MANAGER)
        Company.objects.create(name='A', cnpj='81585365000127')

    def test_saved_reports_are_per_user(self):
        body = {'name': 'Plataformas', 'kind': 'analysis', 'params': {'group': ['fixed_costs']}}
        r = self.client.post('/api/reports/saved', data=body, content_type='application/json', headers=auth_for(self.admin))
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.client.get('/api/reports/saved', headers=auth_for(self.other)).json(), [])
        self.assertEqual(self.client.delete(f'/api/reports/saved/{r.json()["id"]}', headers=auth_for(self.other)).status_code, 404)
        self.assertEqual([s['name'] for s in self.client.get('/api/reports/saved', headers=auth_for(self.admin)).json()], ['Plataformas'])

    def test_analysis_export(self):
        r = self.client.get('/api/reports/analysis/export?month=2026-11-01&group=operating_revenue', headers=auth_for(self.admin))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.content.startswith(b'PK'))

    def test_sales_report_export(self):
        r = self.client.get('/api/reports/sales/export?start=2026-01-01&end=2026-06-30', headers=auth_for(self.admin))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.content.startswith(b'PK'))


class TodayTests(TestCase):
    def test_counts_and_hidden_modules(self):
        from django.utils import timezone
        admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        company = Company.objects.create(name='A', cnpj='81585365000127')
        sub = finance.create_subgroup_service(name='Aluguel', group=Group.FIXED_COSTS)
        today = timezone.localdate()
        for days, amount in ((-3, '100'), (2, '50'), (30, '999')):
            finance.create_transaction_service(user=admin, company_id=company.pk, subgroup_id=sub.pk, type='outflow',
                                               amount=Decimal(amount), date=today + timedelta(days=days))
        got = self.client.get('/api/home/today', headers=auth_for(admin)).json()
        self.assertEqual((got['overdue_payables']['count'], Decimal(got['overdue_payables']['amount'])), (1, Decimal('100')))
        self.assertEqual((got['payables_week']['count'], Decimal(got['payables_week']['amount'])), (1, Decimal('50')))
        legal = User.objects.create_user(email='j@test.com', password='Str@ngPassw8rd2026', role=Role.LEGAL)
        got = self.client.get('/api/home/today', headers=auth_for(legal)).json()
        self.assertIsNone(got['payables_week'])


C6_TEXT = '''
          Extrato de Aplicações de Cliente                         13/11/2026
Cliente:  A LTDA
       Data      Saldo Anterior  Aplicação Rendimento Resg/Rep.Juros  Vlr IRF  Vlr IOF Dif. Resgate  Saldo Final  IRF Saldo IOF Saldo
Título: PJCBO 100% CDICETIP
       01/10/2026      1.000,00      0,00      10,00      0,00      0,00   0,00   0,00      1.010,00   1,00   0,00
       02/10/2026      1.010,00    500,00       5,00    300,00      2,00   1,00  -0,01      1.215,00   1,00   0,00
Total no Período/Título:  1.000,00  500,00  15,00  300,00  2,00  1,00  -0,01  1.215,00  1,00  0,00
'''


class InvestmentStatementImportTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A LTDA', cnpj='81585365000127')

    def test_parse_c6_applications(self):
        from apps.investments.statement_import import parse_applications_text
        client, titles = parse_applications_text(C6_TEXT)
        self.assertEqual(client, 'A LTDA')
        rows = titles['PJCBO 100% CDICETIP']
        self.assertEqual([(r['date'], r['applied'], r['redeemed'], r['final']) for r in rows],
                         [(date(2026, 10, 1), Decimal('0'), Decimal('0'), Decimal('1010')),
                          (date(2026, 10, 2), Decimal('500'), Decimal('300'), Decimal('1215'))])

    def test_import_creates_investment_with_yield_and_is_idempotent(self):
        from unittest.mock import patch

        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.investments.statement_import import parse_applications_text
        post = lambda: self.client.post(  # noqa: E731
            '/api/investment/import', {'files': [SimpleUploadedFile('extrato.pdf', b'%PDF', 'application/pdf')]},
            headers=auth_for(self.admin))
        with patch('apps.investments.statement_import._read', return_value=parse_applications_text(C6_TEXT)):
            r = post()
            self.assertEqual(r.status_code, 200, r.content)
            title = r.json()[0]['titles'][0]
            self.assertEqual((r.json()[0]['company'], title['created'], title['movements']), ('A LTDA', True, 5))
            self.assertEqual([m['kind'] for m in title['applications']], ['application'] * len(title['applications']))
            self.assertTrue(title['applications'] and all(m['id'] for m in title['applications']))
            got = self.client.get(f'/api/investment/{title["investment_id"]}', headers=auth_for(self.admin)).json()
            # opened with 1000, +500 applied, -300 redeemed: 1215 now, 15 of yield
            self.assertEqual((Decimal(got['balance']), Decimal(got['yield_amount'])), (Decimal('1215'), Decimal('15')))
            self.assertEqual(post().json()[0]['titles'][0]['movements'], 0)  # same statement again: nothing new
            self.assertFalse(Transaction.objects.exists())  # no cash legs


def c6_rows(*rows):
    """Synthetic C6 rows: (day, previous, applied, yield, redeemed, ir, iof, final)."""
    from apps.investments.statement_import import parse_applications_text
    money = lambda v: f'{Decimal(v):,.2f}'.replace(',', '_').replace('.', ',').replace('_', '.')  # noqa: E731
    lines = [f'{d} {money(p)} {money(a)} {money(y)} {money(r)} {money(ir)} {money(iof)} 0,00 {money(f)} 0,00 0,00'
             for d, p, a, y, r, ir, iof, f in rows]
    return parse_applications_text('Cliente: A LTDA\nTítulo: CDB X\n' + '\n'.join(lines))[1]['CDB X']


NOV = c6_rows(('30/11/2026', 990, 0, 10, 0, 0, 0, 1000))
DEC = c6_rows(('01/12/2026', 1000, 0, 10, 0, 0, 0, 1010),
              ('05/12/2026', 1010, 500, 5, 0, 0, 0, 1515),
              ('15/12/2026', 1515, 0, 5, 300, 2, 1, 1220),
              ('31/12/2026', 1220, 0, 10, 0, 0, 0, 1230))


class StatementWithManualMovementsTests(TestCase):
    def setUp(self):
        from apps.investments.models import Investment
        from apps.investments.statement_import import _import_title
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A LTDA', cnpj='81585365000127')
        self.account = finance.create_account_service(user=self.admin, company_id=self.company.pk, name='Banco')
        self.run = lambda rows: _import_title(self.company, 'CDB X', rows)
        self.assertEqual(self.run(NOV)['movements'], 2)  # opening 990 + balance 1000
        self.inv = Investment.objects.get()

    def manual(self, kind, amount, day, account=True):
        from apps.investments.services import create_movement_service
        return create_movement_service(user=self.admin, investment_id=self.inv.pk, date=day, kind=kind,
                                       amount=Decimal(amount), account_id=self.account.pk if account else None)

    def balance(self):
        from apps.investments.services import position
        return position(self.inv)['balance']

    def test_import_and_reimport(self):
        r = self.run(DEC)
        self.assertEqual((r['movements'], r['matched'], r['warning']), (4, 0, None))  # app, balance, redemption, balance
        self.assertEqual(self.balance(), Decimal('1230'))
        r = self.run(DEC)
        self.assertEqual((r['movements'], r['matched'], r['warning']), (0, 4, None))
        self.assertEqual(self.inv.movements.count(), 6)

    def test_manual_gross_redemption_and_application_are_matched(self):
        app = self.manual('application', '500', date(2026, 12, 4))
        red = self.manual('redemption', '300', date(2026, 12, 15))
        r = self.run(DEC)
        # only the final balance is new; no balance right before a redemption already typed by hand
        self.assertEqual((r['movements'], r['matched'], r['warning']), (1, 2, None))
        red.refresh_from_db()
        self.assertEqual((red.amount, red.notes), (Decimal('300'), 'IR R$ 2.00 · IOF R$ 1.00'))
        self.assertEqual(Transaction.objects.filter(investment_movement__in=[app, red]).count(), 2)
        self.assertEqual(self.balance(), Decimal('1230'))
        self.assertEqual(self.run(DEC)['movements'], 0)
        self.assertEqual(self.inv.movements.filter(kind='balance').count(), 2)  # 30/11 and 31/12

    def test_manual_net_redemption_off_by_days_and_unrelated_application(self):
        other = self.manual('application', '200', date(2026, 12, 6))
        red = self.manual('redemption', '297', date(2026, 12, 17))  # net: 300 - IR 2 - IOF 1
        r = self.run(DEC)
        self.assertEqual((r['movements'], r['matched']), (2, 1))  # statement application 500 + final balance
        self.assertEqual(self.inv.movements.filter(kind='application', date=date(2026, 12, 5), amount=500).count(), 1)
        self.assertEqual(self.inv.movements.filter(kind='redemption').get(), red)
        self.assertTrue(self.inv.movements.filter(pk=other.pk).exists())
        self.assertEqual(Transaction.objects.count(), 2)
        self.assertEqual(self.balance(), Decimal('1230'))

    def test_previous_balance_and_balance_warnings(self):
        self.manual('application', '100', date(2026, 11, 30))  # not on the statement: system 1100, statement 1000
        self.manual('balance', '1240', date(2026, 12, 31), account=False)
        r = self.run(DEC)
        self.assertIn('saldo anterior do extrato (1000.00)', r['warning'])
        self.assertIn('saldo de 31/12/2026 no extrato (1230.00) diferente do já lançado (1240.00)', r['warning'])
        self.assertEqual(self.inv.movements.filter(kind='balance', date=date(2026, 12, 31)).count(), 1)
        self.assertEqual(r['matched'], 1)
