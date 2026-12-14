from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from ninja_jwt.tokens import AccessToken

from api.tests.tests_sales import MEMORY_STORAGES
from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Contact, Group, Invoice, Transaction, TransactionStatus
from apps.finance.services import INVOICE_ISSUE_REQUIRES_REALIZED
from apps.integrations import asaas
from apps.integrations.models import AsaasConfig, WebhookEvent
from apps.sales import services as sales
from apps.sales.models import Product, Sale
from apps.users.models import User


class FakeAsaas:
    """Stands in for asaas.request: records calls, answers like the API."""

    def __init__(self, cnpj):
        self.cnpj, self.calls, self.n, self.invoices = cnpj, [], 0, []  # invoices: already on Asaas

    def __call__(self, config, method, path, body=None, **query):
        self.calls.append((method, path, body, query))
        if path == '/myAccount/commercialInfo':
            return {'cpfCnpj': self.cnpj}
        if method == 'GET':
            if path.startswith('/payments/'):
                return {'id': path.rsplit('/', 1)[-1], 'billingType': 'BOLETO', 'value': 1000, 'dueDate': '2026-12-10'}
            return {'data': list(self.invoices) if path == '/invoices' else []}
        if method == 'PUT' and path.startswith('/payments/'):
            return {'id': path.rsplit('/', 1)[-1], **(body or {})}
        self.n += 1
        prefix = {'/customers': 'cus', '/payments': 'pay', '/invoices': 'inv'}.get(path, 'x')
        return {'id': f'{prefix}_{self.n}', **({'invoiceUrl': f'https://www.asaas.com/i/{self.n}'} if prefix == 'pay' else {})}

    def made(self, method, path):
        return [c for c in self.calls if c[0] == method and c[1] == path]


@override_settings(STORAGES=MEMORY_STORAGES)
class AsaasTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.account = finance.create_account_service(user=self.admin, company_id=self.company.pk, name='Banco')
        self.subgroup = finance.create_subgroup_service(name='Assessorias', group=Group.OPERATING_REVENUE)
        self.contact = Contact.objects.create(name='Fulano', kind='customer', document='12345678000190', email='f@x.com',
                                              postal_code='90000000', address_number='10', address_district='Centro')
        self.sale = sales.create_sale_service(user=self.admin, company_id=self.company.pk, date=date(2026, 11, 1),
                                              amount=Decimal('3000'), contact_id=self.contact.pk,
                                              product_id=Product.objects.create(name='ASSESSORIAS').pk)
        sales.generate_receivables_service(user=self.admin, sale_id=self.sale.pk, subgroup_id=self.subgroup.pk,
                                           first_date=date(2026, 12, 10), installments=2, down_payment=Decimal('1000'),
                                           down_payment_date=date(2026, 11, 25))
        self.fake = FakeAsaas(self.company.cnpj)
        patcher = patch('apps.integrations.asaas.request', self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        today = patch('django.utils.timezone.localdate', lambda *a: date(2026, 11, 1))  # tests set their own when it matters
        today.start()
        self.addCleanup(today.stop)

    def auth(self):
        return {'Authorization': f'Bearer {AccessToken.for_user(self.admin)}'}  # type:ignore

    def configure(self, **extra):
        body = {'api_key': 'k', 'sandbox': True, 'account_id': self.account.pk, 'fine_percent': '10',
                'interest_percent': '0', 'invoice_percent': '50', 'service_id': '490881', 'service_name': 'Mentoria',
                'iss_rate': '3', 'description_template': AsaasConfig._meta.get_field('description_template').default, **extra}
        return self.client.put(f'/api/integrations/asaas/{self.company.pk}', data=body, content_type='application/json',
                               headers=self.auth())

    def hook(self, payload, token=None):
        return self.client.post('/api/webhooks/asaas', data=payload, content_type='application/json',
                                headers={'asaas-access-token': token or AsaasConfig.objects.get().webhook_token})

    def test_product_only_payment_skips_nfse_and_issues_product_nfe(self):
        self.configure()
        Sale.objects.filter(pk=self.sale.pk).update(invoice_mode='product')
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        down = Transaction.objects.get(reference='Entrada')
        paid = {'event': 'PAYMENT_RECEIVED', 'payment': {'id': down.asaas_id, 'value': 1000, 'paymentDate': '2026-11-24'}}

        with patch('apps.integrations.bling.issue_on_payment') as issue:
            response = self.hook(paid)

        self.assertEqual(response.json()['status'], 'processed', response.json())
        self.assertIn('NF-e de produto', response.json()['message'])
        self.assertFalse(self.fake.made('POST', '/invoices'))
        self.assertFalse(Invoice.objects.filter(transaction=down, kind='service').exists())
        product = Invoice.objects.get(transaction=down, kind='product')
        issue.assert_called_once_with(product)
        with self.assertRaisesMessage(ValidationError, 'Venda com nota só de produto não emite NFS-e'):
            finance.create_invoice_service(user=self.admin, transaction_id=down.pk, kind='service')
        with self.assertRaisesMessage(ValidationError, 'Venda com nota só de produto não emite NFS-e'):
            asaas.request_nfse(AsaasConfig.objects.get(), down, None)

    def test_planned_nfse_is_blocked_for_direct_and_automatic_paths(self):
        self.configure()
        down = Transaction.objects.get(reference='Entrada')
        config = AsaasConfig.objects.get()
        self.fake.calls.clear()

        with self.assertRaisesMessage(ValidationError, INVOICE_ISSUE_REQUIRES_REALIZED):
            asaas.request_nfse(config, down, None)
        self.assertEqual(self.fake.calls, [])

        reason = asaas.issue_after_settle(down, None)
        self.assertEqual(reason, INVOICE_ISSUE_REQUIRES_REALIZED)
        self.assertEqual(self.fake.calls, [])
        invoice = Invoice.objects.get(transaction=down, kind='service')
        self.assertEqual(invoice.error, INVOICE_ISSUE_REQUIRES_REALIZED)

    def test_failed_settle_keeps_both_nfs_of_a_service_and_product_sale(self):
        self.configure()
        down = Transaction.objects.get(reference='Entrada')
        Transaction.objects.filter(pk=down.pk).update(status=TransactionStatus.REALIZED)
        down.refresh_from_db()
        Contact.objects.filter(pk=self.contact.pk).update(document='')  # Pipedrive customer before the form

        reason = asaas.issue_after_settle(down, None)

        self.assertIn('Cliente sem CPF/CNPJ', reason)
        errors = dict(Invoice.objects.filter(transaction=down).values_list('kind', 'error'))
        self.assertEqual(set(errors), {'service', 'product'})  # the product NF-e is not lost before its turn
        self.assertTrue(all('Cliente sem CPF/CNPJ' in e for e in errors.values()), errors)

        Sale.objects.filter(pk=self.sale.pk).update(invoice_mode='service')
        other = Transaction.objects.filter(sale=self.sale).exclude(pk=down.pk).first()
        Transaction.objects.filter(pk=other.pk).update(status=TransactionStatus.REALIZED)
        other.refresh_from_db()
        asaas.issue_after_settle(other, None)
        self.assertEqual(list(Invoice.objects.filter(transaction=other).values_list('kind', flat=True)), ['service'])

    def test_service_only_contract_invoices_the_whole_installment(self):
        self.configure()
        Sale.objects.filter(pk=self.sale.pk).update(invoice_mode='service')
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        down = Transaction.objects.get(reference='Entrada')
        self.hook({'event': 'PAYMENT_RECEIVED', 'payment': {'id': down.asaas_id, 'value': 1000, 'paymentDate': '2026-11-24'}})
        body = self.fake.made('POST', '/invoices')[0][2]
        self.assertEqual(body['value'], 1000.0)
        self.assertTrue(body['serviceDescription'].startswith('100% referente'), body)
        self.assertEqual(list(Invoice.objects.values_list('kind', flat=True)), ['service'])  # no product NF-e

    @patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 15))
    def test_dunning_creates_missing_charges_due_today(self):
        from apps.dunning.models import Config
        Config.objects.update(start_date=None)
        self.configure()
        card = self.client.get('/api/dunning/card?outcome=open', headers=self.auth()).json()[0]['id']
        installments = lambda: self.client.get(f'/api/dunning/card/{card}/installments', headers=self.auth()).json()  # noqa: E731
        rows = installments()
        self.assertEqual([r['date'] for r in rows], ['2026-11-25', '2026-12-10'])  # dates kept: still overdue
        self.assertTrue(all(r['asaas_url'] and r['asaas_error'] is None for r in rows), rows)
        self.assertEqual([c[2]['dueDate'] for c in self.fake.made('POST', '/payments')], ['2026-12-15'] * 2)
        installments()
        self.assertEqual(len(self.fake.made('POST', '/payments')), 2)  # nothing new

        Transaction.objects.update(asaas_id='', asaas_url='')
        Contact.objects.filter(pk=self.contact.pk).update(email='')
        rows = installments()
        self.assertEqual(rows[0]['asaas_url'], '')
        self.assertIn('Cliente sem', rows[0]['asaas_error'])

    @patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 15))
    def test_dunning_links_charge_made_on_asaas_and_moves_its_due_date(self):
        from apps.dunning.models import Config
        Config.objects.update(start_date=None)
        self.configure()
        outside = [{'id': 'pay_out1', 'status': 'OVERDUE', 'dueDate': '2026-11-25', 'value': 1000.0,
                    'billingType': 'BOLETO', 'externalReference': None,
                    'invoiceUrl': 'https://www.asaas.com/i/out1'},
                   {'id': 'pay_out2', 'status': 'OVERDUE', 'dueDate': '2026-12-10', 'value': 1000.0,
                    'billingType': 'BOLETO', 'externalReference': None,
                    'invoiceUrl': 'https://www.asaas.com/i/out2'}]
        fake = self.fake

        def request(config, method, path, body=None, **query):
            if method == 'GET' and query.get('customer'):
                return {'data': outside}
            if method == 'PUT' and path.startswith('/payments/pay_out'):
                fake.calls.append((method, path, body, query))
                return next(p for p in outside if path.endswith(p['id']))
            return fake(config, method, path, body, **query)
        with patch('apps.integrations.asaas.request', request):
            card = self.client.get('/api/dunning/card?outcome=open', headers=self.auth()).json()[0]['id']
            rows = self.client.get(f'/api/dunning/card/{card}/installments', headers=self.auth()).json()
        self.assertEqual([r['asaas_url'] for r in rows], ['https://www.asaas.com/i/out1', 'https://www.asaas.com/i/out2'])
        self.assertEqual(self.fake.made('POST', '/payments'), [])  # no second charge
        moved = [c for c in self.fake.calls if c[0] == 'PUT' and c[1].startswith('/payments/pay_out')]
        self.assertEqual([c[2]['dueDate'] for c in moved], ['2026-12-15'] * 2)
        self.assertTrue(all(c[2]['billingType'] == 'BOLETO' and c[2]['value'] == 1000.0 for c in moved))
        self.assertTrue(all(c[2]['externalReference'].startswith('tx-') for c in moved))

    @patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 15))
    def test_late_installment_keeps_its_due_date_when_asaas_moves_the_charge(self):
        from apps.dunning.models import Config
        Config.objects.update(start_date=None)
        self.configure()
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        down, late, future = Transaction.objects.filter(sale=self.sale).order_by('date')
        card = self.client.get('/api/dunning/card?outcome=open', headers=self.auth()).json()[0]['id']
        # echo of the link deadline moved to today: the real due date stays, so does the dunning
        r = self.hook({'event': 'PAYMENT_UPDATED', 'payment': {'id': down.asaas_id, 'dueDate': '2026-12-15', 'value': 1000}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(WebhookEvent.objects.latest('id').status, 'ignored')
        self.hook({'event': 'PAYMENT_UPDATED', 'payment': {'id': late.asaas_id, 'dueDate': '2026-12-18', 'value': 1100}})
        down.refresh_from_db(), late.refresh_from_db()
        self.assertEqual((down.date, late.date, late.amount), (date(2026, 11, 25), date(2026, 12, 10), Decimal('1100')))
        rows = self.client.get(f'/api/dunning/card/{card}/installments', headers=self.auth()).json()
        self.assertEqual([r['date'] for r in rows], ['2026-11-25', '2026-12-10'])
        self.assertEqual(self.client.get('/api/dunning/card?outcome=open', headers=self.auth()).json()[0]['id'], card)
        # not late: rescheduled on Asaas, rescheduled here
        self.hook({'event': 'PAYMENT_UPDATED', 'payment': {'id': future.asaas_id, 'dueDate': '2027-01-20', 'value': 1000}})
        future.refresh_from_db()
        self.assertEqual(future.date, date(2027, 1, 20))

    @patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 1))
    def test_past_due_installment_is_skipped_not_blocking_the_others(self):
        self.configure()
        r = self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        self.assertEqual(r.json(), {'created': 2}, r.content)  # the 25/11 down payment stays for the dunning
        self.assertEqual(sorted(p[2]['dueDate'] for p in self.fake.made('POST', '/payments')), ['2026-12-10', '2027-01-10'])

    def test_key_of_another_account_is_rejected(self):
        self.fake.cnpj = '11111111000111'
        self.assertEqual(self.configure().status_code, 400)
        r = self.client.get('/api/integrations/asaas', headers=self.auth()).json()
        self.assertFalse(r[0]['has_key'])
        self.assertNotIn('api_key', r[0])

    def test_charges_then_payment_settles_and_issues_invoice(self):
        self.assertEqual(self.configure().status_code, 200)
        r = self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        self.assertEqual(r.json(), {'created': 3}, r.content)
        self.assertEqual(len(self.fake.made('POST', '/customers')), 1)
        self.assertEqual(len(self.fake.made('POST', '/payments')), 3)
        self.assertEqual(self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth()).status_code, 400)

        down = Transaction.objects.get(reference='Entrada')
        self.assertEqual(self.hook({'event': 'PAYMENT_CREATED'}, token='wrong').status_code, 401)
        paid = {'event': 'PAYMENT_RECEIVED', 'payment': {'id': down.asaas_id, 'value': 1000, 'paymentDate': '2026-11-24'}}
        self.assertEqual(self.hook(paid).json()['status'], 'processed')
        down.refresh_from_db()
        self.assertEqual((down.status, down.date, down.account_id), ('realized', date(2026, 11, 24), self.account.pk))
        body = self.fake.made('POST', '/invoices')[0][2]
        self.assertEqual(body['value'], 500.0)
        self.assertEqual(body['municipalServiceCode'], '49.08.81')  # 6 digits get the national dots
        self.assertNotIn('municipalServiceId', body)
        self.assertTrue(body['serviceDescription'].startswith('50% referente a entrada de ASSESSORIAS'), body)
        self.assertIn('01/11/2026', body['serviceDescription'])

        self.hook(paid)  # Asaas redelivery: no second NFS-e
        self.assertEqual(len(self.fake.made('POST', '/invoices')), 1)
        product = Invoice.objects.get(kind='product')
        self.assertEqual((product.transaction_id, product.done, product.asaas_id), (down.pk, False, ''))
        invoice = Invoice.objects.get(kind='service')
        authorized = {'event': 'INVOICE_AUTHORIZED', 'invoice': {
            'id': invoice.asaas_id, 'status': 'AUTHORIZED', 'number': '123', 'effectiveDate': '2026-11-24',
            'pdfUrl': 'https://sandbox.asaas.com/n/1.pdf', 'xmlUrl': 'https://evil.example/x.xml'}}
        with patch('urllib.request.urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b'%PDF-1'
            self.assertEqual(self.hook(authorized).json()['status'], 'processed')
            self.hook(authorized)  # redelivery: no second file
        invoice.refresh_from_db()
        self.assertEqual((invoice.done, invoice.number), (True, '123'))
        self.assertEqual(urlopen.call_count, 1)  # only the asaas.com link
        self.assertEqual([a.name for a in invoice.attachments.all()], ['NFS-e 123.pdf'])
        self.assertEqual(WebhookEvent.objects.filter(source='asaas').count(), 4)

    def test_nfse_scheduled_on_asaas_for_the_whole_value_is_replaced_by_the_share(self):
        self.configure()
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        down = Transaction.objects.get(reference='Entrada')
        self.fake.invoices = [{'id': 'inv_auto', 'status': 'SCHEDULED', 'value': 1000}]  # automatic NF of a plan made on Asaas
        paid = {'event': 'PAYMENT_RECEIVED', 'payment': {'id': down.asaas_id, 'value': 1000, 'paymentDate': '2026-11-24'}}
        self.assertEqual(self.hook(paid).json()['status'], 'processed')
        self.assertEqual(len(self.fake.made('POST', '/invoices/inv_auto/cancel')), 1)
        self.assertEqual(self.fake.made('POST', '/invoices')[0][2]['value'], 500.0)
        self.assertTrue(Invoice.objects.filter(transaction=down, kind='product').exists())

    def test_nfse_already_issued_by_asaas_for_the_whole_value_means_no_product_nf(self):
        self.configure()
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        down = Transaction.objects.get(reference='Entrada')
        self.fake.invoices = [{'id': 'inv_auto', 'status': 'AUTHORIZED', 'value': 1000}]
        paid = {'event': 'PAYMENT_RECEIVED', 'payment': {'id': down.asaas_id, 'value': 1000, 'paymentDate': '2026-11-24'}}
        r = self.hook(paid).json()
        self.assertIn('sem NF de produto', r['message'])
        self.assertFalse(self.fake.made('POST', '/invoices') or self.fake.made('POST', '/invoices/inv_auto/cancel'))
        self.assertFalse(Invoice.objects.filter(transaction=down, kind='product').exists())
        self.assertEqual(Invoice.objects.get(transaction=down, kind='service').asaas_id, 'inv_auto')
        self.hook(paid)  # redelivery: still no product NF
        self.assertFalse(Invoice.objects.filter(transaction=down, kind='product').exists())

    def test_settled_in_the_system_is_received_on_asaas(self):
        self.configure()
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        first, second = Transaction.objects.filter(sale=self.sale).exclude(asaas_id='').order_by('date')[:2]
        self.assertTrue(first.asaas_url.startswith('https://www.asaas.com/i/'))  # {link} of the dunning messages
        finance.update_transaction_service(user=self.admin, transaction_id=first.pk, status=TransactionStatus.REALIZED,
                                           date=date(2026, 11, 27))  # Pix straight to the account
        self.assertEqual(self.fake.made('POST', f'/payments/{first.asaas_id}/receiveInCash')[0][2],
                         {'paymentDate': '2026-11-27', 'value': float(first.amount), 'notifyCustomer': False})
        finance.bulk_update_transactions_service(user=self.admin, ids=[second.pk], status=TransactionStatus.REALIZED)
        self.assertEqual(len(self.fake.made('POST', f'/payments/{second.asaas_id}/receiveInCash')), 1)

    def test_settled_by_hand_issues_the_same_invoices_as_a_paid_charge(self):
        self.configure()
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        first = Transaction.objects.filter(sale=self.sale).exclude(asaas_id='').order_by('date').first()
        finance.update_transaction_service(user=self.admin, transaction_id=first.pk, status=TransactionStatus.REALIZED,
                                           date=date(2026, 11, 27))
        nfse = self.fake.made('POST', '/invoices')
        self.assertEqual(len(nfse), 1)
        self.assertEqual((nfse[0][2]['payment'], nfse[0][2]['value']), (first.asaas_id, 500.0))  # linked to its charge
        self.assertEqual(sorted(Invoice.objects.filter(transaction=first).values_list('kind', flat=True)), ['product', 'service'])

        other = finance.create_transaction_service(  # not a sale receivable: no NF asked by itself
            user=self.admin, company_id=self.company.pk, subgroup_id=self.subgroup.pk, date=date(2026, 11, 20),
            amount=Decimal('80'), type='inflow', status='planned', contact_id=self.contact.pk)
        finance.bulk_update_transactions_service(user=self.admin, ids=[other.pk], status=TransactionStatus.REALIZED)
        self.assertEqual(len(self.fake.made('POST', '/invoices')), 1)
        self.assertFalse(Invoice.objects.filter(transaction=other).exists())

    def test_settled_by_hand_without_charge_gets_a_standalone_nfse_and_failures_stay_on_the_nf(self):
        self.configure()
        down = Transaction.objects.get(reference='Entrada')
        finance.update_transaction_service(user=self.admin, transaction_id=down.pk, status=TransactionStatus.REALIZED,
                                           date=date(2026, 11, 26))  # Pix straight to the account
        body = self.fake.made('POST', '/invoices')[0][2]
        self.assertEqual((body['externalReference'], body['value']), (f'nfse-tx-{down.pk}', 500.0))

        second = Transaction.objects.filter(sale=self.sale).exclude(reference='Entrada').order_by('date').first()

        def failing(config, method, path, body=None, **query):
            if method == 'POST' and path == '/invoices':
                raise ValidationError('Asaas: serviço municipal inválido')
            return self.fake(config, method, path, body, **query)
        with patch('apps.integrations.asaas.request', failing):
            finance.update_transaction_service(user=self.admin, transaction_id=second.pk, status=TransactionStatus.REALIZED,
                                               date=date(2026, 12, 10))
        second.refresh_from_db()
        self.assertEqual(second.status, 'realized')  # settled anyway
        self.assertEqual(Invoice.objects.get(transaction=second, kind='service').error, 'Asaas: serviço municipal inválido')

    def test_reconciled_charges_issue_their_invoices(self):
        from apps.integrations import asaas_reconcile
        self.configure()
        down = Transaction.objects.get(reference='Entrada')
        charge = {'id': 'pay_out', 'customer': 'cus_1', 'status': 'RECEIVED', 'value': 1000, 'dueDate': '2026-11-25',
                  'paymentDate': '2026-11-25', 'clientPaymentDate': '2026-11-25'}
        with patch('apps.integrations.asaas_reconcile.request', lambda *a, **k: charge), \
                self.captureOnCommitCallbacks(execute=True):
            asaas_reconcile.reconcile_apply_service(user=self.admin, company_id=self.company.pk,
                                                    items=[{'payment_id': 'pay_out', 'transaction_id': down.pk}])
        nfse = self.fake.made('POST', '/invoices')
        self.assertEqual(len(nfse), 1)
        self.assertEqual(nfse[0][2]['payment'], 'pay_out')
        self.assertTrue(Invoice.objects.filter(transaction=down, kind='product').exists())

        first = Transaction.objects.filter(sale=self.sale).exclude(reference='Entrada').order_by('date').first()
        customer = {'name': 'Fulano', 'cpfCnpj': self.contact.document}
        with patch('apps.integrations.asaas_reconcile.request', lambda *a, **k: customer), \
                self.captureOnCommitCallbacks(execute=True):
            response = self.hook({'event': 'PAYMENT_RECEIVED', 'payment': {
                'id': 'pay_auto', 'customer': 'cus_1', 'value': float(first.amount), 'dueDate': first.date.isoformat(),
                'paymentDate': first.date.isoformat()}})
        self.assertIn('conciliação automática', response.json()['message'])
        self.assertEqual(self.fake.made('POST', '/invoices')[-1][2]['payment'], 'pay_auto')

    def test_payment_in_a_later_month_keeps_the_competence(self):
        self.configure()
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        tx = Transaction.objects.get(sale=self.sale, series_index=1)  # due 2026-12-10
        self.hook({'event': 'PAYMENT_RECEIVED', 'payment': {'id': tx.asaas_id, 'value': 1500, 'paymentDate': '2027-01-05'}})
        tx.refresh_from_db()
        self.assertEqual((tx.status, tx.date, tx.competence), ('realized', date(2027, 1, 5), date(2026, 12, 1)))

    def test_partial_payment_splits_installment_and_rest_keeps_charge(self):
        self.configure()
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        tx = Transaction.objects.get(sale=self.sale, series_index=1)
        tx.reference = '1/2'
        tx.save()
        r = self.client.post(f'/api/transaction/{tx.pk}/split', data={'amount': '400', 'date': '2026-12-10', 'paid': True,
                             'rest_date': '2026-12-14'}, content_type='application/json', headers=self.auth())
        self.assertEqual(r.status_code, 200, r.content)
        part, rest = r.json()
        self.assertEqual((part['reference'], part['amount'], part['status']), ('1/2a', '400.00', 'realized'))
        self.assertEqual(Transaction.objects.get(pk=part['id']).sale_id, self.sale.pk)
        self.assertEqual((rest['id'], rest['reference'], rest['date'], rest['status']), (tx.pk, '1/2b', '2026-12-14', 'planned'))
        self.assertEqual([c[:3] for c in self.fake.calls if c[0] == 'PUT'][-1], ('PUT', f'/payments/{tx.asaas_id}', {
            'billingType': 'BOLETO', 'dueDate': '2026-12-14', 'value': float(Decimal(rest['amount']))}))
        self.assertFalse([c for c in self.fake.calls if c[1].endswith('/receiveInCash')])  # the paid part had no charge
        nfse = self.fake.made('POST', '/invoices')  # the paid part, settled outside Asaas: standalone NFS-e
        self.assertEqual(len(nfse), 1)
        self.assertEqual(nfse[0][2]['externalReference'], f'nfse-tx-{part["id"]}')

    def test_edits_and_deletes_follow_to_asaas(self):
        self.configure()
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        tx = Transaction.objects.filter(series__isnull=False).first()
        finance.update_transaction_service(user=self.admin, transaction_id=tx.pk, date=date(2026, 12, 15))
        self.assertEqual(self.fake.calls[-1][:3], ('PUT', f'/payments/{tx.asaas_id}', {
            'billingType': 'BOLETO', 'dueDate': '2026-12-15', 'value': float(tx.amount)}))
        self.hook({'event': 'PAYMENT_UPDATED', 'payment': {'id': tx.asaas_id, 'dueDate': '2026-12-20', 'value': 1500}})
        tx.refresh_from_db()
        self.assertEqual((tx.date, tx.amount), (date(2026, 12, 20), Decimal('1500')))
        sales.delete_sale_service(user=self.admin, sale_id=self.sale.pk)
        self.assertEqual(len(self.fake.made('DELETE', f'/payments/{tx.asaas_id}')), 1)
        self.assertEqual(len([c for c in self.fake.calls if c[0] == 'DELETE']), 3)

    def _card(self):
        from apps.dunning.models import Config
        Config.objects.update(start_date=None)
        return self.client.get('/api/dunning/card?outcome=open', headers=self.auth()).json()[0]['id']

    @patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 15))
    def test_flex_moves_only_the_charges_and_the_card_stays(self):
        from apps.dunning.models import Activity, Card, CardNote
        self.configure()
        with patch('django.utils.timezone.localdate', lambda *a: date(2026, 11, 1)):  # charged before they got late
            self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        down, late, future = Transaction.objects.filter(sale=self.sale).order_by('date')
        card = self._card()
        flex = lambda body: self.client.post(f'/api/dunning/card/{card}/flex', data=body, content_type='application/json',  # noqa: E731
                                             headers=self.auth())
        self.assertEqual(flex({'due': '2026-12-14'}).status_code, 400)  # past
        self.assertEqual(flex({'due': '2026-12-18', 'transaction_ids': [future.pk]}).status_code, 400)  # not late
        r = flex({'due': '2026-12-18'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['overdue_count'], 2)
        moved = {c[1]: c[2] for c in self.fake.calls if c[0] == 'PUT' and c[2] and c[2]['dueDate'] == '2026-12-18'}
        self.assertEqual(set(moved), {f'/payments/{down.asaas_id}', f'/payments/{late.asaas_id}'})
        down.refresh_from_db(), late.refresh_from_db()
        self.assertEqual((down.date, late.date), (date(2026, 11, 25), date(2026, 12, 10)))  # still late
        self.assertEqual((down.flex_due, late.flex_due), (date(2026, 12, 18), date(2026, 12, 18)))
        self.assertEqual(self.client.get(f'/api/dunning/card/{card}/installments', headers=self.auth()).json()[0]['flex_due'],
                         '2026-12-18')
        self.assertTrue(Activity.objects.filter(card_id=card, title='Verificar pagamento', due_date=date(2026, 12, 18)).exists())
        self.assertTrue(CardNote.objects.get(card_id=card, text__startswith='Vencimento flexibilizado para 18/12/2026'))
        # Asaas echoes the moved deadline: the installment keeps its date, the card stays open
        self.hook({'event': 'PAYMENT_UPDATED', 'payment': {'id': down.asaas_id, 'dueDate': '2026-12-18', 'value': 1000}})
        down.refresh_from_db()
        self.assertEqual((down.date, down.flex_due), (date(2026, 11, 25), date(2026, 12, 18)))
        self.assertEqual([c['id'] for c in self.client.get('/api/dunning/card?outcome=open', headers=self.auth()).json()], [card])
        # paid: resolved as usual
        for tx in (down, late):
            self.hook({'event': 'PAYMENT_RECEIVED', 'payment': {'id': tx.asaas_id, 'value': 1000, 'paymentDate': '2026-12-17'}})
            tx.refresh_from_db()
            self.assertIsNone(tx.flex_due)
        self.assertEqual(self.client.get('/api/dunning/card?outcome=open', headers=self.auth()).json(), [])
        self.assertEqual(Card.objects.get(pk=card).outcome, 'resolved')

    @patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 15))
    def test_flex_sets_a_different_deadline_per_installment(self):
        from apps.dunning.models import CardNote
        self.configure()
        self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        down, late, _future = Transaction.objects.filter(sale=self.sale).order_by('date')
        card = self._card()
        r = self.client.post(f'/api/dunning/card/{card}/flex', data={'installments': [
            {'transaction_id': down.pk, 'due': '2026-12-18'},
            {'transaction_id': late.pk, 'due': '2026-12-20'},
        ]}, content_type='application/json', headers=self.auth())
        self.assertEqual(r.status_code, 200, r.content)
        down.refresh_from_db(), late.refresh_from_db()
        self.assertEqual((down.flex_due, late.flex_due), (date(2026, 12, 18), date(2026, 12, 20)))
        rows = self.client.get(f'/api/dunning/card/{card}/installments', headers=self.auth()).json()
        self.assertEqual({row['id']: row['flex_due'] for row in rows},
                         {down.pk: '2026-12-18', late.pk: '2026-12-20'})
        self.assertEqual(self.client.get(f'/api/transaction/{down.pk}', headers=self.auth()).json()['flex_due'],
                         '2026-12-18')
        moved = {c[1]: c[2]['dueDate'] for c in self.fake.calls if c[0] == 'PUT' and c[2] and 'dueDate' in c[2]}
        self.assertEqual(moved[f'/payments/{down.asaas_id}'], '2026-12-18')
        self.assertEqual(moved[f'/payments/{late.asaas_id}'], '2026-12-20')
        self.assertEqual(CardNote.objects.filter(card_id=card, text__startswith='Vencimento flexibilizado').count(), 2)
        before = len(self.fake.made('POST', '/payments'))
        r = self.client.post(f'/api/dunning/card/{card}/flex', data={'installments': [
            {'transaction_id': down.pk, 'due': '2026-12-14'},
        ]}, content_type='application/json', headers=self.auth())
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(self.fake.made('POST', '/payments')), before)
        r = self.client.post(f'/api/dunning/card/{card}/flex', data={'installments': [
            {'transaction_id': down.pk, 'due': '2026-12-18'},
            {'transaction_id': down.pk, 'due': '2026-12-20'},
        ]}, content_type='application/json', headers=self.auth())
        self.assertEqual(r.status_code, 422)
        self.assertEqual(len(self.fake.made('POST', '/payments')), before)

    @patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 15))
    def test_transactions_date_change_of_a_late_installment_in_the_dunning_is_a_flex(self):
        from apps.dunning.models import Card, CardNote
        self.configure()
        with patch('django.utils.timezone.localdate', lambda *a: date(2026, 11, 1)):  # charged before they got late
            self.client.post(f'/api/sale/{self.sale.pk}/asaas-charges', headers=self.auth())
        down, late, future = Transaction.objects.filter(sale=self.sale).order_by('date')
        card = self._card()
        patch_tx = lambda tx, body: self.client.patch(f'/api/transaction/{tx.pk}', data=body,  # noqa: E731
                                                      content_type='application/json', headers=self.auth())
        r = patch_tx(down, {'date': '2026-12-17', 'notes': 'combinado', 'amount': '1050'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['date'], r.json()['notes']), ('2026-11-25', 'combinado'))
        self.assertEqual(self.fake.calls[-1][1:3], (f'/payments/{down.asaas_id}', {
            'billingType': 'BOLETO', 'dueDate': '2026-12-17', 'value': 1050.0}))  # after the value sync
        self.assertTrue(CardNote.objects.filter(card_id=card, text__startswith='Vencimento flexibilizado para 17/12/2026').exists())
        down.refresh_from_db()
        self.assertEqual(down.flex_due, date(2026, 12, 17))
        # bulk date change too
        r = self.client.post('/api/transaction/bulk-update', data={'ids': [late.pk], 'date': '2026-12-20'},
                             content_type='application/json', headers=self.auth())
        self.assertEqual(r.status_code, 200, r.content)
        late.refresh_from_db()
        self.assertEqual(late.date, date(2026, 12, 10))
        self.assertEqual(late.flex_due, date(2026, 12, 20))
        self.assertEqual(self.fake.calls[-1][1:3], (f'/payments/{late.asaas_id}', {
            'billingType': 'BOLETO', 'dueDate': '2026-12-20', 'value': 1000.0}))
        self.assertEqual([c['id'] for c in self.client.get('/api/dunning/card?outcome=open', headers=self.auth()).json()], [card])
        # not late: a plain date change
        self.assertEqual(patch_tx(future, {'date': '2027-01-20'}).json()['date'], '2027-01-20')
        # late without an open card: a plain date change
        Card.objects.filter(pk=card).update(outcome='dismissed', closed_at=date(2026, 12, 15))
        self.assertEqual(patch_tx(late, {'date': '2026-12-20'}).json()['date'], '2026-12-20')
        late.refresh_from_db()
        self.assertIsNone(late.flex_due)

    @patch('django.utils.timezone.localdate', lambda *a: date(2026, 12, 15))
    def test_flex_without_asaas_still_logs(self):
        from apps.dunning.models import CardNote
        card = self._card()
        r = self.client.post(f'/api/dunning/card/{card}/flex', data={'due': '2026-12-15'}, content_type='application/json',
                             headers=self.auth())
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.fake.calls, [])
        self.assertTrue(CardNote.objects.filter(card_id=card, text__startswith='Vencimento flexibilizado para 15/12/2026').exists())


class AsaasReconcileTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='tok', sandbox=False)
        self.subgroup = finance.create_subgroup_service(name='Assessorias', group=Group.OPERATING_REVENUE)
        self.contact = Contact.objects.create(name='New Marketing', kind='customer', document='12345678000190')

    def tx(self, day, amount, **extra):
        return Transaction.objects.create(company=self.company, subgroup=self.subgroup, contact=self.contact, date=day,
                                          amount=Decimal(amount), type='inflow', **extra)

    def test_preview_then_settle_the_confirmed_lines(self):
        entry, first = self.tx(date(2026, 11, 10), '1500'), self.tx(date(2026, 11, 27), '1000')
        by_ref = self.tx(date(2026, 12, 27), '700')
        self.tx(date(2026, 10, 1), '300', status='realized', asaas_id='pay_done')
        pay = lambda pid, value, due, paid, customer='cus_1', ref=None: {  # noqa: E731
            'id': pid, 'customer': customer, 'value': value, 'dueDate': due, 'paymentDate': paid,
            'clientPaymentDate': paid, 'externalReference': ref, 'invoiceUrl': f'https://asaas.com/i/{pid}'}
        charges = {'RECEIVED': [pay('pay_1', 1500, '2026-11-10', '2026-11-12'), pay('pay_2', 1080, '2026-11-27', '2026-11-29'),
                                pay('pay_3', 50, '2026-11-20', '2026-11-20', customer='cus_9'),
                                pay('pay_done', 300, '2026-10-01', '2026-11-01')],
                   'CONFIRMED': [pay('pay_4', 700, '2026-12-27', '2026-11-28', ref=f'tx-{by_ref.pk}')]}
        payments = {p['id']: {**p, 'status': 'RECEIVED'} for ps in charges.values() for p in ps}

        def fake(config, method, path, body=None, **query):
            if path == '/payments':
                return {'data': charges.get(query['status'], []), 'hasMore': False}
            if path.startswith('/customers/'):
                return {'cus_1': {'name': 'New Marketing', 'cpfCnpj': '12.345.678/0001-90'},
                        'cus_9': {'name': 'Fulano', 'cpfCnpj': '99999999999'}}[path.split('/')[-1]]
            return payments[path.split('/')[-1]]

        url = f'/api/integrations/asaas/{self.company.pk}/reconcile'
        auth = {'Authorization': f'Bearer {AccessToken.for_user(self.admin)}'}  # type:ignore
        with patch('apps.integrations.asaas_reconcile.request', fake):
            rows = self.client.get(f'{url}?date_from=2026-11-01&date_to=2026-11-30', headers=auth).json()
            got = {r['payment_id']: (r['transaction'] or {}).get('id') for r in rows}
            self.assertEqual(got, {'pay_1': entry.pk, 'pay_2': first.pk, 'pay_3': None, 'pay_4': by_ref.pk})  # pay_done: settled
            r = self.client.post(url, data={'items': [{'payment_id': 'pay_1', 'transaction_id': entry.pk},
                                                      {'payment_id': 'pay_2', 'transaction_id': first.pk}]},
                                 content_type='application/json', headers=auth)
            self.assertEqual(r.json(), {'settled': 2}, r.content)
        first.refresh_from_db()
        self.assertEqual((first.status, first.date, first.amount, first.asaas_id),
                         ('realized', date(2026, 11, 29), Decimal('1080'), 'pay_2'))  # paid with fine
        self.assertEqual(Transaction.objects.get(pk=by_ref.pk).status, 'planned')  # not confirmed: untouched

    def test_map_asaas_customer_fills_the_blanks(self):
        other = Contact.objects.create(name='Klaus - Xperium', kind='customer', email='kept@x.com')
        fake = lambda config, method, path, body=None, **q: {  # noqa: E731
            'name': 'Xperiun Servicos em Tecnologia', 'cpfCnpj': '11.222.333/0001-81', 'email': 'fin@xperiun.com',
            'mobilePhone': '(51) 99999-0000', 'postalCode': '90000-000', 'addressNumber': '10', 'province': 'Centro'}
        auth = {'Authorization': f'Bearer {AccessToken.for_user(self.admin)}'}  # type:ignore
        with patch('apps.integrations.asaas_reconcile.request', fake):
            r = self.client.post(f'/api/integrations/asaas/{self.company.pk}/map-customer', content_type='application/json',
                                 data={'asaas_customer_id': 'cus_7', 'contact_id': other.pk}, headers=auth)
            self.assertEqual(r.status_code, 204, r.content)
            other.refresh_from_db()
            self.assertEqual((other.document, other.email, other.phone, other.address_district, other.company_name),
                             ('11222333000181', 'kept@x.com', '51999990000', 'Centro', 'Xperiun Servicos em Tecnologia'))
            r = self.client.post(f'/api/integrations/asaas/{self.company.pk}/map-customer', content_type='application/json',
                                 data={'asaas_customer_id': 'cus_7', 'contact_id': self.contact.pk}, headers=auth)
            self.assertEqual(r.status_code, 400)  # the document belongs to another customer now

    def test_webhook_of_outside_charge_settles_only_a_certain_match(self):
        self.contact.document = '12345678000190'
        self.contact.save()
        inst = self.tx(date(2026, 11, 27), '1454.78')
        self.tx(date(2026, 12, 27), '1454.78')  # next month, same amount: too far from the due date
        fake = lambda config, method, path, body=None, **q: {'name': 'New Marketing', 'cpfCnpj': '12345678000190'}  # noqa: E731
        hook = lambda pid, value: self.client.post(  # noqa: E731
            '/api/webhooks/asaas', content_type='application/json', headers={'asaas-access-token': 'tok'},
            data={'event': 'PAYMENT_RECEIVED', 'payment': {'id': pid, 'customer': 'cus_1', 'value': value,
                                                           'dueDate': '2026-11-27', 'paymentDate': '2026-11-30'}}).json()
        with patch('apps.integrations.asaas_reconcile.request', fake):
            self.assertEqual(hook('pay_x', 999)['status'], 'ignored')  # no installment with that amount
            self.assertEqual(hook('pay_n', 1454.78)['status'], 'processed')
        inst.refresh_from_db()
        self.assertEqual((inst.status, inst.date, inst.asaas_id), ('realized', date(2026, 11, 30), 'pay_n'))
        self.assertEqual(Transaction.objects.filter(status='planned').count(), 1)  # December untouched
