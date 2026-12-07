import importlib
import io
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from ninja_jwt.tokens import AccessToken
from pypdf import PdfReader

from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Contact, Group, SalePart, Transaction, TransactionStatus, TransactionType
from apps.sales import services
from apps.sales.models import Adjustment, Commission, CommissionDue, CommissionKind, Sale, SalesConfig, SalaryPayment, Salesperson, SaleStatus, StatementShare
from apps.users.models import Role, User
from apps.users.permissions import PERMISSIONS

SIGNED = datetime(2026, 1, 1, tzinfo=UTC)  # contract signed before the sales used here


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


class Base(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A', cnpj='81585365000127', tax_rate=Decimal('10'))
        self.subgroup = finance.create_subgroup_service(name='Comissões sobre Vendas', group=Group.VARIABLE_COSTS)
        self.matheus = Salesperson.objects.create(name='Matheus', email='matheus@test.com')
        self.amanda = Salesperson.objects.create(name='Amanda')
        self.wagner = Salesperson.objects.create(name='Wagner')
        self.sale = Sale.objects.create(company=self.company, contract_signed_at=SIGNED, date=date(2026, 10, 15), amount=Decimal('20000'))
        self.revenue = finance.create_subgroup_service(name='Venda', group=Group.OPERATING_REVENUE)
        self.receive(self.sale, date(2026, 10, 20))  # down payment: releases the commissions

    def receive(self, sale, day, status=TransactionStatus.REALIZED):
        return Transaction.objects.create(company=self.company, subgroup=self.revenue, date=day, amount=Decimal('1000'),
                                          type=TransactionType.INFLOW, status=status, sale=sale)

    def api(self, method, path, body=None, user=None):
        return getattr(self.client, method)(f'/api{path}', data=body, content_type='application/json',
                                            headers=auth_for(user or self.admin))

    def add(self, person, kind, **values):
        r = self.api('post', f'/sale/{self.sale.pk}/commissions', {'salesperson_id': person.pk, 'kind': kind, **values})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()


class CommissionTests(Base):
    def test_amounts_split_between_people(self):
        self.assertEqual(Decimal(self.add(self.matheus, 'advisor', percent='5')['amount']), Decimal('900.00'))  # 5% of 18.000
        self.assertEqual(Decimal(self.add(self.amanda, 'advisor', percent='5')['amount']), Decimal('900.00'))
        self.assertEqual(Decimal(self.add(self.matheus, 'crm', fixed_amount='500')['amount']), Decimal('500'))
        self.assertEqual(Decimal(self.add(self.wagner, 'crm', fixed_amount='250')['amount']), Decimal('250'))

    def test_kind_decides_percent_or_fixed(self):
        r = self.api('post', f'/sale/{self.sale.pk}/commissions', {'salesperson_id': self.matheus.pk, 'kind': 'seller', 'fixed_amount': '100'})
        self.assertEqual(r.status_code, 400)
        r = self.api('post', f'/sale/{self.sale.pk}/commissions', {'salesperson_id': self.matheus.pk, 'kind': 'crm', 'percent': '10'})
        self.assertEqual(r.status_code, 400)

    def test_kind_labels(self):
        self.assertEqual(dict(CommissionKind.choices), {
            'seller': 'Venda', 'advisor': 'Assessoria', 'scheduling': 'Agendamento', 'crm': 'Implementação de CRM',
            'traffic': 'Tráfego Pago', 'projects': 'Projetos e Desenvolvimento', 'customer_success': 'Sucesso ao Cliente', 'other': 'Outros'})

    def test_flexible_kinds_take_exactly_one_of_percent_or_fixed(self):
        url = f'/sale/{self.sale.pk}/commissions'
        for kind in ('traffic', 'projects', 'customer_success', 'other'):
            with self.subTest(kind=kind):
                base = {'salesperson_id': self.matheus.pk, 'kind': kind}
                self.assertEqual(self.api('post', url, base).status_code, 400)
                self.assertEqual(self.api('post', url, {**base, 'percent': '5', 'fixed_amount': '100'}).status_code, 400)
                self.assertEqual(Decimal(self.add(self.matheus, kind, percent='5')['amount']), Decimal('900.00'))  # 5% of 18.000
                self.assertEqual(Decimal(self.add(self.matheus, kind, fixed_amount='300')['amount']), Decimal('300'))

    def test_edit_switches_between_percent_and_fixed(self):
        c = self.add(self.matheus, 'traffic', percent='5')
        r = self.api('patch', f'/commission/{c["id"]}', {'fixed_amount': '250'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['percent'], Decimal(r.json()['amount'])), (None, Decimal('250')))
        r = self.api('patch', f'/commission/{c["id"]}', {'percent': '10'})
        self.assertEqual((r.json()['fixed_amount'], Decimal(r.json()['amount'])), (None, Decimal('1800.00')))
        s = self.add(self.matheus, 'seller', percent='5')
        self.assertEqual(self.api('patch', f'/commission/{s["id"]}', {'fixed_amount': '250'}).status_code, 400)  # seller needs a percent
        self.assertEqual(Commission.objects.get(pk=s['id']).percent, Decimal('5'))

    def test_release_by_kind_with_split_down_payment(self):
        sale = Sale.objects.create(company=self.company, contract_signed_at=SIGNED, date=date(2026, 10, 1), amount=Decimal('1000'))
        for status in (TransactionStatus.REALIZED, TransactionStatus.PLANNED):
            self.receive(sale, date(2026, 10, 5), status=status).__class__.objects.filter(sale=sale, status=status).update(sale_part=SalePart.DOWN_PAYMENT)
        for kind, value in (('seller', {'percent': '10'}), ('advisor', {'percent': '10'}), ('traffic', {'percent': '10'}),
                            ('crm', {'fixed_amount': '50'}), ('other', {'fixed_amount': '50'})):
            r = self.api('post', f'/sale/{sale.pk}/commissions', {'salesperson_id': self.amanda.pk, 'kind': kind, **value})
            self.assertEqual(r.status_code, 201, r.content)
        listed = {c['kind'] for c in self.api('get', '/commission?month=2026-11-01').json() if c['sale_id'] == sale.pk}
        self.assertEqual(listed, {'traffic', 'crm', 'other'})  # seller/advisor wait for the full down payment

    def test_delete_only_while_unpaid(self):
        c = self.add(self.matheus, 'traffic', fixed_amount='100')
        paid = self.add(self.matheus, 'projects', fixed_amount='100')
        pay = {'ids': [paid['id']], 'date': '2026-11-10', 'subgroup_id': self.subgroup.pk}
        self.assertEqual(self.api('post', '/commission/pay', pay).status_code, 200)
        self.assertEqual(self.api('delete', f'/commission/{paid["id"]}').status_code, 400)
        self.assertEqual(self.api('delete', f'/commission/{c["id"]}').status_code, 204)
        self.assertFalse(Commission.objects.filter(pk=c['id']).exists())

    def test_migration_moves_only_customer_success_from_other(self):
        migration = importlib.import_module('apps.sales.migrations.0020_commission_kinds')
        Commission.objects.create(sale=self.sale, salesperson=self.matheus, kind='other', fixed_amount=Decimal('80'),
                                  description='Sucesso do Cliente')
        Commission.objects.create(sale=self.sale, salesperson=self.matheus, kind='other', fixed_amount=Decimal('5'),
                                  description='Bônus')
        Commission.objects.create(sale=self.sale, salesperson=self.matheus, kind='crm', fixed_amount=Decimal('1'))
        self.assertEqual(migration.other_to_customer_success(Commission), 1)
        self.assertEqual(sorted(Commission.objects.values_list('kind', 'description')),
                         [('crm', ''), ('customer_success', 'Sucesso do Cliente'), ('other', 'Bônus')])

    def test_due_the_month_after_the_sale(self):
        self.add(self.matheus, 'seller', percent='10')
        Sale.objects.create(company=self.company, contract_signed_at=SIGNED, date=date(2026, 11, 2), amount=Decimal('100'))
        self.assertEqual(len(self.api('get', '/commission?month=2026-11-01').json()), 1)
        self.assertEqual(len(self.api('get', '/commission?month=2026-10-01').json()), 0)

    def test_released_only_after_the_customer_pays(self):
        sale = Sale.objects.create(company=self.company, contract_signed_at=SIGNED, date=date(2026, 10, 1), amount=Decimal('1000'))
        r = self.api('post', f'/sale/{sale.pk}/commissions', {'salesperson_id': self.amanda.pk, 'kind': 'seller', 'percent': '10'})
        planned = self.receive(sale, date(2026, 10, 25), status=TransactionStatus.PLANNED)
        self.assertEqual([c['salesperson_name'] for c in self.api('get', '/commission').json()], [])
        self.assertEqual([c['salesperson_name'] for c in self.api('get', '/commission?status=planned&month=2026-11-01').json()], ['Amanda'])
        pay = {'ids': [r.json()['id']], 'date': '2026-11-10', 'subgroup_id': self.subgroup.pk}
        self.assertEqual(self.api('post', '/commission/pay', pay).status_code, 400)
        # first payment on the 25th, the rest on the 10th: whichever installment was paid first counts
        Transaction.objects.filter(pk=planned.pk).update(status=TransactionStatus.REALIZED)
        self.receive(sale, date(2026, 11, 10))
        listed = self.api('get', '/commission?month=2026-11-01').json()
        self.assertEqual([(c['salesperson_name'], c['first_payment']) for c in listed if c['sale_id'] == sale.pk],
                         [('Amanda', '2026-10-25')])
        self.assertEqual(self.api('post', '/commission/pay', pay).status_code, 200)

    def test_due_month_follows_the_config(self):
        self.add(self.matheus, 'seller', percent='10')
        Transaction.objects.filter(sale=self.sale).update(date=date(2026, 12, 5))  # paid two months after the sale
        self.assertEqual(len(self.api('get', '/commission?month=2027-01-01').json()), 1)  # default: after the payment
        self.assertEqual(len(self.api('get', '/commission?month=2026-11-01').json()), 0)
        self.assertEqual(self.api('put', '/commission/config', {'commission_due': 'sale'}).status_code, 200)
        self.assertEqual(SalesConfig.get().commission_due, CommissionDue.SALE)
        self.assertEqual(len(self.api('get', '/commission?month=2026-11-01').json()), 1)
        self.assertEqual(len(self.api('get', '/commission?month=2027-01-01').json()), 0)

    def test_canceled_sale_drops_unpaid(self):
        self.add(self.matheus, 'seller', percent='10')
        Sale.objects.filter(pk=self.sale.pk).update(status=SaleStatus.CANCELED)
        self.assertEqual(self.api('get', '/commission').json(), [])
        Transaction.objects.filter(sale=self.sale).delete()
        self.assertEqual(self.api('get', '/commission?status=planned').json(), [])

    def test_pay_groups_by_person_and_freezes(self):
        a = self.add(self.matheus, 'advisor', percent='5')
        b = self.add(self.matheus, 'crm', fixed_amount='500')
        c = self.add(self.amanda, 'advisor', percent='5')
        r = self.api('post', '/commission/pay', {'ids': [a['id'], b['id'], c['id']], 'date': '2026-11-10', 'subgroup_id': self.subgroup.pk})
        self.assertEqual(r.status_code, 200, r.content)
        totals = sorted(Decimal(t['amount']) for t in r.json())
        self.assertEqual(totals, [Decimal('900.00'), Decimal('1400.00')])
        tx = Transaction.objects.get(contact__name='Matheus')
        self.assertEqual((tx.type, tx.status, tx.subgroup_id), (TransactionType.OUTFLOW, TransactionStatus.REALIZED, self.subgroup.pk))
        # frozen: changing the tax or the sale keeps the paid amount; editing is blocked
        Company.objects.filter(pk=self.company.pk).update(tax_rate=Decimal('20'))
        self.assertEqual(Decimal(self.api('get', '/commission?status=paid').json()[0]['amount']), Decimal('900.00'))
        self.assertEqual(self.api('patch', f'/commission/{a["id"]}', {'percent': '1'}).status_code, 400)
        # paying again is refused; deleting the payment reopens it
        self.assertEqual(self.api('post', '/commission/pay', {'ids': [a['id']], 'date': '2026-11-10', 'subgroup_id': self.subgroup.pk}).status_code, 400)
        tx.delete()
        self.assertIsNone(Commission.objects.get(pk=a['id']).payment_id)

    def test_pay_reuses_existing_contact(self):
        Contact.objects.create(name='matheus')
        a = self.add(self.matheus, 'seller', percent='10')
        self.api('post', '/commission/pay', {'ids': [a['id']], 'date': '2026-11-10', 'subgroup_id': self.subgroup.pk})
        self.assertEqual(Contact.objects.filter(name__iexact='matheus').count(), 1)

    def test_other_company_is_hidden(self):
        member = User.objects.create_user(email='m@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.add(self.matheus, 'seller', percent='10')
        self.assertEqual(self.api('get', '/commission', user=member).json(), [])

    def test_export(self):
        self.add(self.matheus, 'seller', percent='10')
        r = self.api('get', '/commission/export')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'PK'))


class SalaryStatementTests(Base):
    def pay_salary(self, **extra):
        body = {'salesperson_id': self.matheus.pk, 'month': '2026-11-01', 'date': '2026-11-05',
                'company_id': self.company.pk, 'subgroup_id': self.subgroup.pk, **extra}
        return self.api('post', '/salary/pay', body)

    def test_statement_and_salary_frozen(self):
        Salesperson.objects.filter(pk=self.matheus.pk).update(monthly_salary=Decimal('3000'))
        self.add(self.matheus, 'seller', percent='10')
        st = self.api('get', f'/commission/statement?salesperson_id={self.matheus.pk}&month=2026-11-15').json()
        self.assertEqual((Decimal(st['salary']), st['salary_payment_id'], len(st['commissions'])), (Decimal('3000'), None, 1))
        r = self.pay_salary()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['reference'], 'Fixo ref. 10/2026')
        self.assertEqual(self.pay_salary().status_code, 400)  # once per month
        # raise: the paid month keeps 3000, the next one shows the new value
        Salesperson.objects.filter(pk=self.matheus.pk).update(monthly_salary=Decimal('3500'))
        st = self.api('get', f'/commission/statement?salesperson_id={self.matheus.pk}&month=2026-11-01').json()
        self.assertEqual((Decimal(st['salary']), st['salary_paid_on']), (Decimal('3000'), '2026-11-05'))
        nxt = self.api('get', f'/commission/statement?salesperson_id={self.matheus.pk}&month=2026-12-01').json()
        self.assertEqual(Decimal(nxt['salary']), Decimal('3500'))
        # deleting the outflow reopens the month
        Transaction.objects.get(pk=r.json()['id']).delete()
        st = self.api('get', f'/commission/statement?salesperson_id={self.matheus.pk}&month=2026-11-01').json()
        self.assertEqual((Decimal(st['salary']), st['salary_payment_id']), (Decimal('3500'), None))

    def test_no_salary_refused(self):
        self.assertEqual(self.pay_salary().status_code, 400)
        self.assertEqual(self.pay_salary(amount='1200').status_code, 200)


class StatementShareTests(Base):
    def setUp(self):
        super().setUp()
        self.add(self.matheus, 'seller', percent='10')
        r = self.api('post', '/commission/statement/share', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01'})
        self.assertEqual(r.status_code, 200, r.content)
        self.share = r.json()

    def open(self, password, token=None):
        return self.client.post(f'/api/public/statement/{token or self.share["token"]}', data={'password': password},
                                content_type='application/json')

    def test_opens_without_login_with_password(self):
        r = self.open(self.share['password'].lower())
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(r.json()['commissions']), 1)
        self.assertNotIn(self.share['password'], str(StatementShare.objects.get().password))  # stored hashed
        self.assertEqual(self.open('WRONG123').status_code, 400)
        self.assertEqual(self.open(self.share['password'], token='nope').status_code, 404)

    def test_locks_after_attempts_and_regenerating_invalidates(self):
        for _ in range(10):
            self.open('WRONG123')
        self.assertEqual(self.open(self.share['password']).status_code, 404)
        new = self.api('post', '/commission/statement/share', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01'}).json()
        self.assertEqual(self.open(new['password'], token=new['token']).status_code, 200)
        self.assertEqual(self.open(self.share['password']).status_code, 404)


class AdjustmentTests(Base):
    def adjust(self, amount, description='Bônus meta', kind=None):
        body = {'salesperson_id': self.matheus.pk, 'month': '2026-11-01', 'description': description, 'amount': amount}
        if kind:
            body['kind'] = kind
        return self.api('post', '/adjustment', body)

    def test_bonus_and_deduction_paid_as_outflow_and_reversal(self):
        bonus = self.adjust('800').json()
        self.adjust('-300', 'Vale adiantado')
        self.assertEqual(self.adjust('0').status_code, 400)
        st = self.api('get', f'/commission/statement?salesperson_id={self.matheus.pk}&month=2026-11-01').json()
        self.assertEqual(sum(Decimal(a['amount']) for a in st['adjustments']), Decimal('500'))
        r = self.api('post', '/adjustment/pay', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01', 'date': '2026-11-05',
                                                 'company_id': self.company.pk, 'subgroup_id': self.subgroup.pk})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(sorted((t['type'], Decimal(t['amount'])) for t in r.json()),
                         [('inflow', Decimal('300.00')), ('outflow', Decimal('800.00'))])
        self.assertEqual(self.api('delete', f'/adjustment/{bonus["id"]}').status_code, 400)  # paid: locked
        Transaction.objects.filter(type=TransactionType.OUTFLOW).delete()  # reopens the bonus
        self.assertEqual(self.api('delete', f'/adjustment/{bonus["id"]}').status_code, 204)

    def test_create_each_kind_and_statement_output(self):
        for kind, amount in (('bonus', '100'), ('deduction', '-50'), ('other', '200')):
            with self.subTest(kind=kind):
                r = self.adjust(amount, description=f'Ajuste {kind}', kind=kind)
                self.assertEqual(r.status_code, 201, r.content)
                self.assertEqual(r.json()['kind'], kind)
        st = self.api('get', f'/commission/statement?salesperson_id={self.matheus.pk}&month=2026-11-01').json()
        self.assertEqual({a['description']: a['kind'] for a in st['adjustments']},
                         {f'Ajuste {kind}': kind for kind in ('bonus', 'deduction', 'other')})

    def test_kind_must_match_amount_sign(self):
        for kind, amount in (('bonus', '-100'), ('deduction', '50'), ('other', '-200')):
            with self.subTest(kind=kind):
                self.assertEqual(self.adjust(amount, kind=kind).status_code, 400)

    def test_migration_kind_mapping(self):
        migration = importlib.import_module('apps.sales.migrations.0017_adjustment_kind')
        self.assertEqual(migration.kind_for_amount(Decimal('0.01')), 'bonus')
        self.assertEqual(migration.kind_for_amount(Decimal('-0.01')), 'deduction')


class SalaryDeductionTests(Base):
    def setUp(self):
        super().setUp()
        Salesperson.objects.filter(pk=self.matheus.pk).update(monthly_salary=Decimal('2500'))

    def adjust(self, amount, description='Vale'):
        r = self.api('post', '/adjustment', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01',
                                             'description': description, 'amount': amount})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def pay(self, path):
        return self.api('post', path, {'salesperson_id': self.matheus.pk, 'month': '2026-11-01', 'date': '2026-11-05',
                                       'company_id': self.company.pk, 'subgroup_id': self.subgroup.pk})

    def test_deduction_netted_in_salary_outflow(self):
        d = self.adjust('-657.89')
        r = self.pay('/salary/pay')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['type'], Decimal(r.json()['amount'])), ('outflow', Decimal('1842.11')))
        self.assertEqual(Adjustment.objects.get(pk=d['id']).payment_id, r.json()['id'])
        self.assertIn('Vale: -657.89', r.json()['notes'])
        self.assertEqual(SalaryPayment.objects.get().amount, Decimal('2500'))
        self.assertEqual(self.pay('/adjustment/pay').status_code, 400)  # nothing left open
        self.assertFalse(Transaction.objects.filter(type=TransactionType.INFLOW, adjustments_paid__isnull=False).exists())
        Transaction.objects.get(pk=r.json()['id']).delete()  # reopens the deduction
        self.assertIsNone(Adjustment.objects.get(pk=d['id']).payment_id)

    def test_bonus_stays_for_adjustments_payment(self):
        self.adjust('800', 'Bônus')
        self.adjust('-300')
        self.assertEqual(Decimal(self.pay('/salary/pay').json()['amount']), Decimal('2200'))
        r = self.pay('/adjustment/pay')
        self.assertEqual([(t['type'], Decimal(t['amount'])) for t in r.json()], [('outflow', Decimal('800.00'))])

    def test_deduction_bigger_than_fixed_refused(self):
        self.adjust('-2500')
        self.assertEqual(self.pay('/salary/pay').status_code, 400)
        self.assertFalse(SalaryPayment.objects.exists())
        self.assertFalse(Transaction.objects.filter(type=TransactionType.OUTFLOW).exists())
        self.assertIsNone(Adjustment.objects.get().payment_id)

    def test_deduction_after_salary_is_reversal(self):
        self.assertEqual(self.pay('/salary/pay').status_code, 200)
        self.adjust('-300')
        r = self.pay('/adjustment/pay')
        self.assertEqual([(t['type'], Decimal(t['amount'])) for t in r.json()], [('inflow', Decimal('300.00'))])


class MonthlyTaxTests(Base):
    def test_month_tax_changes_unpaid_commissions_of_that_month(self):
        c = self.add(self.matheus, 'seller', percent='10')  # 10% of 20.000 - 10% tax = 1.800
        self.assertEqual(Decimal(c['amount']), Decimal('1800.00'))
        r = self.api('put', '/commission/tax', {'company_id': self.company.pk, 'month': '2026-10-01', 'rate': '15'})
        self.assertEqual(r.status_code, 204, r.content)
        row = self.api('get', '/commission').json()[0]
        self.assertEqual((Decimal(row['amount']), Decimal(row['tax_rate'])), (Decimal('1700.00'), Decimal('15')))
        taxes = self.api('get', '/commission/tax?month=2026-10-01').json()
        self.assertEqual([(t['company_id'], Decimal(t['rate'])) for t in taxes], [(self.company.pk, Decimal('15'))])
        # another month keeps the company's default; clearing goes back to it
        self.assertIsNone(self.api('get', '/commission/tax?month=2026-11-01').json()[0]['rate'])
        self.api('put', '/commission/tax', {'company_id': self.company.pk, 'month': '2026-10-01', 'rate': None})
        self.assertEqual(Decimal(self.api('get', '/commission').json()[0]['amount']), Decimal('1800.00'))

    def test_paid_commission_keeps_its_amount(self):
        c = self.add(self.matheus, 'seller', percent='10')
        self.api('post', '/commission/pay', {'ids': [c['id']], 'date': '2026-11-10', 'subgroup_id': self.subgroup.pk})
        self.api('put', '/commission/tax', {'company_id': self.company.pk, 'month': '2026-10-01', 'rate': '20'})
        self.assertEqual(Decimal(self.api('get', '/commission').json()[0]['amount']), Decimal('1800.00'))


class StatementPdfTests(Base):
    def setUp(self):
        super().setUp()
        self.add(self.matheus, 'seller', percent='10')
        self.api('post', '/adjustment', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01',
                                         'kind': 'other', 'description': 'Vale', 'amount': '800'})

    def pdf(self, user=None):
        return self.api('get', f'/commission/statement/pdf?salesperson_id={self.matheus.pk}&month=2026-11-01', user=user)

    def test_pdf_has_statement_and_signature_anchor(self):
        r = self.pdf()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertEqual(r['Content-Disposition'], 'inline; filename="demonstrativo-matheus-2026-11.pdf"')
        self.assertTrue(r.content.startswith(b'%PDF'))
        text = ''.join(page.extract_text() for page in PdfReader(io.BytesIO(r.content)).pages)
        for expected in ('MATHEUS', 'Demonstrativo de comissões', 'Total a receber', 'Outros', '<<assinatura>>'):
            self.assertIn(expected, text)

    def test_without_permission_denied_like_json(self):
        manager = User.objects.create_user(email='manager@test.com', password='Str@ngPassw8rd2026', role=Role.MANAGER)
        with patch.dict(PERMISSIONS[Role.MANAGER], {'sales': frozenset()}):
            json_status = self.api('get', f'/commission/statement?salesperson_id={self.matheus.pk}&month=2026-11-01',
                                   user=manager).status_code
            self.assertEqual(self.pdf(user=manager).status_code, json_status)
        self.assertEqual(json_status, 403)


class StandaloneCommissionTests(Base):
    def standalone(self, **values):
        body = {'salesperson_id': self.matheus.pk, 'company_id': self.company.pk, 'date': '2026-10-20', 'kind': 'projects',
                'fixed_amount': '700', 'description': 'Sistema interno', **values}
        return self.api('post', '/commission', body)

    def test_create_and_validation(self):
        r = self.standalone()
        self.assertEqual(r.status_code, 201, r.content)
        row = r.json()
        self.assertEqual((row['sale_id'], row['sale_date'], row['contact_name'], row['company_id'], row['sale_amount']),
                         (None, '2026-10-20', 'Sistema interno', self.company.pk, None))
        self.assertEqual((Decimal(row['amount']), row['first_payment']), (Decimal('700.00'), '2026-10-20'))
        for kind in ('seller', 'advisor', 'scheduling'):
            self.assertEqual(self.standalone(kind=kind).status_code, 400, kind)
        with self.assertRaises(ValidationError):  # % needs a sale
            services.create_standalone_commission_service(
                user=self.admin, salesperson_id=self.matheus.pk, company_id=self.company.pk, date=date(2026, 10, 20),
                kind='crm', fixed_amount=Decimal('1'), percent=Decimal('5'), description='x')
        self.assertEqual(self.standalone(description='').status_code, 422)
        self.assertEqual(self.standalone(description='  ').status_code, 400)
        for missing in ('company_id', 'date', 'fixed_amount'):
            body = {'salesperson_id': self.matheus.pk, 'company_id': self.company.pk, 'date': '2026-10-20', 'kind': 'crm',
                    'fixed_amount': '1', 'description': 'x'}
            del body[missing]
            self.assertEqual(self.api('post', '/commission', body).status_code, 422, missing)

    def test_constraint(self):
        from django.db import IntegrityError, transaction
        for values in ({}, {'company': self.company}, {'date': date(2026, 10, 1)},
                       {'sale': self.sale, 'company': self.company, 'date': date(2026, 10, 1)},
                       {'company': self.company, 'date': date(2026, 10, 1), 'percent': Decimal('5')}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                Commission.objects.create(salesperson=self.matheus, kind='crm', fixed_amount=Decimal('1'), **values)

    def test_due_month_follows_its_date_in_both_modes(self):
        self.standalone(date='2026-10-31')
        month = lambda m: [c['kind'] for c in self.api('get', f'/commission?month={m}').json()]  # noqa: E731
        self.assertEqual(month('2026-11-01'), ['projects'])
        self.assertEqual(month('2026-10-01'), [])
        self.assertEqual(month('2026-12-01'), [])
        self.api('put', '/commission/config', {'commission_due': 'sale'})
        self.assertEqual(month('2026-11-01'), ['projects'])
        self.assertEqual(month('2026-12-01'), [])

    def test_company_scoping_and_filter(self):
        other = Company.objects.create(name='B', cnpj='11222333000181')
        self.standalone()
        self.standalone(company_id=other.pk, description='Outra')
        member = User.objects.create_user(email='m@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.assertEqual(self.api('get', '/commission?month=2026-11-01', user=member).json(), [])
        self.assertEqual(self.standalone(company_id=other.pk, description='x').status_code, 201)
        self.assertEqual(self.api('post', '/commission', {'salesperson_id': self.matheus.pk, 'company_id': self.company.pk, 'date': '2026-10-20',
                                                          'kind': 'crm', 'fixed_amount': '1', 'description': 'x'}, user=member).status_code, 404)
        listed = self.api('get', f'/commission?month=2026-11-01&company_id={other.pk}').json()
        self.assertEqual({c['company_id'] for c in listed}, {other.pk})

    def test_payment_groups_with_the_same_company(self):
        other = Company.objects.create(name='B', cnpj='11222333000181')
        seller = self.add(self.matheus, 'seller', percent='10')
        a = self.standalone().json()
        b = self.standalone(company_id=other.pk, description='Outra').json()
        r = self.api('post', '/commission/pay', {'ids': [seller['id'], a['id'], b['id']], 'date': '2026-11-10', 'subgroup_id': self.subgroup.pk})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(sorted(Transaction.objects.filter(type=TransactionType.OUTFLOW).values_list('company_id', 'amount')),
                         sorted([(self.company.pk, Decimal('1800.00') + Decimal('700')), (other.pk, Decimal('700'))]))
        self.assertIn('Sistema interno', Transaction.objects.get(company=self.company, type=TransactionType.OUTFLOW).notes)
        self.assertEqual(Commission.objects.filter(payment__isnull=True).count(), 0)

    def test_statement_rows_and_pdf(self):
        self.standalone()
        st = self.api('get', f'/commission/statement?salesperson_id={self.matheus.pk}&month=2026-11-01').json()
        self.assertEqual([(c['contact_name'], c['sale_date'], c['company_name']) for c in st['commissions']],
                         [('Sistema interno', '2026-10-20', 'A')])
        r = self.api('get', f'/commission/statement/pdf?salesperson_id={self.matheus.pk}&month=2026-11-01')
        self.assertEqual(r.status_code, 200, r.content)
        text = ''.join(page.extract_text() for page in PdfReader(io.BytesIO(r.content)).pages)
        self.assertIn('Sistema interno', text)
        self.assertIn('20/10/2026', text)
        self.assertEqual(self.api('get', '/commission/export').status_code, 200)

    def test_edit_and_delete_only_while_unpaid(self):
        c = self.standalone().json()
        r = self.api('patch', f'/commission/{c["id"]}', {'fixed_amount': '900', 'description': 'Novo', 'date': '2026-10-25'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((Decimal(r.json()['amount']), r.json()['contact_name'], r.json()['sale_date']),
                         (Decimal('900.00'), 'Novo', '2026-10-25'))
        for bad in ({'percent': '5'}, {'kind': 'seller'}, {'description': ' '}):
            self.assertEqual(self.api('patch', f'/commission/{c["id"]}', bad).status_code, 400, bad)
        self.assertEqual(self.api('patch', f'/commission/{c["id"]}', {'date': None}).status_code, 422)
        linked = self.add(self.matheus, 'crm', fixed_amount='10')
        self.assertEqual(self.api('patch', f'/commission/{linked["id"]}', {'date': '2026-10-01'}).status_code, 400)
        pay = {'ids': [c['id']], 'date': '2026-11-10', 'subgroup_id': self.subgroup.pk}
        self.assertEqual(self.api('post', '/commission/pay', pay).status_code, 200)
        self.assertEqual(self.api('patch', f'/commission/{c["id"]}', {'fixed_amount': '1'}).status_code, 400)
        self.assertEqual(self.api('delete', f'/commission/{c["id"]}').status_code, 400)
        u = self.standalone(description='Outro').json()
        self.assertEqual(self.api('delete', f'/commission/{u["id"]}').status_code, 204)
