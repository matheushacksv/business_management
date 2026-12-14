import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from api.tests.tests_asaas import FakeAsaas
from api.tests.tests_commissions import Base
from api.tests.tests_contract import ContractBase, PLANNED, REALIZED
from api.tests.tests_contract_form import FormBase
from api.tests.tests_integrations import DEAL
from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Contact, Group, SalePart, Transaction
from apps.integrations import services as pipedrive
from apps.integrations.models import AsaasConfig, WebhookEvent
from apps.sales.contract import _date, payment_clause
from apps.sales.contract_form import DUE_DAYS
from apps.sales.models import AddOn, Sale, Salesperson
from apps.users.models import Role, User


class ReceivablesOnCreateTests(Base):
    def body(self, **over):
        today = timezone.localdate()
        return {'company_id': self.company.pk, 'date': str(today), 'amount': '3000', 'receivables': {
            'subgroup_id': self.revenue.pk, 'first_date': str(today + timedelta(days=30)), 'installments': 2,
            'down_payment': '1000', 'down_payment_date': str(today + timedelta(days=5))}, **over}

    def customer(self):
        return Contact.objects.create(name='Fulano', kind='customer', document='12345678000190', email='f@x.com',
                                      postal_code='90000000', address_number='10', address_district='Centro')

    def test_sale_and_receivables_in_one_request(self):
        r = self.api('post', '/sale', self.body())
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['warnings'], [])
        parts = list(Sale.objects.get(pk=r.json()['id']).receivables.order_by('date').values_list('sale_part', 'amount'))
        self.assertEqual(parts, [(SalePart.DOWN_PAYMENT, Decimal('1000')), (SalePart.INSTALLMENT, Decimal('1000')),
                                 (SalePart.INSTALLMENT, Decimal('1000'))])

    def test_without_the_block_nothing_is_scheduled(self):
        r = self.api('post', '/sale', {'company_id': self.company.pk, 'date': '2026-12-01', 'amount': '3000'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(Sale.objects.get(pk=r.json()['id']).receivables.exists())

    def test_invalid_receivables_undo_the_sale(self):
        before = Sale.objects.count()
        body = self.body()
        body['receivables']['down_payment'] = '3000'  # not lower than the amount
        r = self.api('post', '/sale', body)
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(Sale.objects.count(), before)
        body['receivables'].update(down_payment='0', subgroup_id=999999)
        self.assertEqual(self.api('post', '/sale', body).status_code, 400)
        self.assertEqual(Sale.objects.count(), before)

    def test_asaas_sale_gets_its_charges(self):
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='tok', sandbox=False)
        fake = FakeAsaas(self.company.cnpj)
        with patch('apps.integrations.asaas.request', fake):
            r = self.api('post', '/sale', self.body(payment_method='PARCELADO NO ASAAS', contact_id=self.customer().pk))
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['warnings'], [])
        self.assertEqual(len(fake.made('POST', '/payments')), 3)
        self.assertFalse(Sale.objects.get(pk=r.json()['id']).receivables.filter(asaas_id='').exists())

    def test_asaas_failure_is_a_warning_and_keeps_the_sale(self):
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='tok', sandbox=False)

        def down(*args, **kwargs):
            raise ValidationError('Asaas fora do ar')

        with patch('apps.integrations.asaas.request', down):
            r = self.api('post', '/sale', self.body(payment_method='ASAAS', contact_id=self.customer().pk))
        self.assertEqual(r.status_code, 201, r.content)
        self.assertIn('Cobranças no Asaas não geradas: Asaas fora do ar', r.json()['warnings'])
        self.assertEqual(Sale.objects.get(pk=r.json()['id']).receivables.count(), 3)

    def test_other_payment_methods_never_touch_asaas(self):
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='tok', sandbox=False)
        fake = FakeAsaas(self.company.cnpj)
        with patch('apps.integrations.asaas.request', fake):
            self.assertEqual(self.api('post', '/sale', self.body(payment_method='PIX')).status_code, 201)
        self.assertEqual(fake.calls, [])


class DueDayTests(FormBase):
    TODAY = date(2026, 12, 1)

    def setUp(self):
        super().setUp()
        self.sale2.receivables.all().delete()  # the base starts with a paid R$ 12.000
        patcher = patch('django.utils.timezone.localdate', lambda *a: self.TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self):
        return self.client.get(f'/api/public/contract-form/{self.form().token}').json()

    def submit(self, **over):
        return self.post_form(self.form().token, **over)

    def dates(self, **filters):
        return list(self.sale2.receivables.filter(**filters).order_by('date', 'id').values_list('date', flat=True))

    def test_form_exposes_the_days_and_asks_only_for_installment_sales(self):
        self.assertEqual(self.get()['due_days'], list(DUE_DAYS))
        self.assertFalse(self.get()['asks_due_day'])  # nothing scheduled
        self.installments(1, '12000')
        self.assertFalse(self.get()['asks_due_day'])  # one payment: à vista
        self.installments(2)
        self.assertTrue(self.get()['asks_due_day'])

    def test_down_payment_plus_one_installment_asks(self):
        self.tx('2000', date(2026, 12, 20), part=SalePart.DOWN_PAYMENT)
        self.tx('10000', date(2027, 1, 10))
        self.assertTrue(self.get()['asks_due_day'])

    def test_fully_paid_installments_do_not_ask(self):
        self.installments(3, status=REALIZED)
        self.assertFalse(self.get()['asks_due_day'])

    def test_due_day_must_be_one_of_the_days(self):
        self.installments(3)
        for bad in (None, 31, '5', -5, 0, 7, True):
            self.assertEqual(self.errors(self.submit(due_day=bad))['due_day'], 'Escolha um dos dias', bad)
        errors = self.errors(self.submit(name=' ', due_day=31))
        self.assertEqual({'name', 'due_day'}, set(errors))
        self.assertEqual(self.dates(), [date(2026, 12, 10), date(2027, 1, 10), date(2027, 2, 10)])  # nothing moved

    def test_ignored_when_it_does_not_apply(self):
        self.installments(1, '12000')
        self.assertEqual(self.submit(due_day=31).status_code, 204)
        self.assertIsNone(self.form().due_day)
        self.assertEqual(self.dates(), [date(2026, 12, 10)])

    def test_first_installment_goes_to_the_day_in_its_month_and_the_rest_follow(self):
        self.installments(3)  # 10/12, 10/01, 10/02
        self.assertEqual(self.submit(due_day=20).status_code, 204)
        self.assertEqual(self.dates(), [date(2026, 12, 20), date(2027, 1, 20), date(2027, 2, 20)])
        self.assertEqual(self.form().due_day, 20)
        self.assertEqual(set(self.sale2.receivables.values_list('amount', flat=True)), {Decimal('1000')})

    def test_rolls_forward_when_not_after_today(self):
        self.installments(2, first=date(2026, 11, 20))
        self.assertEqual(self.submit(due_day=5).status_code, 204)  # 05/11 is past: December
        first, second = self.sale2.receivables.order_by('date', 'id')
        self.assertEqual((first.date, second.date), (date(2026, 12, 5), date(2027, 1, 5)))
        self.assertEqual((first.competence, second.competence), (date(2026, 12, 1), date(2027, 1, 1)))

    def test_not_before_or_on_the_down_payment(self):
        self.tx('2000', date(2026, 12, 20), part=SalePart.DOWN_PAYMENT)
        self.installments(2, first=date(2026, 12, 10))
        self.assertEqual(self.submit(due_day=15).status_code, 204)
        self.assertEqual(self.dates(sale_part=SalePart.INSTALLMENT), [date(2027, 1, 15), date(2027, 2, 15)])
        self.assertEqual(self.dates(sale_part=SalePart.DOWN_PAYMENT), [date(2026, 12, 20)])

    def test_realized_and_deposit_stay(self):
        paid = self.tx('1000', date(2026, 11, 10), status=REALIZED)
        deposit = self.tx('500', date(2026, 11, 15), part=SalePart.DEPOSIT)
        self.installments(2, first=date(2026, 12, 10))
        self.assertEqual(self.submit(due_day=25).status_code, 204)
        self.assertEqual(self.dates(sale_part=SalePart.INSTALLMENT, status=PLANNED), [date(2026, 12, 25), date(2027, 1, 25)])
        paid.refresh_from_db(), deposit.refresh_from_db()
        self.assertEqual((paid.date, deposit.date), (date(2026, 11, 10), date(2026, 11, 15)))

    def charged(self):
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='tok', sandbox=False)
        txs = self.installments(2)
        for n, tx in enumerate(txs, 1):
            Transaction.objects.filter(pk=tx.pk).update(asaas_id=f'pay_{n}')
        return txs

    def test_the_asaas_charge_moves_with_the_installment(self):
        self.charged()
        fake = FakeAsaas(self.company.cnpj)
        with patch('apps.integrations.asaas.request', fake):
            self.assertEqual(self.submit(due_day=20).status_code, 204)
        self.assertEqual({c[1] for c in fake.calls if c[0] == 'PUT'}, {'/payments/pay_1', '/payments/pay_2'})
        self.assertEqual(self.dates(), [date(2026, 12, 20), date(2027, 1, 20)])
        self.assertFalse(any('Vencimento no Asaas' in n[2] for n in self.notices()))

    def test_asaas_failure_only_reaches_the_review_notice(self):
        self.charged()

        def down(*args, **kwargs):
            raise ValidationError('Asaas fora do ar')

        with patch('apps.integrations.asaas.request', down):
            r = self.submit(due_day=20)
        self.assertEqual(r.status_code, 204, r.content)
        self.assertEqual(self.dates(), [date(2026, 12, 20), date(2027, 1, 20)])  # the local date changed anyway
        self.assertNotIn('Asaas', r.content.decode())
        self.assertIn('Vencimento no Asaas não alterado: Asaas fora do ar', self.notices()[0][2])

    def test_the_contract_clause_reads_the_new_dates(self):
        self.installments(3)
        self.assertEqual(self.submit(due_day=20).status_code, 204)
        clause = payment_clause(self.sale2, [])
        self.assertIn(f'primeiro pagamento no dia {_date(date(2026, 12, 20))}', clause)
        self.assertIn('3 parcelas de R$ 1.000,00', clause)
        self.assertIn('as demais no mesmo dia dos meses subsequentes', clause)

    def test_form_out_shows_the_chosen_day(self):
        self.installments(2)
        self.submit(due_day=15)
        body = self.api('get', f'/sale/{self.sale2.pk}/contract/form').json()
        self.assertEqual(body['due_day'], 15)


class AddOnTests(ContractBase):
    def add_on(self, name, deliverables='', **extra):
        return AddOn.objects.create(name=name, deliverables=deliverables, **extra)

    def test_contract_lists_add_ons_by_name_then_the_extras(self):
        self.sale2.add_ons.set([self.add_on('Landing Page', 'Página 1\nPágina 2'), self.add_on('CRM', 'Implantação')])
        self.installments(12)
        self.method('ASAAS')
        html = self.generate().html
        self.assertIn('<ul><li><span data-type="auto" data-id="adicionais">Implantação</span></li><li><span data-type="auto" data-id="adicionais">Página 1</span></li><li><span data-type="auto" data-id="adicionais">Página 2</span></li><li><span data-type="auto" data-id="adicionais">Bônus 1</span></li><li><span data-type="auto" data-id="adicionais">Bônus 2</span></li></ul>', html)

    def test_only_extras_or_only_add_ons_or_nothing(self):
        self.installments(12)
        self.method('ASAAS')
        self.assertIn('<ul><li><span data-type="auto" data-id="adicionais">Bônus 1</span></li><li><span data-type="auto" data-id="adicionais">Bônus 2</span></li></ul>', self.generate().html)
        self.sale2.add_ons.set([self.add_on('CRM', 'Implantação')])
        Sale.objects.filter(pk=self.sale2.pk).update(contract_extras='')
        html = self.generate().html
        self.assertIn('<ul><li><span data-type="auto" data-id="adicionais">Implantação</span></li></ul>', html)
        self.assertNotIn('Bônus', html)
        self.sale2.add_ons.clear()
        self.assertNotIn('Implantação', self.generate().html)

    def test_crud(self):
        r = self.api('post', '/add-on', {'name': ' Tráfego  Pago ', 'deliverables': ' 01 campanha \n02 relatórios '})
        self.assertEqual(r.status_code, 201, r.content)
        add_on = r.json()
        self.assertEqual((add_on['name'], add_on['active'], add_on['deliverables']), ('Tráfego Pago', True, '01 campanha \n02 relatórios'))
        self.assertEqual(self.api('post', '/add-on', {'name': 'tráfego pago'}).status_code, 400)  # name is unique, any case
        r = self.api('patch', f'/add-on/{add_on["id"]}', {'active': False, 'deliverables': 'Só um'})
        self.assertEqual((r.json()['active'], r.json()['deliverables']), (False, 'Só um'))
        self.assertEqual(self.api('get', '/add-on?active=true').json(), [])
        self.assertEqual(len(self.api('get', '/add-on').json()), 1)
        self.assertEqual(self.api('delete', f'/add-on/{add_on["id"]}').status_code, 204)
        self.assertFalse(AddOn.objects.exists())

    def test_crud_needs_the_sales_permissions(self):
        legal = User.objects.create_user(email='leg@test.com', password='Str@ngPassw8rd2026', role=Role.LEGAL)  # views sales only
        self.assertEqual(self.api('get', '/add-on', user=legal).status_code, 200)
        self.assertEqual(self.api('post', '/add-on', {'name': 'X'}, user=legal).status_code, 403)

    def test_sale_add_ons_in_and_out(self):
        crm, lp = self.add_on('CRM'), self.add_on('Landing Page')
        r = self.api('post', '/sale', {'company_id': self.company.pk, 'date': '2026-12-01', 'amount': '100', 'add_on_ids': [lp.pk, crm.pk]})
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertEqual((sorted(body['add_on_ids']), body['add_on_names']), (sorted([crm.pk, lp.pk]), ['CRM', 'Landing Page']))
        url = f'/sale/{body["id"]}'
        self.assertEqual(self.api('patch', url, {'notes': 'x'}).json()['add_on_names'], ['CRM', 'Landing Page'])  # untouched
        self.assertEqual(self.api('patch', url, {'add_on_ids': [lp.pk]}).json()['add_on_names'], ['Landing Page'])
        self.assertEqual(self.api('get', url).json()['add_on_ids'], [lp.pk])
        self.assertEqual(self.api('patch', url, {'add_on_ids': []}).json()['add_on_ids'], [])

    def test_unknown_add_on_is_rejected(self):
        r = self.api('post', '/sale', {'company_id': self.company.pk, 'date': '2026-12-01', 'amount': '100', 'add_on_ids': [999]})
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(self.api('patch', f'/sale/{self.sale2.pk}', {'add_on_ids': [999]}).status_code, 400)


class PipedriveAddOnTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        Company.objects.create(name='A', cnpj='81585365000127')
        Salesperson.objects.create(name='Renato Luciano')
        finance.create_subgroup_service(name='Assessorias', group=Group.OPERATING_REVENUE)
        pipedrive.generate_credentials_service(user=self.admin)
        self.crm = AddOn.objects.create(name='Implementação de CRM')
        self.lp = AddOn.objects.create(name='Landing Page')
        AddOn.objects.create(name='Formulário', active=False)

    def deal(self, add_ons):
        event = pipedrive.receive_deal_service(payload={**DEAL, 'add_ons': add_ons})
        self.assertEqual(event.status, 'processed', event.message)
        return event, set(event.sale.add_ons.values_list('name', flat=True))

    def test_list(self):
        event, names = self.deal(['implementacao de crm', 'LANDING PAGE'])
        self.assertEqual(names, {'Implementação de CRM', 'Landing Page'})
        self.assertNotIn('Adicional', event.message)

    def test_text_separated_by_commas_semicolons_and_line_breaks(self):
        _, names = self.deal('Implementação de CRM, Landing Page')
        self.assertEqual(names, {'Implementação de CRM', 'Landing Page'})
        WebhookEvent.objects.all().delete()
        Sale.objects.all().delete()
        _, names = self.deal('Landing Page;\nImplementação de CRM ;')
        self.assertEqual(names, {'Implementação de CRM', 'Landing Page'})

    def test_no_add_on_option_is_ignored_and_unknown_or_inactive_ones_warn(self):
        event, names = self.deal(['Não possui adicionais', 'Não tem CRM!', 'não possui', 'Landing Page', 'Tráfego Pago', 'Formulário'])
        self.assertEqual(names, {'Landing Page'})
        self.assertEqual(event.message.splitlines(), [
            'Data da 1ª parcela vazia: parcelas geradas quando o cliente enviar o formulário',
            'Adicional não cadastrado: Tráfego Pago', 'Adicional não cadastrado: Formulário'])

    def test_crm_implementation_field_adds_to_add_ons(self):
        event = pipedrive.receive_deal_service(payload={**DEAL, 'add_ons': 'Landing Page', 'crm_implementation': 'Implementação de CRM'})
        self.assertEqual(set(event.sale.add_ons.values_list('name', flat=True)), {'Implementação de CRM', 'Landing Page'})
        event = pipedrive.receive_deal_service(payload={**DEAL, 'deal_id': DEAL['deal_id'] + 1, 'crm_implementation': 'Não tem CRM!'})
        self.assertEqual((event.sale.add_ons.count(), event.message),
                         (0, 'Data da 1ª parcela vazia: parcelas geradas quando o cliente enviar o formulário'))

    def test_missing_field_changes_nothing(self):
        event = pipedrive.receive_deal_service(payload=DEAL)
        self.assertEqual((event.status, event.sale.add_ons.count(), event.message),
                         ('processed', 0, 'Data da 1ª parcela vazia: parcelas geradas quando o cliente enviar o formulário'))
