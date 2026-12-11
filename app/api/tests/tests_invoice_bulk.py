from datetime import date
from decimal import Decimal

from django.test import TestCase
from ninja_jwt.tokens import AccessToken

from apps.companies.models import Company
from apps.finance import services
from apps.finance.models import Group, Invoice, InvoiceKind, InvoiceShare, TransactionStatus, TransactionType
from apps.users.models import Role, User


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


class BulkInvoiceEndpointTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.finance = User.objects.create_user(email='fin@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.accountant = User.objects.create_user(email='acc@test.com', password='Str@ngPassw8rd2026', role=Role.ACCOUNTANT)
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.other_company = Company.objects.create(name='B', cnpj='11222333000181')
        self.finance.companies.add(self.company)
        self.accountant.companies.add(self.company)
        self.rent = services.create_subgroup_service(name='Rent', group=Group.FIXED_COSTS)
        self.expense = self.tx()
        self.other_expense = self.tx(company=self.other_company)

    def tx(self, company=None, day=date(2026, 1, 10), **extra):
        return services.create_transaction_service(
            user=self.admin, company_id=(company or self.company).pk, subgroup_id=self.rent.pk,
            date=day, amount=Decimal('100'), type=TransactionType.OUTFLOW, **extra,
        )

    def invoice(self, tx=None, **fields):
        return services.create_invoice_service(user=self.admin, transaction_id=(tx or self.expense).pk, **fields)

    def bulk(self, data, user=None):
        return self.client.post(
            '/api/invoice/bulk', data=data, content_type='application/json',
            headers=auth_for(user or self.finance),
        )

    def bulk_transactions(self, data, user=None):
        return self.client.post(
            '/api/transaction/bulk-invoices', data=data, content_type='application/json',
            headers=auth_for(user or self.finance),
        )

    def pending_ids(self, query=''):
        response = self.client.get(f'/api/invoice/pending?{query}', headers=auth_for(self.finance))
        self.assertEqual(response.status_code, 200, response.content)
        return {item['id'] for item in response.json()['items']}

    def test_bulk_done_by_ids_uses_dates_and_preserves_done_invoices(self):
        first = self.invoice()
        second_tx = self.tx(day=date(2026, 2, 3))
        second = self.invoice(second_tx)
        done_tx = self.tx(day=date(2026, 3, 4))
        done = self.invoice(done_tx, done=True, number='77', issue_date=date(2026, 3, 1))

        response = self.bulk({'ids': [first.pk, second.pk, done.pk], 'action': 'done', 'use_transaction_date': True})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 2, 'skipped': 1})
        first.refresh_from_db()
        second.refresh_from_db()
        done.refresh_from_db()
        self.assertEqual((first.done, first.issue_date), (True, date(2026, 1, 10)))
        self.assertEqual((second.done, second.issue_date), (True, date(2026, 2, 3)))
        self.assertEqual((done.number, done.issue_date), ('77', date(2026, 3, 1)))

    def test_bulk_done_requires_a_date_and_change_permission(self):
        invoice = self.invoice()

        self.assertEqual(self.bulk({'ids': [invoice.pk], 'action': 'done'}).status_code, 422)
        response = self.bulk(
            {'ids': [invoice.pk], 'action': 'done', 'issue_date': '2026-01-10'}, user=self.accountant,
        )

        self.assertEqual(response.status_code, 403)
        invoice.refresh_from_db()
        self.assertFalse(invoice.done)

    def test_bulk_by_filters_respects_period_kind_and_company_scope(self):
        january = self.invoice()
        february = self.invoice(self.tx(day=date(2026, 2, 10)))
        other = self.invoice(self.other_expense)

        response = self.bulk({
            'action': 'done', 'issue_date': '2026-01-12', 'reason': 'pending',
            'date_from': '2026-01-01', 'date_to': '2026-01-31',
        })

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 1, 'skipped': 0})
        self.assertTrue(Invoice.objects.get(pk=january.pk).done)
        self.assertFalse(Invoice.objects.get(pk=february.pk).done)
        self.assertFalse(Invoice.objects.get(pk=other.pk).done)

    def test_bulk_and_share_by_filters_honor_transaction_status(self):
        planned = self.invoice()
        realized = self.invoice(self.tx(status=TransactionStatus.REALIZED))

        response = self.bulk({
            'action': 'done', 'issue_date': '2026-01-12', 'reason': 'pending',
            'transaction_status': 'realized',
        })

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 1, 'skipped': 0})
        self.assertFalse(Invoice.objects.get(pk=planned.pk).done)
        self.assertTrue(Invoice.objects.get(pk=realized.pk).done)

        response = self.client.post(
            '/api/invoice/share', data={'reason': 'all', 'transaction_status': 'planned'},
            content_type='application/json', headers=auth_for(self.finance),
        )
        self.assertEqual(response.status_code, 200, response.content)
        share = InvoiceShare.objects.get(token=response.json()['token'])
        self.assertEqual(list(share.invoices.values_list('pk', flat=True)), [planned.pk])

    def test_bulk_kind_skips_unique_conflicts_and_supports_filtered_target_kind(self):
        conflict_tx = self.tx()
        service = self.invoice(conflict_tx, kind=InvoiceKind.SERVICE)
        product = self.invoice(conflict_tx, kind=InvoiceKind.PRODUCT)
        movable_tx = self.tx()
        movable = self.invoice(movable_tx, kind=InvoiceKind.PRODUCT)

        response = self.bulk({'ids': [service.pk, product.pk, movable.pk], 'action': 'kind', 'kind': 'service'})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 1, 'skipped': 2})
        self.assertEqual(Invoice.objects.get(pk=product.pk).kind, InvoiceKind.PRODUCT)
        self.assertEqual(Invoice.objects.get(pk=movable.pk).kind, InvoiceKind.SERVICE)

        another = self.invoice(self.tx(day=date(2026, 2, 10)), kind=InvoiceKind.PRODUCT)
        response = self.bulk({
            'action': 'kind', 'kind': 'product', 'target_kind': 'service', 'reason': 'pending',
            'date_from': '2026-02-01', 'date_to': '2026-02-28',
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 1, 'skipped': 0})
        self.assertEqual(Invoice.objects.get(pk=another.pk).kind, InvoiceKind.SERVICE)

    def test_bulk_delete_never_removes_done_or_integration_invoices(self):
        removable = self.invoice()
        done = self.invoice(self.tx(), done=True, issue_date=date(2026, 1, 10))
        asaas = self.invoice(self.tx())
        bling = self.invoice(self.tx(), kind=InvoiceKind.PRODUCT)
        Invoice.objects.filter(pk=asaas.pk).update(asaas_id='inv_123')
        Invoice.objects.filter(pk=bling.pk).update(bling_id='bling_123')

        response = self.bulk({
            'ids': [removable.pk, done.pk, asaas.pk, bling.pk], 'action': 'delete',
        })

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 1, 'skipped': 3})
        self.assertFalse(Invoice.objects.filter(pk=removable.pk).exists())
        self.assertCountEqual(
            Invoice.objects.filter(pk__in=[done.pk, asaas.pk, bling.pk]).values_list('pk', flat=True),
            [done.pk, asaas.pk, bling.pk],
        )

    def test_bulk_ids_outside_company_scope_are_not_touched(self):
        mine = self.invoice()
        other = self.invoice(self.other_expense)

        response = self.bulk({
            'ids': [mine.pk, other.pk], 'action': 'done', 'issue_date': '2026-01-10',
        })

        self.assertEqual(response.status_code, 404)
        self.assertFalse(Invoice.objects.get(pk=mine.pk).done)
        self.assertFalse(Invoice.objects.get(pk=other.pk).done)

    def test_waive_file_completes_only_done_invoices_and_can_be_undone(self):
        done = self.invoice(done=True, issue_date=date(2026, 1, 10))
        pending = self.invoice(self.tx())
        self.assertEqual(self.pending_ids(), {done.pk, pending.pk})
        listed = self.client.get('/api/transaction?invoice=missing_attachment', headers=auth_for(self.finance)).json()
        self.assertEqual({tx['id'] for tx in listed['items']}, {self.expense.pk})

        response = self.bulk({'ids': [done.pk, pending.pk], 'action': 'waive_file'})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 1, 'skipped': 1})
        self.assertEqual(self.pending_ids(), {pending.pk})
        self.assertEqual(self.pending_ids('reason=missing_attachment'), set())
        self.assertEqual(self.pending_ids('reason=done'), {done.pk})
        listed = self.client.get('/api/transaction?invoice=missing_attachment', headers=auth_for(self.finance)).json()
        self.assertEqual(listed['items'], [])

        response = self.client.patch(
            f'/api/invoice/{done.pk}', data={'file_waived': False}, content_type='application/json',
            headers=auth_for(self.finance),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()['file_waived'])
        self.assertEqual(self.pending_ids('reason=missing_attachment'), {done.pk})

    def test_transaction_bulk_invoices_creates_and_removes_kinds_by_ids(self):
        blank = self.tx()
        existing = self.tx()
        service = self.invoice(existing, kind=InvoiceKind.SERVICE, done=True, issue_date=date(2026, 1, 10))
        product = self.invoice(existing, kind=InvoiceKind.PRODUCT)
        protected = self.invoice(self.tx(), kind=InvoiceKind.PRODUCT)
        Invoice.objects.filter(pk=protected.pk).update(asaas_id='inv_123')

        response = self.bulk_transactions({
            'ids': [blank.pk, existing.pk, protected.transaction_id],
            'kinds': ['service'], 'already_done': True,
        })

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 3, 'skipped': 0})
        created = Invoice.objects.get(transaction=blank)
        self.assertEqual((created.kind, created.done, created.issue_date), ('service', True, blank.date))
        self.assertTrue(Invoice.objects.filter(pk=service.pk, done=True).exists())
        self.assertFalse(Invoice.objects.filter(pk=product.pk).exists())
        self.assertTrue(Invoice.objects.filter(pk=protected.pk).exists())
        self.assertTrue(Invoice.objects.filter(transaction_id=protected.transaction_id, kind='service', done=True).exists())

    def test_transaction_bulk_invoices_noop_and_none_choice(self):
        tx = self.tx()
        pending = self.invoice(tx)
        done = self.invoice(tx, kind=InvoiceKind.PRODUCT, done=True, issue_date=date(2026, 1, 10))

        response = self.bulk_transactions({'ids': [tx.pk], 'kinds': ['service']})
        # The done product is protected and the chosen service already existed: a no-op.
        self.assertEqual(response.json(), {'affected': 0, 'skipped': 1})

        response = self.bulk_transactions({'ids': [tx.pk], 'kinds': []})
        self.assertEqual(response.json(), {'affected': 1, 'skipped': 0})
        self.assertFalse(Invoice.objects.filter(pk=pending.pk).exists())
        self.assertTrue(Invoice.objects.filter(pk=done.pk).exists())

    def test_transaction_bulk_invoices_by_filters_and_company_scope(self):
        january = self.tx()
        february = self.tx(day=date(2026, 2, 10))

        response = self.bulk_transactions({
            'kinds': ['product'], 'date_from': '2026-01-01', 'date_to': '2026-01-31',
            'company_id': [self.company.pk, self.other_company.pk],
        })

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 2, 'skipped': 0})  # january and the setup expense
        self.assertTrue(Invoice.objects.filter(transaction=january, kind='product').exists())
        self.assertTrue(Invoice.objects.filter(transaction=self.expense, kind='product').exists())
        self.assertFalse(Invoice.objects.filter(transaction=february).exists())
        self.assertFalse(Invoice.objects.filter(transaction=self.other_expense).exists())

    def test_transaction_bulk_invoices_permission_and_id_scope(self):
        other_invoice = self.invoice(self.other_expense)
        body = {'ids': [self.other_expense.pk], 'kinds': []}

        forbidden = self.bulk_transactions(body, user=self.accountant)
        out_of_scope = self.bulk_transactions(body)

        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(out_of_scope.status_code, 404)
        self.assertTrue(Invoice.objects.filter(pk=other_invoice.pk).exists())

    def test_transaction_bulk_invoices_updates_only_open_series(self):
        series = services.create_series_service(
            user=self.admin, kind='installment', count=2, first_date=date(2026, 1, 10),
            company_id=self.company.pk, subgroup_id=self.rent.pk, type=TransactionType.OUTFLOW,
            total_amount=Decimal('200'), invoice_kinds=['service'],
        )
        first, second = list(series.transactions.order_by('series_index'))

        response = self.bulk_transactions({
            'ids': [first.pk], 'kinds': ['product'], 'apply_to_series': True,
        })

        self.assertEqual(response.status_code, 200, response.content)
        series.refresh_from_db()
        self.assertEqual(series.invoice_kinds, ['product'])
        self.assertCountEqual(first.invoices.values_list('kind', flat=True), ['product'])
        self.assertCountEqual(second.invoices.values_list('kind', flat=True), ['service'])

        series.invoice_kinds = ['service']
        series.ended = True
        series.save(update_fields=['invoice_kinds', 'ended'])
        self.bulk_transactions({'ids': [second.pk], 'kinds': ['product'], 'apply_to_series': True})
        series.refresh_from_db()
        self.assertEqual(series.invoice_kinds, ['service'])
