import base64
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from ninja_jwt.tokens import AccessToken

from api.tests.tests_asaas import FakeAsaas
from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Contact, Group, SalePart, Transaction
from apps.integrations.models import AsaasConfig, PipedriveConfig, WebhookEvent
from apps.sales.models import Commission, ContractForm, Plan, Product, Sale, Salesperson
from apps.users.models import Role, User

DEAL = {
    'deal_id': 1234, 'person_id': 567, 'person_name': 'Fulano da Silva', 'person_email': 'Fulano@Empresa.com',
    'person_phone': '51999990000', 'client_document': '12.345.678/0001-90', 'client_postal_code': '90000-000', 'client_address_number': '10',
    'client_address_complement': '', 'client_district': 'Centro', 'company_document': '81.585.365/0001-27',
    'proposal_value': 'R$ 28.996,98', 'product': 'ASSESSORIAS', 'owner_name': 'renato luciano', 'installments': '10',
    'payment_method': 'PARCELADO NO ASAAS', 'notes': 'Obs', 'signed_date': '19/11/2026',
}


class PipedriveWebhookTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.renato = Salesperson.objects.create(name='Renato Luciano')
        self.subgroup = finance.create_subgroup_service(name='Assessorias', group=Group.OPERATING_REVENUE)
        r = self.client.post('/api/integrations/pipedrive/credentials', headers=self.auth())
        self.assertEqual(r.status_code, 200, r.content)
        creds = r.json()
        self.basic = 'Basic ' + base64.b64encode(f'{creds["username"]}:{creds["password"]}'.encode()).decode()

    def auth(self, user=None):
        return {'Authorization': f'Bearer {AccessToken.for_user(user or self.admin)}'}  # type:ignore

    def post(self, body, auth=None):
        return self.client.post('/api/webhooks/pipedrive/deal', data=body, content_type='application/json',
                                headers={'Authorization': auth or self.basic})

    def test_customer_without_address_is_imported(self):
        r = self.post({**DEAL, 'client_district': ''}).json()

        self.assertEqual(r['status'], 'processed', r)
        sale = Sale.objects.get()
        self.assertEqual(sale.contact.address_district, '')
        self.assertEqual(finance.customer_missing(sale.contact), ['bairro'])

    def test_optional_extra_commissions(self):
        advisor, scheduler = Salesperson.objects.create(name='Amanda'), Salesperson.objects.create(name='Wagner', crm_amount=250)
        matheus = Salesperson.objects.create(name='Matheus', crm_amount=500)
        r = self.post({**DEAL, 'advisor_name': 'amanda', 'advisor_percent': '5', 'scheduler_name': 'Ninguém',
                       'scheduler_amount': 'R$ 150,00', 'crm': 'Equipe Grupo Enriquecedor'})
        sale = Sale.objects.get()
        self.assertEqual(sale.delivery_responsible, advisor)
        self.assertEqual(sorted(sale.commissions.values_list('salesperson', 'kind', 'percent', 'fixed_amount')),
                         sorted([(self.renato.pk, 'seller', Decimal('10'), None), (advisor.pk, 'advisor', Decimal('5'), None),
                                 (scheduler.pk, 'crm', None, Decimal('250')), (matheus.pk, 'crm', None, Decimal('500'))]))
        self.assertIn('Ninguém', WebhookEvent.objects.get().message, r.content)

    def test_rejects_without_credentials(self):
        self.assertEqual(self.post(DEAL, auth='Basic ' + base64.b64encode(b'x:y').decode()).status_code, 401)
        self.assertEqual(self.client.post('/api/webhooks/pipedrive/deal', data=DEAL, content_type='application/json').status_code, 401)
        self.assertFalse(WebhookEvent.objects.exists())

    def test_imports_signed_deal_once(self):
        r = self.post(DEAL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['status'], 'processed', r.json())
        sale = Sale.objects.get()
        self.assertEqual((sale.amount, sale.date, sale.installments_count, sale.payment_method, sale.pipedrive_id),
                         (Decimal('28996.98'), date(2026, 11, 19), 10, 'PARCELADO NO ASAAS', 1234))
        self.assertEqual((sale.contact.document, sale.contact.email, sale.contact.pipedrive_id), ('12345678000190', 'fulano@empresa.com', 567))
        self.assertEqual((sale.product.name, sale.salesperson_id), ('ASSESSORIAS', self.renato.pk))
        self.assertEqual(Commission.objects.get().percent, Decimal('10'))
        self.assertFalse(Transaction.objects.exists())  # no dates: no receivables
        self.assertEqual(self.post(DEAL).json()['status'], 'ignored')  # Pipedrive retry
        self.assertEqual(Sale.objects.count(), 1)

    def test_reuses_contact_by_document_and_product_by_name(self):
        Contact.objects.create(name='Fulano', document='12345678000190')
        Product.objects.create(name='Assessorias')
        self.post(DEAL)
        self.assertEqual((Contact.objects.count(), Product.objects.count()), (1, 1))
        self.assertEqual(Contact.objects.get().pipedrive_id, 567)

    def test_plan_reused_by_name_or_created(self):
        plan = Plan.objects.create(name='Starter', nfe_skus=['AP01'])
        self.post({**DEAL, 'plan': 'starter'})
        self.post({**DEAL, 'deal_id': 1235, 'plan': 'Plano PRO (04 Assessorias)'})
        self.assertEqual(Sale.objects.get(pipedrive_id=1234).plan, plan)
        self.assertEqual(Sale.objects.get(pipedrive_id=1235).plan.name, 'Plano PRO')

    def test_receivables_when_dates_come(self):
        PipedriveConfig.objects.update(subgroup=self.subgroup)
        r = self.post({**DEAL, 'down_payment': '2.996,98', 'down_payment_date': '2026-11-20', 'first_installment_date': '2026-12-10'})
        self.assertEqual(r.json()['status'], 'processed', r.json())
        txs = Transaction.objects.order_by('date')
        self.assertEqual(txs.count(), 11)
        self.assertEqual((txs[0].amount, txs[0].date), (Decimal('2996.98'), date(2026, 11, 20)))
        self.assertEqual(sum(t.amount for t in txs), Decimal('28996.98'))

    def test_empty_first_date_generates_only_the_down_payment_and_asks_the_due_day(self):
        PipedriveConfig.objects.update(subgroup=self.subgroup)
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='deferred-down-payment')
        fake = FakeAsaas(self.company.cnpj)

        with patch('apps.integrations.asaas.request', fake), \
                patch('django.utils.timezone.localdate', lambda *a: date(2026, 11, 19)):
            result = self.post({**DEAL, 'installments': 2, 'down_payment': '2.996,98',
                                'down_payment_date': '2026-11-20', 'first_installment_date': ''}).json()

        self.assertEqual(result['status'], 'processed', result)
        self.assertIn('Data da 1ª parcela vazia: parcelas geradas quando o cliente enviar o formulário', result['message'])
        sale = Sale.objects.get()
        self.assertEqual(sale.installments_count, 2)
        tx = sale.receivables.get()
        self.assertEqual((tx.sale_part, tx.amount, tx.date, tx.subgroup_id),
                         (SalePart.DOWN_PAYMENT, Decimal('2996.98'), date(2026, 11, 20), self.subgroup.pk))
        self.assertTrue(tx.asaas_id)
        self.assertEqual([c[2]['dueDate'] for c in fake.made('POST', '/payments')], ['2026-11-20'])
        form = ContractForm.objects.create(sale=sale, created_by=self.admin)
        self.assertTrue(self.client.get(f'/api/public/contract-form/{form.token}').json()['asks_due_day'])

    def test_empty_first_date_without_down_payment_generates_nothing_and_asks_the_due_day(self):
        PipedriveConfig.objects.update(subgroup=self.subgroup)

        result = self.post({**DEAL, 'installments': 2, 'first_installment_date': ''}).json()

        self.assertEqual(result['status'], 'processed', result)
        self.assertIn('Data da 1ª parcela vazia: parcelas geradas quando o cliente enviar o formulário', result['message'])
        sale = Sale.objects.get()
        self.assertFalse(sale.receivables.exists())
        form = ContractForm.objects.create(sale=sale, created_by=self.admin)
        self.assertTrue(self.client.get(f'/api/public/contract-form/{form.token}').json()['asks_due_day'])

    def test_empty_first_date_down_payment_still_requires_the_subgroup(self):
        result = self.post({**DEAL, 'installments': 2, 'down_payment': '2.996,98',
                            'first_installment_date': ''}).json()

        self.assertEqual(result['status'], 'processed', result)
        self.assertIn('Data da 1ª parcela vazia: parcelas geradas quando o cliente enviar o formulário', result['message'])
        self.assertIn('Parcelas não geradas: defina o subgrupo das parcelas em Integrações', result['message'])
        self.assertFalse(Transaction.objects.exists())

    def test_saves_the_ad_attribution(self):
        for deal_id, utm, ad_id in ((1, 'Criativo 03--120212345678901234', '120212345678901234'),
                                    (2, '120212345678901234-video', '120212345678901234'), (3, 'Criativo 2026', '')):
            r = self.post({**DEAL, 'deal_id': deal_id, 'fbclid': f' IwAR{deal_id} ', 'utm_content': utm}).json()
            self.assertEqual(r['status'], 'processed', r)
            sale = Sale.objects.get(pipedrive_id=deal_id)
            self.assertEqual((sale.fbclid, sale.utm_content, sale.ad_id), (f'IwAR{deal_id}', utm, ad_id))
        r = self.post({**DEAL, 'deal_id': 4, 'fbclid': 'x' * 600, 'utm_content': None}).json()
        self.assertEqual(r['status'], 'processed', r)
        self.assertEqual(len(Sale.objects.get(pipedrive_id=4).fbclid), 500)

    def test_resent_deal_fills_only_the_missing_attribution(self):
        self.post(DEAL)
        sale = Sale.objects.get()
        Sale.objects.filter(pk=sale.pk).update(notes='edited')

        r = self.post({**DEAL, 'notes': 'other', 'proposal_value': '1', 'fbclid': 'IwAR1', 'utm_content': 'A--120212345678901234'}).json()

        self.assertEqual((r['status'], r['message']), ('ignored', 'Negócio já importado'))
        sale.refresh_from_db()
        self.assertEqual((sale.fbclid, sale.utm_content, sale.ad_id), ('IwAR1', 'A--120212345678901234', '120212345678901234'))
        self.assertEqual((sale.notes, sale.amount), ('edited', Decimal('28996.98')))

        self.post({**DEAL, 'fbclid': 'new', 'utm_content': 'B--999999999999999999'})  # never overwrites
        sale.refresh_from_db()
        self.assertEqual((sale.fbclid, sale.utm_content, sale.ad_id), ('IwAR1', 'A--120212345678901234', '120212345678901234'))

    def test_first_installment_on_down_payment_day_moves_to_next_month(self):
        PipedriveConfig.objects.update(subgroup=self.subgroup)
        r = self.post({**DEAL, 'down_payment': '2.996,98', 'down_payment_date': '2026-11-30', 'first_installment_date': '2026-11-30'}).json()
        self.assertEqual(r['status'], 'processed', r)
        self.assertIn('1ª parcela (30/11/2026) não pode ser no dia da entrada ou antes: movida para 30/12/2026', r['message'])
        txs = Transaction.objects.order_by('date')
        self.assertEqual(txs.count(), 11)
        self.assertEqual((txs[0].amount, txs[0].date), (Decimal('2996.98'), date(2026, 11, 30)))
        self.assertEqual(txs[1].date, date(2026, 12, 30))
        self.assertEqual(sum(t.amount for t in txs), Decimal('28996.98'))

    def test_first_installment_before_down_payment_clamps_to_month_end(self):
        PipedriveConfig.objects.update(subgroup=self.subgroup)
        r = self.post({**DEAL, 'down_payment': '2.996,98', 'down_payment_date': '2027-01-31', 'first_installment_date': '2027-01-31'}).json()
        self.assertEqual(r['status'], 'processed', r)
        self.assertIn('movida para 28/02/2027', r['message'])
        txs = Transaction.objects.order_by('date')
        self.assertEqual((txs[0].amount, txs[0].date), (Decimal('2996.98'), date(2027, 1, 31)))
        self.assertEqual(txs[1].date, date(2027, 2, 28))

    def test_first_installment_kept_without_down_payment(self):
        PipedriveConfig.objects.update(subgroup=self.subgroup)
        r = self.post({**DEAL, 'first_installment_date': '2026-11-19'}).json()
        self.assertEqual(r['status'], 'processed', r)
        self.assertNotIn('1ª parcela', r['message'])
        self.assertEqual(Transaction.objects.order_by('date').first().date, date(2026, 11, 19))

    def test_error_is_logged_and_can_be_reprocessed(self):
        r = self.post({**DEAL, 'company_document': '00.000.000/0001-00'})
        self.assertEqual((r.status_code, r.json()['status']), (200, 'error'))
        self.assertIn('CNPJ', r.json()['message'])
        event = WebhookEvent.objects.get()
        Company.objects.filter(pk=self.company.pk).update(cnpj='00000000000100')
        r = self.client.post(f'/api/integrations/events/{event.pk}/reprocess', headers=self.auth())
        self.assertEqual(r.json()['status'], 'processed', r.json())
        self.assertEqual(Sale.objects.count(), 1)

    def test_failed_deal_can_be_edited_and_reprocessed(self):
        self.post({**DEAL, 'company_document': '00.000.000/0001-00'})
        event = WebhookEvent.objects.get()
        url = f'/api/integrations/events/{event.pk}'
        r = self.client.put(url, data={'payload': {**event.payload, 'company_document': self.company.cnpj}},
                             content_type='application/json', headers=self.auth())
        self.assertEqual(r.json()['status'], 'processed', r.json())
        self.assertEqual(WebhookEvent.objects.get().payload['company_document'], self.company.cnpj)
        r = self.client.put(url, data={'payload': DEAL}, content_type='application/json', headers=self.auth())
        self.assertEqual(r.status_code, 400)  # only failed events are editable

    def test_missing_fields_and_unknown_seller(self):
        self.assertEqual(self.post({'deal_id': 1}).json()['status'], 'error')
        r = self.post({**DEAL, 'owner_name': 'Ninguém'}).json()
        self.assertEqual(r['status'], 'processed')
        self.assertIn('não encontrado', r['message'])
        self.assertFalse(Commission.objects.exists())

    def test_admin_only(self):
        member = User.objects.create_user(email='f@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.assertEqual(self.client.get('/api/integrations/events', headers=self.auth(member)).status_code, 403)

    def test_trailing_slash_url(self):
        r = self.client.post('/api/webhooks/pipedrive/deal/', data=DEAL, content_type='application/json',
                             headers={'Authorization': self.basic})
        self.assertEqual((r.status_code, r.json()['status']), (200, 'processed'), r.content)

    def test_free_text_dates_do_not_block_the_sale(self):
        PipedriveConfig.objects.update(subgroup=self.subgroup)
        r = self.post({**DEAL, 'down_payment': '2.400', 'down_payment_date': '2400', 'first_installment_date': '5/12/26'}).json()
        self.assertEqual(r['status'], 'processed', r)
        self.assertIn('Data da entrada inválida ("2400")', r['message'])
        first = Transaction.objects.order_by('date', 'amount')
        self.assertEqual((first[0].date, first[0].amount), (date(2026, 11, 19), Decimal('2400')))  # sale date
        self.assertEqual(first[1].date, date(2026, 12, 5))
        r = self.post({**DEAL, 'deal_id': 99, 'down_payment': '', 'down_payment_date': 'sem entrada',
                       'first_installment_date': 'a combinar', 'signed_date': '2026-11-19T00:00:00Z'}).json()
        self.assertEqual(r['status'], 'processed', r)
        self.assertEqual(r['message'], 'Data da 1ª parcela inválida ("a combinar"): parcelas não geradas')
        self.assertEqual(Sale.objects.get(pipedrive_id=99).date, date(2026, 11, 19))

    def test_company_by_pipedrive_label(self):
        Company.objects.filter(pk=self.company.pk).update(pipedrive_label='CNPJ OHenriquecedor')
        Company.objects.create(name='B', cnpj='66891934000179', pipedrive_label='CNPJ Grupo Enriquecedor')
        r = self.post({**DEAL, 'company_document': 'cnpj ohenriquecedor'}).json()
        self.assertEqual(r['status'], 'processed', r)
        self.assertEqual(Sale.objects.get().company_id, self.company.pk)
