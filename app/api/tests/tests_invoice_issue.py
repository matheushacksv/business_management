"""Issuing NFs from the system again after Asaas/Bling refused them (POST /api/invoice/issue, Invoice.error)."""

import datetime as dt
import importlib
from decimal import Decimal
from unittest.mock import patch

from django.apps import apps
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from ninja_jwt.tokens import AccessToken

from api.tests.tests_asaas import FakeAsaas
from api.tests.tests_assistant_actions import sources
from api.tests.tests_bling import ADDRESS, FakeBling
from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Contact, Group, Invoice, InvoiceEvent, InvoiceKind, Transaction, TransactionStatus
from apps.finance.services import INVOICE_ISSUE_REQUIRES_REALIZED
from apps.integrations.invoices import problem
from apps.integrations.models import AsaasConfig, BlingConfig
from apps.sales import services as sales
from apps.users.models import Role, User

move_errors = importlib.import_module('apps.finance.migrations.0028_invoice_error').move_errors


class FakeAsaasInvoices(FakeAsaas):
    """FakeAsaas that also keeps the NFS-e it made, listed by payment / externalReference like the API."""

    def __init__(self, cnpj):
        super().__init__(cnpj)
        self.invoices = []

    def __call__(self, config, method, path, body=None, **query):
        if path == '/payments/pay_9':
            return {'id': 'pay_9', 'value': 1500.0, 'customer': 'cus_9'}
        if method == 'GET' and path == '/invoices':
            self.calls.append((method, path, body, query))
            return {'data': [i for i in self.invoices if all(i.get(k) == v for k, v in query.items())]}
        r = super().__call__(config, method, path, body, **query)
        if method == 'POST' and path == '/invoices':
            self.invoices.append({**body, 'id': r['id'], 'status': 'SCHEDULED'})
        if path.endswith('/cancel'):
            self.get(path.split('/')[2])['status'] = 'CANCELED'
        return r

    def get(self, asaas_id):
        return next(i for i in self.invoices if i['id'] == asaas_id)


class InvoiceIssueTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        subgroup = finance.create_subgroup_service(name='Assessorias', group=Group.OPERATING_REVENUE)
        contact = Contact.objects.create(name='Fulano', kind='customer', document='12345678000190', state_registration='1234567890',
                                         email='f@x.com', postal_code='90000000', address_number='10', address_district='Centro')
        plan = sales.create_plan_service(name='Starter', nfe_skus=['AP01'])
        sale = sales.create_sale_service(user=self.admin, company_id=self.company.pk, date=dt.date(2026, 11, 1),
                                         amount=Decimal('3000'), contact_id=contact.pk, plan_id=plan.pk)
        sales.generate_receivables_service(user=self.admin, sale_id=sale.pk, subgroup_id=subgroup.pk,
                                           first_date=dt.date(2026, 12, 10), installments=2)
        self.charged, self.cash = Transaction.objects.filter(sale=sale).order_by('date')
        Transaction.objects.filter(pk__in=[self.charged.pk, self.cash.pk]).update(status=TransactionStatus.REALIZED)
        self.charged.refresh_from_db()
        self.cash.refresh_from_db()
        Transaction.objects.filter(pk=self.charged.pk).update(asaas_id='pay_9')
        self.nfse = Invoice.objects.get_or_create(transaction=self.charged, kind=InvoiceKind.SERVICE)[0]
        self.nfse_cash = Invoice.objects.get_or_create(transaction=self.cash, kind=InvoiceKind.SERVICE)[0]
        self.nfe = Invoice.objects.get_or_create(transaction=self.charged, kind=InvoiceKind.PRODUCT)[0]
        self.nfe_cash = Invoice.objects.get_or_create(transaction=self.cash, kind=InvoiceKind.PRODUCT)[0]
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='tok', service_name='Consultoria')
        BlingConfig.objects.create(company=self.company, client_id='cid', client_secret='s', nature_id=7, access_token='at',
                                   refresh_token='rt', expires_at=timezone.now() + dt.timedelta(hours=6))
        self.asaas, self.bling = FakeAsaasInvoices(self.company.cnpj), FakeBling()
        for target, value in (('apps.integrations.asaas.request', self.asaas), ('apps.integrations.bling.request', self.bling),
                              ('apps.integrations.bling._address', lambda c: ADDRESS),
                              ('apps.integrations.bling.attach_files', lambda *a: [])):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def issue(self, *invoices, user=None):
        token = AccessToken.for_user(user or self.admin)  # type:ignore
        return self.client.post('/api/invoice/issue', data={'ids': [i.pk for i in invoices]}, content_type='application/json',
                                headers={'Authorization': f'Bearer {token}'})

    def asaas_error(self, invoice, description='CEP do cliente inválido'):
        invoice.refresh_from_db()
        self.asaas.get(invoice.asaas_id)['status'] = 'ERROR'
        r = self.client.post('/api/webhooks/asaas', content_type='application/json', headers={'asaas-access-token': 'tok'},
                             data={'event': 'INVOICE_ERROR', 'invoice': {'id': invoice.asaas_id, 'status': 'ERROR',
                                                                         'statusDescription': description}})
        self.assertEqual(r.json()['status'], 'processed')
        invoice.refresh_from_db()

    def test_asaas_error_unlinks_then_issuing_again_cancels_it_and_requests_a_new_one(self):
        self.assertTrue(self.issue(self.nfse).json()[0]['ok'])
        self.asaas_error(self.nfse)
        self.assertEqual((self.nfse.done, self.nfse.asaas_id, self.nfse.error), (False, '', 'CEP do cliente inválido'))
        self.assertEqual(problem(self.nfse), '')  # the assistant takes it too
        listed = self.client.get('/api/invoice/pending?reason=error', headers={'Authorization': f'Bearer {AccessToken.for_user(self.admin)}'})
        self.assertEqual([(i['id'], i['error']) for i in listed.json()['items']], [(self.nfse.pk, 'CEP do cliente inválido')])

        self.assertEqual(self.issue(self.nfse).json(), [{'invoice_id': self.nfse.pk, 'ok': True, 'message': 'enviada para emissão'}])
        first, second = self.asaas.made('POST', '/invoices')
        self.assertEqual(self.asaas.made('POST', f'/invoices/{self.asaas.invoices[0]["id"]}/cancel')[0][2], None)
        self.assertEqual((first[2]['payment'], second[2]['payment']), ('pay_9', 'pay_9'))  # still linked to the charge
        self.nfse.refresh_from_db()
        self.assertEqual((self.nfse.asaas_id, self.nfse.error), (self.asaas.invoices[1]['id'], ''))
        self.assertIn('invoice_issue', sources(InvoiceEvent))

    def test_scheduled_one_is_reused(self):
        self.issue(self.nfse)
        sent = Invoice.objects.get(pk=self.nfse.pk).asaas_id
        Invoice.objects.filter(pk=self.nfse.pk).update(asaas_id='', error='Asaas indisponível: timeout')  # answer lost
        self.issue(self.nfse)
        self.assertEqual(len(self.asaas.made('POST', '/invoices')), 1)
        self.assertEqual(Invoice.objects.get(pk=self.nfse.pk).asaas_id, sent)

    def test_standalone_error_issued_again_with_the_same_reference(self):
        self.issue(self.nfse_cash)
        self.asaas_error(self.nfse_cash)
        self.issue(self.nfse_cash)
        made = self.asaas.made('POST', '/invoices')
        self.assertEqual([c[2]['externalReference'] for c in made], [f'nfse-tx-{self.cash.pk}'] * 2)
        self.assertEqual([i['status'] for i in self.asaas.invoices], ['CANCELED', 'SCHEDULED'])
        self.issue(self.nfse_cash)  # sent already: refused, nothing new on Asaas
        self.assertEqual(len(self.asaas.made('POST', '/invoices')), 2)

    def test_endpoint_results_per_nf_failure_kept_permission_and_limit(self):
        Invoice.objects.filter(pk=self.nfse.pk).update(done=True, issue_date=dt.date(2026, 12, 1))
        with patch('apps.integrations.bling.check_product', side_effect=ValidationError('Bling: CEP inválido')):
            r = self.issue(self.nfse, self.nfe)
        self.assertEqual(r.json(), [{'invoice_id': self.nfse.pk, 'ok': False, 'message': 'NF já emitida'},
                                    {'invoice_id': self.nfe.pk, 'ok': False, 'message': 'Bling: CEP inválido'}])
        self.assertEqual(Invoice.objects.get(pk=self.nfse.pk).error, '')  # not a failed issuing: nothing stored
        self.bling.status = 4  # sent, rejected by SEFAZ: stored, and the same NF-e is sent again later
        self.assertEqual(self.issue(self.nfe_cash).json()[0]['ok'], False)
        self.nfe_cash.refresh_from_db()
        self.assertIn('rejeitada', self.nfe_cash.error)
        self.bling.status = 5
        self.assertEqual(self.issue(self.nfe_cash).json()[0]['ok'], True)
        self.nfe_cash.refresh_from_db()
        self.assertEqual((self.nfe_cash.done, self.nfe_cash.error, len(self.bling.made('POST', '/nfe'))), (True, '', 1))

        accountant = User.objects.create_user(email='c@test.com', password='Str@ngPassw8rd2026', role=Role.ACCOUNTANT)
        self.assertEqual(self.issue(self.nfse_cash, user=accountant).status_code, 403)
        too_many = self.client.post('/api/invoice/issue', data={'ids': list(range(1, 52))}, content_type='application/json',
                                    headers={'Authorization': f'Bearer {AccessToken.for_user(self.admin)}'})
        self.assertEqual(too_many.status_code, 422)
        self.assertFalse(self.asaas.made('POST', '/invoices'))

    def test_planned_retry_is_blocked_before_any_integration_call(self):
        Transaction.objects.filter(pk=self.charged.pk).update(status=TransactionStatus.PLANNED)
        Invoice.objects.filter(pk=self.nfse.pk).update(error='CEP do cliente inválido')

        response = self.issue(self.nfse)

        self.assertEqual(response.json(), [{
            'invoice_id': self.nfse.pk, 'ok': False, 'message': INVOICE_ISSUE_REQUIRES_REALIZED,
        }])
        self.assertFalse(self.asaas.made('GET', '/invoices'))
        self.assertFalse(self.asaas.made('POST', '/invoices'))
        self.assertFalse(self.bling.calls)

    def test_mixed_batch_issues_only_realized_service_and_product_invoices(self):
        Transaction.objects.filter(pk=self.charged.pk).update(status=TransactionStatus.PLANNED)

        response = self.issue(self.nfse, self.nfe, self.nfse_cash, self.nfe_cash)

        results = response.json()
        self.assertEqual([r['ok'] for r in results], [False, False, True, True])
        self.assertEqual([r['message'] for r in results[:2]], [INVOICE_ISSUE_REQUIRES_REALIZED] * 2)
        self.assertEqual(len(self.asaas.made('POST', '/invoices')), 1)
        self.assertEqual(self.asaas.made('POST', '/invoices')[0][2]['externalReference'], f'nfse-tx-{self.cash.pk}')
        self.assertEqual(len(self.bling.made('POST', '/nfe')), 1)
        self.nfse_cash.refresh_from_db()
        self.nfe_cash.refresh_from_db()
        self.assertTrue(self.nfse_cash.asaas_id)
        self.assertTrue(self.nfe_cash.done)

    def test_migration_moves_errors_out_of_notes(self):
        Invoice.objects.filter(pk=self.nfse.pk).update(asaas_id='inv_1', notes='Asaas: CEP do cliente inválido')
        Invoice.objects.filter(pk=self.nfse_cash.pk).update(asaas_id='inv_2', notes='Asaas: série da DPS')
        Invoice.objects.filter(pk=self.nfse_cash.pk).update(asaas_id='inv_3')  # re-requested by hand after the error
        Invoice.objects.filter(pk=self.nfe.pk).update(bling_id='5', notes='Bling: NF-e denegada, veja o motivo no Bling e emita de novo')
        Invoice.objects.filter(pk=self.nfe_cash.pk).update(bling_id='6', notes='Bling: NF-e rejeitada, veja o motivo no Bling e emita de novo')
        move_errors(apps, None)
        got = {i.pk: (i.asaas_id, i.bling_id, i.error, i.notes[:8]) for i in Invoice.objects.all()}
        self.assertEqual(got[self.nfse.pk], ('', '', 'CEP do cliente inválido', 'Asaas: C'))
        self.assertEqual(got[self.nfse_cash.pk], ('inv_3', '', '', 'Asaas: s'))
        self.assertEqual(got[self.nfe.pk], ('', '', 'Bling: NF-e denegada, veja o motivo no Bling e emita de novo', 'Bling: N'))
        self.assertEqual(got[self.nfe_cash.pk][:2], ('', '6'))
        self.assertIn('rejeitada', got[self.nfe_cash.pk][2])
