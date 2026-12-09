import hashlib
import hmac
import json
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from ninja_jwt.tokens import AccessToken

from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import (
    Account,
    Contact,
    ContactKind,
    Group,
    Invoice,
    SalePart,
    Transaction,
    TransactionStatus,
    TransactionType,
)
from apps.integrations.kiwify import cents_to_money
from apps.integrations.models import KiwifyConfig, WebhookEvent, WhatsAppConfig
from apps.sales.contract_form import send_form_automatically
from apps.sales.models import Commission, ContractForm, Plan, Product, Sale, SaleStatus, Salesperson
from apps.sales.services import create_sale_service, list_sale_commissions_service
from apps.users.models import Role, User

ORDER_ID = '9b1c2d3e-0000-4000-8000-000000000001'
TOKEN = 'test-secret'


def legacy_order(order_id=ORDER_ID):
    return {
        'order_id': order_id,
        'order_ref': f'KW-{order_id[-4:]}',
        'order_status': 'paid',
        'webhook_event_type': 'order_approved',
        'payment_method': 'credit_card',
        'installments': '3',
        'approved_date': '2026-12-09 14:03',
        'Product': {'product_id': 'prod-1', 'product_name': 'Treinamento'},
        'Customer': {
            'full_name': 'Maria da Silva', 'email': 'Maria@Example.com', 'mobile': '+55 11 91234-5678',
            'CPF': '123.456.789-00', 'street': 'Rua A', 'number': '10', 'complement': 'Sala 2',
            'neighborhood': 'Centro', 'city': 'São Paulo', 'state': 'sp', 'zipcode': '01001-000',
        },
        'Commissions': {
            'charge_amount': 99700, 'product_base_price': 99700, 'kiwify_fee': 5000,
            'settlement_amount': 99700, 'my_commission': 90000, 'currency': 'BRL',
        },
    }


def api_order(order_id='9b1c2d3e-0000-4000-8000-000000000002'):
    return {
        'id': order_id,
        'reference': 'API-1002',
        'status': 'paid',
        'payment_method': 'pix',
        'installments': 1,
        'approved_date': '2026-12-10T10:20:30-03:00',
        'product': {'id': 'prod-1', 'name': 'Treinamento'},
        'customer': {
            'name': 'João Souza', 'email': 'joao@example.com', 'mobile': '11999998888', 'cpf': '987.654.321-00',
            'address': {
                'street': 'Rua B', 'number': '20', 'complement': '', 'neighborhood': 'Bela Vista',
                'city': 'São Paulo', 'state': 'SP', 'zipcode': '01310-100',
            },
        },
        'payment': {'charge_amount': '125050', 'fee': '12550'},
    }


class KiwifyTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.finance_user = User.objects.create_user(email='fin@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.other_company = Company.objects.create(name='B', cnpj='11222333000181')
        self.finance_user.companies.add(self.company)
        self.account = Account.objects.create(company=self.company, name='Kiwify')
        self.revenue = finance.create_subgroup_service(name='Treinamentos', group=Group.OPERATING_REVENUE)
        self.fee_group = finance.create_subgroup_service(name='Taxas de checkout', group=Group.VARIABLE_COSTS)
        self.fee_contact = Contact.objects.create(name='Kiwify', kind=ContactKind.SUPPLIER)
        self.product = Product.objects.create(name='Treinamento')
        self.plan = Plan.objects.create(name='Treinamento online', requires_contract=False)
        self.seller = Salesperson.objects.create(name='Vendedor')
        self.config = KiwifyConfig.objects.create(
            pk=1, token=TOKEN, user=self.admin, company=self.company, account=self.account,
            revenue_subgroup=self.revenue, fee_subgroup=self.fee_group, fee_contact=self.fee_contact,
            product=self.product, plan=self.plan,
        )

    def auth(self, user=None):
        return {'Authorization': f'Bearer {AccessToken.for_user(user or self.admin)}'}  # type:ignore

    def api(self, method, path, body=None, user=None):
        return getattr(self.client, method)(f'/api{path}', data=body, content_type='application/json',
                                            headers=self.auth(user))

    def post(self, payload, *, token=TOKEN):
        body = payload if isinstance(payload, (str, bytes)) else json.dumps(payload, separators=(',', ':'))
        raw = body.encode() if isinstance(body, str) else body
        signature = hmac.new(token.encode(), raw, hashlib.sha1).hexdigest()
        return self.client.post(f'/api/webhooks/kiwify?signature={signature}', data=raw, content_type='application/json')

    def config_body(self, **overrides):
        body = {
            'token': None, 'user_id': self.admin.pk, 'company_id': self.company.pk, 'account_id': self.account.pk,
            'revenue_subgroup_id': self.revenue.pk, 'fee_subgroup_id': self.fee_group.pk,
            'fee_contact_id': self.fee_contact.pk, 'product_id': self.product.pk, 'plan_id': self.plan.pk,
        }
        body.update(overrides)
        return body

    def test_signature_test_vector_and_authentication_failures(self):
        token = 'kiwify-token-de-teste'
        KiwifyConfig.objects.filter(pk=1).update(token=token)
        raw = (b'{"order_id":"9b1c2d3e-0000-4000-8000-000000000001","order_status":"paid",'
               b'"webhook_event_type":"order_approved"}')
        signature = 'bf18f352a4f981b91dfa3f6d8742a81080ab8c86'
        response = self.client.post(f'/api/webhooks/kiwify?signature={signature}', data=raw, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(WebhookEvent.objects.get().source, 'kiwify')

        self.assertEqual(self.client.post('/api/webhooks/kiwify', data=raw, content_type='application/json').status_code, 401)
        self.assertEqual(self.client.post('/api/webhooks/kiwify?signature=bad', data=raw,
                                          content_type='application/json').status_code, 401)
        KiwifyConfig.objects.filter(pk=1).update(token='')
        self.assertEqual(self.post(raw, token='').status_code, 401)

        processed = WebhookEvent.objects.get(key='9b1c2d3e-0000-4000-8000-000000000001')
        rejected = list(WebhookEvent.objects.filter(key='recusado').order_by('id'))
        self.assertEqual(len(rejected), 3)
        self.assertEqual([e.status for e in rejected], ['error'] * 3)
        self.assertIn('sem o parâmetro signature', rejected[0].message)
        self.assertIn('Assinatura inválida', rejected[1].message)
        self.assertEqual(rejected[1].payload['query_keys'], ['signature'])
        self.assertEqual(rejected[1].payload['body']['order_status'], 'paid')
        self.assertIn('não configurado', rejected[2].message)
        self.assertFalse(Sale.objects.exclude(pk=processed.sale_id).exists())

        response = self.client.post(f'/api/integrations/events/{rejected[1].pk}/reprocess', headers=self.auth(self.admin))
        self.assertEqual(response.status_code, 400, response.content)

    @patch('apps.integrations.openwa.send_text')
    def test_approved_legacy_order_creates_sale_and_realized_cash_movements(self, whatsapp):
        response = self.post(legacy_order())

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['status'], 'processed', response.json())
        sale = Sale.objects.get()
        self.assertEqual((sale.amount, sale.date, sale.kiwify_order_id), (Decimal('997.00'), date(2026, 12, 9), ORDER_ID))
        self.assertEqual((sale.company, sale.product, sale.plan), (self.company, self.product, self.plan))
        self.assertEqual(sale.invoice_mode, 'product')
        self.assertEqual((sale.payment_method, sale.installments_count), ('Cartão de crédito', 3))
        self.assertEqual(sale.notes, f'Kiwify: pedido KW-{ORDER_ID[-4:]}')
        self.assertIsNone(sale.contract_signed_at)
        self.assertFalse(Commission.objects.exists())
        self.assertFalse(ContractForm.objects.exists())
        whatsapp.assert_not_called()

        contact = sale.contact
        self.assertEqual((contact.kind, contact.name, contact.email), (ContactKind.CUSTOMER, 'Maria da Silva', 'maria@example.com'))
        self.assertEqual((contact.document, contact.postal_code, contact.address_state), ('12345678900', '01001000', 'SP'))
        inflow = Transaction.objects.get(type=TransactionType.INFLOW)
        self.assertEqual((inflow.amount, inflow.status, inflow.date), (Decimal('997.00'), TransactionStatus.REALIZED, date(2026, 12, 9)))
        self.assertEqual((inflow.account, inflow.subgroup, inflow.sale, inflow.sale_part),
                         (self.account, self.revenue, sale, SalePart.INSTALLMENT))
        self.assertEqual(inflow.reference, f'Kiwify KW-{ORDER_ID[-4:]}')
        fee = Transaction.objects.get(type=TransactionType.OUTFLOW)
        self.assertEqual((fee.amount, fee.status, fee.subgroup, fee.contact), (Decimal('97.00'), TransactionStatus.REALIZED, self.fee_group, self.fee_contact))
        self.assertEqual(fee.reference, f'Taxa Kiwify KW-{ORDER_ID[-4:]}')
        self.assertFalse(Invoice.objects.exists())
        self.assertFalse(Transaction.objects.exclude(asaas_id='').exists())
        event = WebhookEvent.objects.get()
        self.assertEqual((event.source, event.key, event.sale), ('kiwify', ORDER_ID, sale))
        self.assertEqual(event.message, 'Plano sem itens de NF-e: nota de produto não emitida')

        listed = self.api('get', f'/sale/{sale.pk}').json()
        self.assertEqual((listed['kiwify_order_id'], listed['plan_requires_contract']), (ORDER_ID, False))

    def test_approved_order_issues_product_nfe_after_commit(self):
        self.plan.nfe_skus = ['TREINAMENTO']
        self.plan.save(update_fields=['nfe_skus'])

        with patch('apps.integrations.bling.issue_on_payment') as issue:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.post(legacy_order())

        self.assertEqual(response.json()['status'], 'processed', response.json())
        sale = Sale.objects.get()
        self.assertEqual(sale.invoice_mode, 'product')
        inflow = Transaction.objects.get(type=TransactionType.INFLOW)
        product = Invoice.objects.get(transaction=inflow, kind='product')
        issue.assert_called_once_with(product)
        self.assertNotIn('Plano sem itens de NF-e', response.json()['message'])

    def test_duplicate_approved_order_is_ignored(self):
        self.post(legacy_order())

        response = self.post(legacy_order())

        self.assertEqual((response.status_code, response.json()['status'], response.json()['message']),
                         (200, 'ignored', 'Pedido já importado'))
        self.assertEqual(Sale.objects.count(), 1)
        self.assertEqual(Transaction.objects.count(), 2)
        self.assertEqual(WebhookEvent.objects.count(), 2)

    def test_api_shape_and_numeric_strings_use_cents(self):
        response = self.post(api_order())

        self.assertEqual(response.json()['status'], 'processed', response.json())
        sale = Sale.objects.get()
        self.assertEqual((sale.amount, sale.payment_method, sale.date), (Decimal('1250.50'), 'Pix', date(2026, 12, 10)))
        self.assertEqual(Transaction.objects.get(type=TransactionType.INFLOW).amount, Decimal('1250.50'))
        self.assertEqual(Transaction.objects.get(type=TransactionType.OUTFLOW).amount, Decimal('125.50'))
        self.assertEqual(sale.contact.document, '98765432100')
        self.assertEqual(cents_to_money('99700'), Decimal('997.00'))
        self.assertIsNone(cents_to_money('99,700'))

    def test_missing_configuration_is_an_event_error_and_still_200(self):
        KiwifyConfig.objects.filter(pk=1).update(plan=None, revenue_subgroup=None)

        response = self.post(legacy_order())

        self.assertEqual((response.status_code, response.json()['status']), (200, 'error'))
        self.assertIn('subgrupo de receita', response.json()['message'])
        self.assertIn('plano', response.json()['message'])
        self.assertFalse(Sale.objects.exists())
        self.assertEqual(WebhookEvent.objects.get().status, 'error')

    def test_inactive_integration_user_is_an_event_error(self):
        self.admin.is_active = False
        self.admin.save(update_fields=['is_active'])

        response = self.post(legacy_order())

        self.assertEqual(response.json()['status'], 'error')
        self.assertIn('usuário ativo', response.json()['message'])
        self.assertFalse(Sale.objects.exists())

    def test_refund_cancels_and_reverses_once(self):
        self.post(legacy_order())
        sale = Sale.objects.get()
        fee = Transaction.objects.get(type=TransactionType.OUTFLOW)
        refunded = {**legacy_order(), 'webhook_event_type': 'order_refunded', 'order_status': 'refunded'}

        response = self.post(refunded)

        self.assertEqual(response.json()['status'], 'processed', response.json())
        sale.refresh_from_db()
        self.assertEqual(sale.status, SaleStatus.CANCELED)
        reversal = Transaction.objects.get(reference=f'Estorno Kiwify KW-{ORDER_ID[-4:]}')
        self.assertEqual((reversal.type, reversal.amount, reversal.subgroup, reversal.sale),
                         (TransactionType.OUTFLOW, Decimal('997.00'), self.revenue, sale))
        self.assertEqual(reversal.date, timezone.localdate())
        fee.refresh_from_db()
        self.assertEqual(fee.amount, Decimal('97.00'))
        self.assertIn('Confira se a Kiwify devolveu a taxa', response.json()['message'])

        second = self.post(refunded)
        self.assertEqual(second.json()['status'], 'ignored')
        self.assertEqual(Transaction.objects.count(), 3)

    def test_refund_warns_when_product_nfe_was_issued(self):
        self.post(legacy_order())
        inflow = Transaction.objects.get(type=TransactionType.INFLOW)
        invoice = Invoice.objects.create(transaction=inflow, kind='product', done=True,
                                         number='123', issue_date=date(2026, 12, 9))
        refunded = {**legacy_order(), 'webhook_event_type': 'order_refunded', 'order_status': 'refunded'}

        response = self.post(refunded)

        self.assertEqual(response.json()['status'], 'processed', response.json())
        self.assertIn('NF-e de produto emitida: cancele ou faça a devolução no Bling', response.json()['message'])
        invoice.refresh_from_db()
        self.assertTrue(invoice.done)

    def test_refund_without_an_imported_sale_is_ignored(self):
        response = self.post({**legacy_order(), 'webhook_event_type': 'order_refunded', 'order_status': 'refunded'})

        self.assertEqual(response.json()['status'], 'ignored')
        self.assertIn('Venda não encontrada', response.json()['message'])
        self.assertFalse(Transaction.objects.exists())

    def test_chargeback_cancels_and_creates_chargeback_reversal(self):
        self.post(legacy_order())
        charged_back = {**legacy_order(), 'webhook_event_type': 'chargeback', 'order_status': 'chargedback'}

        response = self.post(charged_back)

        self.assertEqual(response.json()['status'], 'processed', response.json())
        self.assertEqual(Sale.objects.get().status, SaleStatus.CANCELED)
        reversal = Transaction.objects.get(reference=f'Chargeback Kiwify KW-{ORDER_ID[-4:]}')
        self.assertEqual((reversal.type, reversal.amount, reversal.sale_id),
                         (TransactionType.OUTFLOW, Decimal('997.00'), Sale.objects.get().pk))

    def test_other_event_types_are_ignored_without_configuration_or_amounts(self):
        KiwifyConfig.objects.filter(pk=1).update(user=None, company=None, plan=None)
        for index, event_type in enumerate(('billet_created', 'pix_created', 'order_rejected', 'subscription_started', 'abandoned_cart')):
            with self.subTest(event_type=event_type):
                response = self.post({'order_id': f'ignored-{index}', 'webhook_event_type': event_type})
                self.assertEqual((response.status_code, response.json()['status']), (200, 'ignored'))
        self.assertFalse(Sale.objects.exists())
        self.assertEqual(WebhookEvent.objects.count(), 5)

    def test_kiwify_event_can_be_reprocessed(self):
        KiwifyConfig.objects.filter(pk=1).update(plan=None)
        self.post(legacy_order())
        event = WebhookEvent.objects.get()
        self.assertEqual(event.status, 'error')
        KiwifyConfig.objects.filter(pk=1).update(plan=self.plan)

        response = self.api('post', f'/integrations/events/{event.pk}/reprocess')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['status'], 'processed', response.json())
        self.assertEqual(Sale.objects.get().kiwify_order_id, ORDER_ID)

    def test_malformed_json_is_logged_and_returns_200(self):
        response = self.post(b'{not-json')

        self.assertEqual((response.status_code, response.json()['status']), (200, 'error'))
        self.assertIn('JSON', response.json()['message'])
        self.assertEqual(WebhookEvent.objects.get().source, 'kiwify')

    def test_plan_without_contract_skips_form_and_releases_commission_on_payment(self):
        WhatsAppConfig.objects.create(pk=1, base_url='http://openwa:2785', api_key='key', form_session='form', auto_form=True)
        contact = Contact.objects.create(name='Cliente', kind=ContactKind.CUSTOMER, phone='11999990000')
        with patch('apps.integrations.openwa.send_text') as whatsapp:
            sale = create_sale_service(
                user=self.admin, company_id=self.company.pk, date=date(2026, 12, 9), amount=Decimal('1000'),
                contact_id=contact.pk, plan_id=self.plan.pk, salesperson_id=self.seller.pk,
            )
            self.assertIsNone(send_form_automatically(self.admin, sale))
        whatsapp.assert_not_called()
        self.assertFalse(ContractForm.objects.exists())
        self.assertIsNone(sale.contract_signed_at)

        tx = finance.create_transaction_service(
            user=self.admin, company_id=self.company.pk, subgroup_id=self.revenue.pk, account_id=self.account.pk,
            contact_id=contact.pk, date=date(2026, 12, 9), amount=Decimal('1000'), type=TransactionType.INFLOW,
            status=TransactionStatus.REALIZED,
        )
        Transaction.objects.filter(pk=tx.pk).update(sale=sale, sale_part=SalePart.INSTALLMENT)
        commission = list_sale_commissions_service(user=self.admin, sale_id=sale.pk).get()
        self.assertEqual(commission.first_payment, date(2026, 12, 9))

    def test_plan_requires_contract_dto_and_default(self):
        response = self.api('post', '/plan', {'name': 'Sem contrato', 'requires_contract': False})
        self.assertEqual(response.status_code, 201, response.content)
        self.assertFalse(response.json()['requires_contract'])
        plan_id = response.json()['id']
        response = self.api('patch', f'/plan/{plan_id}', {'requires_contract': True})
        self.assertTrue(response.json()['requires_contract'])
        default = self.api('post', '/plan', {'name': 'Com contrato'})
        self.assertTrue(default.json()['requires_contract'])

    def test_config_permissions_validation_and_secret_never_returned(self):
        response = self.api('get', '/integrations/kiwify')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['has_token'])
        self.assertEqual(response.json()['webhook_url'], 'http://testserver/api/webhooks/kiwify')
        self.assertNotIn(TOKEN, response.content.decode())

        response = self.api('put', '/integrations/kiwify', self.config_body(token='  new-secret  '))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn('new-secret', response.content.decode())
        self.assertEqual(KiwifyConfig.get().token, 'new-secret')
        self.assertNotIn('new-secret', self.api('get', '/integrations/kiwify').content.decode())

        other_account = Account.objects.create(company=self.other_company, name='Outra')
        invalid = self.api('put', '/integrations/kiwify', self.config_body(account_id=other_account.pk))
        self.assertEqual(invalid.status_code, 400)
        for method in ('get', 'put'):
            with self.subTest(method=method):
                response = self.api(method, '/integrations/kiwify', self.config_body() if method == 'put' else None,
                                    user=self.finance_user)
                self.assertEqual(response.status_code, 403)
