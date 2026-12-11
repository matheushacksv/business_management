import datetime as dt
from decimal import Decimal
from unittest.mock import patch

import pghistory.models
from django.test import TestCase
from django.utils import timezone
from ninja_jwt.tokens import AccessToken

from apps.companies.models import Company
from apps.finance import services as finance
from apps.finance.models import Group, Invoice, SalePart, Transaction, TransactionType, Transfer
from apps.sales.models import Plan, Sale
from apps.users.models import Role, User
from apps.users.permissions import PERMISSIONS, READ

D = Decimal


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


class SaleLinkBase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.finance = User.objects.create_user(email='fin@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.manager = User.objects.create_user(email='man@test.com', password='Str@ngPassw8rd2026', role=Role.MANAGER)
        self.a = Company.objects.create(name='Empresa A', cnpj='81585365000127')
        self.b = Company.objects.create(name='Empresa B', cnpj='11222333000181')
        self.finance.companies.add(self.a)
        self.manager.companies.add(self.a)
        self.contact = finance.create_contact_service(name='Cliente A', company_name='Cliente A LTDA')
        self.payer = finance.create_contact_service(name='Pagador diferente')
        self.other_contact = finance.create_contact_service(name='Cliente B')
        self.plan = Plan.objects.create(name='Mentoria')
        self.revenue = finance.create_subgroup_service(name='Vendas', group=Group.OPERATING_REVENUE)
        self.sale = self.create_sale(contact=self.contact)

    def create_sale(self, *, company=None, contact=None, day=dt.date(2026, 1, 10), amount='1000', **extra):
        return Sale.objects.create(
            company=company or self.a, contact=contact, plan=self.plan, date=day, amount=D(amount), **extra,
        )

    def create_tx(self, *, company=None, contact=None, type=TransactionType.INFLOW, sale=None, **extra):
        return Transaction.objects.create(
            company=company or self.a, contact=contact or self.contact, subgroup=self.revenue,
            date=dt.date(2026, 2, 1), amount=D('100'), type=type, sale=sale, **extra,
        )

    def post_link(self, ids=None, sale_id=..., user=None, **filters):
        body = dict(filters)
        if ids is not None:
            body['transaction_ids'] = [tx.pk if isinstance(tx, Transaction) else tx for tx in ids]
        if sale_id is not ...:
            body['sale_id'] = sale_id.pk if isinstance(sale_id, Sale) else sale_id
        return self.client.post(
            '/api/transaction/link-sale', data=body, content_type='application/json',
            headers=auth_for(user or self.finance),
        )


class LinkTransactionsToSaleTests(SaleLinkBase):
    def test_link_relink_preserve_part_and_unlink(self):
        tx = self.create_tx(contact=self.payer)  # a payer may differ from the sale's customer
        old_timestamp = timezone.now() - dt.timedelta(days=2)
        Transaction.objects.filter(pk=tx.pk).update(updated_at=old_timestamp)

        response = self.post_link([tx], self.sale)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 1})
        tx.refresh_from_db()
        self.assertEqual((tx.sale_id, tx.sale_part, tx.contact_id), (self.sale.pk, SalePart.INSTALLMENT, self.payer.pk))
        self.assertGreater(tx.updated_at, old_timestamp)
        shown = self.client.get(f'/api/transaction/{tx.pk}', headers=auth_for(self.finance)).json()
        self.assertEqual((shown['sale_id'], shown['sale_label']), (self.sale.pk, f'#{self.sale.pk} · Mentoria'))
        self.assertTrue(pghistory.models.Events.objects.filter(
            pgh_label='update', pgh_context__user=self.finance.pk,
        ).exists())

        Transaction.objects.filter(pk=tx.pk).update(sale_part=SalePart.DOWN_PAYMENT)
        self.assertEqual(self.post_link([tx], self.sale).status_code, 200)
        tx.refresh_from_db()
        self.assertEqual(tx.sale_part, SalePart.DOWN_PAYMENT)  # an explicit part of the same sale survives

        other_sale = self.create_sale(contact=self.other_contact)
        self.assertEqual(self.post_link([tx], other_sale).status_code, 200)
        tx.refresh_from_db()
        self.assertEqual((tx.sale_id, tx.sale_part), (other_sale.pk, SalePart.INSTALLMENT))

        self.assertEqual(self.post_link([tx], None).status_code, 200)
        tx.refresh_from_db()
        self.assertIsNone(tx.sale_id)
        self.assertEqual(tx.sale_part, '')

    def test_outflow_transfer_and_other_company_are_rejected(self):
        outflow = self.create_tx(type=TransactionType.OUTFLOW)
        transfer = Transfer.objects.create(created_by=self.admin)
        leg = self.create_tx(transfer=transfer)
        other_company_sale = self.create_sale(company=self.b, contact=self.contact)
        tx = self.create_tx()

        for target, sale in ((outflow, self.sale), (leg, self.sale), (tx, other_company_sale)):
            with self.subTest(transaction=target.pk, sale=sale.pk):
                response = self.post_link([target], sale, user=self.admin)
                self.assertEqual(response.status_code, 400, response.content)
                target.refresh_from_db()
                self.assertIsNone(target.sale_id)

    def test_company_scope_hides_transactions_and_sales_without_changes(self):
        outside_tx = self.create_tx(company=self.b)
        outside_sale = self.create_sale(company=self.b, contact=self.contact)
        mine = self.create_tx()

        self.assertEqual(self.post_link([outside_tx], outside_sale).status_code, 404)
        self.assertEqual(self.post_link([mine], outside_sale).status_code, 404)
        outside_tx.refresh_from_db()
        mine.refresh_from_db()
        self.assertIsNone(outside_tx.sale_id)
        self.assertIsNone(mine.sale_id)

    def test_requires_transactions_and_sales_change(self):
        tx = self.create_tx()

        self.assertEqual(self.post_link([tx], self.sale, user=self.manager).status_code, 403)
        with patch.dict(PERMISSIONS[Role.FINANCE], {'sales': READ}):
            self.assertEqual(self.post_link([tx], self.sale).status_code, 403)
        tx.refresh_from_db()
        self.assertIsNone(tx.sale_id)

    def test_filter_mode_links_every_matching_transaction(self):
        first = self.create_tx()
        second = self.create_tx(contact=self.payer)
        linked = self.create_tx(sale=self.sale)
        self.create_tx(type=TransactionType.OUTFLOW)
        self.create_tx(company=self.b)

        response = self.post_link(sale_id=self.sale, no_sale=True)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'affected': 2})
        self.assertEqual(Transaction.objects.filter(pk__in=[first.pk, second.pk], sale=self.sale).count(), 2)
        linked.refresh_from_db()
        self.assertEqual(linked.sale_part, '')  # already linked rows were not part of the no-sale selection


class SaleSuggestionTests(SaleLinkBase):
    def test_same_contact_first_then_other_sales_with_display_fields(self):
        older = self.create_sale(contact=self.contact, day=dt.date(2025, 12, 1))
        newer_same = self.create_sale(contact=self.contact, day=dt.date(2026, 1, 20))
        other = self.create_sale(contact=self.other_contact, day=dt.date(2026, 2, 1), amount='2000')
        outside = self.create_sale(company=self.b, contact=self.contact)

        response = self.client.get(
            f'/api/sale/suggestions?contact_id={self.contact.pk}&company_id={self.a.pk}',
            headers=auth_for(self.finance),
        )

        self.assertEqual(response.status_code, 200, response.content)
        rows = response.json()
        self.assertEqual([row['id'] for row in rows], [newer_same.pk, self.sale.pk, older.pk, other.pk])
        self.assertEqual([row['same_contact'] for row in rows], [True, True, True, False])
        self.assertNotIn(outside.pk, [row['id'] for row in rows])
        self.assertEqual(rows[0]['company_name'], 'Empresa A')
        self.assertEqual(rows[0]['contact_name'], 'Cliente A')
        self.assertEqual(rows[0]['plan_name'], 'Mentoria')

    def test_search_and_company_scope(self):
        by_company_name = self.create_sale(contact=self.other_contact)
        by_id = self.create_sale(contact=self.payer)
        self.create_sale(company=self.b, contact=self.contact)

        search = self.client.get('/api/sale/suggestions?search=Cliente%20B', headers=auth_for(self.finance))
        self.assertEqual([row['id'] for row in search.json()], [by_company_name.pk])
        search = self.client.get(f'/api/sale/suggestions?search=%23{by_id.pk}', headers=auth_for(self.finance))
        self.assertEqual([row['id'] for row in search.json()], [by_id.pk])
        denied = self.client.get(f'/api/sale/suggestions?company_id={self.b.pk}', headers=auth_for(self.finance))
        self.assertEqual(denied.status_code, 404)


class NoSaleFilterAndInvoiceMetadataTests(SaleLinkBase):
    def test_no_sale_lists_only_unlinked_inflows_that_are_not_transfers(self):
        unlinked = self.create_tx()
        self.create_tx(sale=self.sale)
        self.create_tx(type=TransactionType.OUTFLOW)
        transfer = Transfer.objects.create(created_by=self.admin)
        self.create_tx(transfer=transfer)
        self.create_tx(company=self.b)

        response = self.client.get('/api/transaction?no_sale=true', headers=auth_for(self.finance))

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([row['id'] for row in response.json()['items']], [unlinked.pk])

    def test_pending_invoice_exposes_transaction_sale_and_contact_ids(self):
        tx = self.create_tx()
        invoice = Invoice.objects.create(transaction=tx, error='Parcela sem venda: vincule antes de emitir')

        response = self.client.get('/api/invoice/pending?reason=all', headers=auth_for(self.finance))

        self.assertEqual(response.status_code, 200, response.content)
        row = next(row for row in response.json()['items'] if row['id'] == invoice.pk)
        self.assertEqual(row['transaction_id'], tx.pk)
        self.assertIsNone(row['sale_id'])
        self.assertEqual(row['contact_id'], self.contact.pk)
