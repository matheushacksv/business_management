import datetime as dt
import json
from decimal import Decimal
from unittest.mock import patch

import pghistory
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.assistant.tools import DEFINITIONS, HANDLERS, LABELS
from apps.companies.models import Company
from apps.dunning.models import Activity, ActivityKind, Card, CardNote, InteractionKind, Stage
from apps.finance import services as finance
from apps.finance.models import Contact, Group, Invoice, InvoiceKind, Transaction, TransactionStatus, TransactionType
from apps.integrations.models import Call, WebhookEvent
from apps.investments import services as investments
from apps.investments.models import Holder, InvestmentKind, MovementKind
from apps.legal.models import ChecklistItem, CollectionCase, LegalStage
from apps.sales import services as sales
from apps.sales.models import CommissionKind, Sale, Salesperson
from apps.users.models import Role, User


class AssistantToolRegistryTests(TestCase):
    def test_labels_handlers_and_definitions_match(self):
        self.assertEqual(set(LABELS), set(HANDLERS))
        defined = [d['name'] for d in DEFINITIONS]
        self.assertEqual(len(defined), len(set(defined)))
        self.assertEqual(set(defined), set(HANDLERS))
        for name, label in LABELS.items():
            self.assertTrue(label.strip(), name)


class AssistantToolHandlersTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='Enriquecedor', cnpj='81585365000127', initial_balance=Decimal('1000.00'))
        self.other_company = Company.objects.create(name='Outra', cnpj='11222333000181')
        self.scoped_user = User.objects.create_user(email='scoped@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.scoped_user.companies.add(self.company)

        self.contact = Contact.objects.create(name='Souto Digital', kind='customer', phone='5511999990000')
        self.sub_rev = finance.create_subgroup_service(name='Assessoria', group=Group.OPERATING_REVENUE)
        self.sub_cost = finance.create_subgroup_service(name='Ferramentas', group=Group.FIXED_COSTS)

    def _assert_json_safe(self, payload: dict):
        json.dumps(payload)

    def test_phase1_handlers_return_iso_dates_money_and_links(self):
        tx = Transaction.objects.create(
            company=self.company, subgroup=self.sub_rev, contact=self.contact,
            date=self.today, amount=Decimal('1500.00'), type=TransactionType.INFLOW,
        )
        sale = sales.create_sale_service(
            user=self.admin, company_id=self.company.pk, date=self.today, amount=Decimal('3000.00'),
            contact_id=self.contact.pk,
        )
        stage = Stage.objects.create(name='Lembrete', position=1)
        card = Card.objects.create(
            company=self.company, contact=self.contact, stage=stage,
            overdue_since=self.today - dt.timedelta(days=5),
        )

        res_cust = HANDLERS['search_customers'](self.admin, text='souto')
        self.assertEqual(res_cust['customers'][0]['link'], f'/registers/contacts/{self.contact.pk}')

        res_tx = HANDLERS['list_transactions'](self.admin, contact_id=self.contact.pk)
        self.assertEqual(res_tx['transactions'][0]['date'], self.today.isoformat())
        self.assertEqual(res_tx['transactions'][0]['amount'], '1500.00')
        self.assertEqual(res_tx['transactions'][0]['link'], f'/transactions?transaction={tx.pk}')

        res_sum = HANDLERS['month_summary'](self.admin, year=self.today.year, month=self.today.month)
        self.assertEqual(res_sum['operating_revenue'], '1500.00')
        self.assertEqual(res_sum['link'], f'/reports/dre?year={self.today.year}')

        res_dun = HANDLERS['dunning_cards'](self.admin, contact_id=self.contact.pk)
        self.assertEqual(res_dun['cards'][0]['link'], f'/dunning?card={card.pk}')
        self.assertEqual(res_dun['cards'][0]['late_since'], card.overdue_since.isoformat())

        res_sales = HANDLERS['customer_sales'](self.admin, contact_id=self.contact.pk)
        self.assertEqual(res_sales['sales'][0]['date'], self.today.isoformat())
        self.assertEqual(res_sales['sales'][0]['link'], f'/sales?sale={sale.pk}')

    def test_legal_cases(self):
        stage = LegalStage.objects.create(name='Acordo', position=1, requires_agreement=True)
        ChecklistItem.objects.create(label='Procuração assinada', required=True, active=True, position=99)
        case = CollectionCase.objects.create(
            company=self.company, contact=self.contact, stage=stage,
            proposal_amount=Decimal('5000.00'), paid_amount=Decimal('1000.00'),
            agreement='Acordo 2x',
        )
        due = self.today + dt.timedelta(days=10)
        Transaction.objects.create(
            company=self.company, subgroup=self.sub_rev, contact=self.contact,
            date=due, amount=Decimal('2000.00'), type=TransactionType.INFLOW,
            status=TransactionStatus.PLANNED, collection_case=case, agreement_installment=True,
        )
        closed_case = CollectionCase.objects.create(
            company=self.company, contact=self.contact, stage=stage, closed_at=self.today,
        )
        CollectionCase.objects.create(company=self.other_company, contact=self.contact, stage=stage)

        res = HANDLERS['legal_cases'](self.scoped_user, contact_id=self.contact.pk, only_open=True)
        self._assert_json_safe(res)
        self.assertEqual(res['total_count'], 1)
        self.assertEqual(res['list_link'], '/legal')
        row = res['cases'][0]
        self.assertEqual(row['id'], case.pk)
        self.assertEqual(row['due_amount'], '2000.00')
        self.assertEqual(row['next_installment_date'], due.isoformat())
        self.assertEqual(row['next_installment_amount'], '2000.00')
        self.assertIn('Procuração assinada', row['checklist_pending'])
        self.assertGreaterEqual(row['checklist_total'], 1)
        self.assertEqual(row['link'], f'/legal?case={case.pk}')

        res_all = HANDLERS['legal_cases'](self.scoped_user, only_open=False)
        self.assertEqual({c['id'] for c in res_all['cases']}, {case.pk, closed_case.pk})

    def test_commissions(self):
        seller = Salesperson.objects.create(name='Ana Vendedora')
        sale = sales.create_sale_service(
            user=self.admin, company_id=self.company.pk, date=dt.date(2026, 10, 15),
            amount=Decimal('1000.00'), contact_id=self.contact.pk, salesperson_id=seller.pk,
        )
        Sale.objects.filter(pk=sale.pk).update(contract_signed_at=dt.datetime(2026, 10, 16, tzinfo=dt.UTC))  # signed contract + paid: released
        # First payment in October 2026 releases commission for November 2026
        Transaction.objects.create(
            company=self.company, subgroup=self.sub_rev, contact=self.contact, sale=sale,
            date=dt.date(2026, 10, 20), amount=Decimal('500.00'),
            type=TransactionType.INFLOW, status=TransactionStatus.REALIZED,
        )
        sales.create_commission_service(
            user=self.admin, sale_id=sale.pk, salesperson_id=seller.pk,
            kind=CommissionKind.CUSTOMER_SUCCESS, fixed_amount=Decimal('120.00'), description='Bônus',
        )

        res = HANDLERS['commissions'](self.admin, month='2026-11', salesperson_id=seller.pk, status='pending')
        self._assert_json_safe(res)
        self.assertEqual(res['month'], '2026-11')
        self.assertEqual(res['total_count'], 2)
        # 10% seller commission after default 10% company tax (90.00) + 120.00 fixed bonus
        self.assertEqual(res['grand_total'], '210.00')
        self.assertEqual(res['totals_by_professional'][0]['salesperson'], 'Ana Vendedora')
        self.assertEqual(res['totals_by_professional'][0]['count'], 2)
        self.assertEqual(res['totals_by_professional'][0]['total'], '210.00')
        self.assertEqual(res['commissions'][0]['status'], 'pending')
        self.assertEqual(res['commissions'][0]['link'], f'/sales?sale={sale.pk}')
        self.assertEqual(res['link'], f'/sales/commissions?month=2026-11&salesperson_id={seller.pk}&status=pending')

        with self.assertRaises(ValidationError):
            HANDLERS['commissions'](self.admin, month='invalid')

    def test_invoices_pending(self):
        tx1 = Transaction.objects.create(
            company=self.company, subgroup=self.sub_rev, contact=self.contact,
            date=dt.date(2026, 11, 10), amount=Decimal('500.00'), type=TransactionType.INFLOW,
        )
        tx2 = Transaction.objects.create(
            company=self.company, subgroup=self.sub_cost, contact=self.contact,
            date=dt.date(2026, 11, 12), amount=Decimal('200.00'), type=TransactionType.OUTFLOW,
        )
        Invoice.objects.create(transaction=tx1, kind=InvoiceKind.SERVICE, done=False)
        Invoice.objects.create(
            transaction=tx2, kind=InvoiceKind.SERVICE, done=True,
            number='123', issue_date=dt.date(2026, 11, 12),
        )

        res = HANDLERS['invoices_pending'](
            self.admin, company_id=self.company.pk, date_from='2026-11-01', date_to='2026-11-30',
        )
        self._assert_json_safe(res)
        self.assertEqual(res['total_count'], 2)
        self.assertEqual(res['missing_invoice_count'], 1)
        self.assertEqual(res['missing_attachment_count'], 1)
        self.assertIn('/invoices?', res['list_link'])
        self.assertEqual({i['pending_reason'] for i in res['invoices']}, {'missing_invoice', 'missing_attachment'})
        self.assertTrue(all(i['link'].startswith('/transactions?transaction=') for i in res['invoices']))

        Transaction.objects.filter(pk=tx1.pk).update(status=TransactionStatus.REALIZED)
        realized = HANDLERS['invoices_pending'](self.admin, transaction_status='realized')
        planned = HANDLERS['invoices_pending'](self.admin, transaction_status='planned')
        self.assertEqual(realized['total_count'], 1)
        self.assertEqual(realized['invoices'][0]['transaction_status'], TransactionStatus.REALIZED)
        self.assertIn('transaction_status=realized', realized['list_link'])
        self.assertEqual(planned['total_count'], 1)
        self.assertEqual(planned['invoices'][0]['transaction_status'], TransactionStatus.PLANNED)

        res_missing = HANDLERS['invoices_pending'](self.admin, reason='missing_invoice')
        self.assertEqual(res_missing['total_count'], 1)

    def test_cash_projection(self):
        Transaction.objects.create(
            company=self.company, subgroup=self.sub_rev, contact=self.contact,
            date=self.today + dt.timedelta(days=5), amount=Decimal('800.00'),
            type=TransactionType.INFLOW, status=TransactionStatus.PLANNED,
        )
        Transaction.objects.create(
            company=self.company, subgroup=self.sub_cost, contact=self.contact,
            date=self.today + dt.timedelta(days=10), amount=Decimal('300.00'),
            type=TransactionType.OUTFLOW, status=TransactionStatus.PLANNED,
        )

        res_week = HANDLERS['cash_projection'](self.admin, days=30, granularity='week', company_id=self.company.pk)
        self._assert_json_safe(res_week)
        self.assertEqual(res_week['opening'], '1000.00')
        self.assertEqual(res_week['total_inflow'], '800.00')
        self.assertEqual(res_week['total_outflow'], '300.00')
        self.assertEqual(res_week['closing'], '1500.00')
        self.assertEqual(res_week['link'], '/reports/cash-flow')
        self.assertGreaterEqual(len(res_week['periods']), 4)

        res_month = HANDLERS['cash_projection'](self.admin, days=60, granularity='month', company_id=self.company.pk)
        self._assert_json_safe(res_month)
        self.assertEqual(res_month['closing'], '1500.00')
        self.assertEqual(res_month['link'], '/reports/cash-flow')

        with self.assertRaises(ValidationError):
            HANDLERS['cash_projection'](self.admin, days=400)

    def test_asaas_charge_local_only(self):
        tx = Transaction.objects.create(
            company=self.company, subgroup=self.sub_rev, contact=self.contact,
            date=self.today + dt.timedelta(days=3), amount=Decimal('450.00'),
            type=TransactionType.INFLOW, status=TransactionStatus.PLANNED,
            asaas_id='pay_123456', asaas_url='https://sandbox.asaas.com/i/pay_123456',
        )
        WebhookEvent.objects.create(
            source='asaas', key='pay_123456',
            payload={'event': 'PAYMENT_CREATED', 'payment': {'id': 'pay_123456', 'status': 'PENDING'}},
        )

        with patch('urllib.request.urlopen', side_effect=AssertionError('Must not call Asaas API')):
            res = HANDLERS['asaas_charge'](self.admin, transaction_id=tx.pk)
        self._assert_json_safe(res)
        self.assertTrue(res['has_charge'])
        self.assertEqual(res['asaas_id'], 'pay_123456')
        self.assertEqual(res['asaas_url'], 'https://sandbox.asaas.com/i/pay_123456')
        self.assertEqual(res['local_status'], 'pending')
        self.assertEqual(res['last_webhook_event'], 'PAYMENT_CREATED')
        self.assertEqual(res['last_webhook_status'], 'PENDING')
        self.assertEqual(res['link'], f'/transactions?transaction={tx.pk}')

    def test_customer_history(self):
        stage = Stage.objects.create(name='Cobrança', position=1)
        card = Card.objects.create(company=self.company, contact=self.contact, stage=stage, overdue_since=self.today)
        Activity.objects.create(
            card=card, kind=ActivityKind.MESSAGE, title='Enviar WhatsApp',
            due_date=self.today, done_at=timezone.now(), done_by=self.admin,
        )
        CardNote.objects.create(
            card=card, kind=InteractionKind.PROMISE, text='Prometeu pagar',
            author=self.admin, promise_date=self.today + dt.timedelta(days=2), promise_amount=Decimal('250.00'),
        )
        Call.objects.create(contact=self.contact, user=self.admin, called='+5511999990000', duration=42, answered_at=timezone.now())

        res = HANDLERS['customer_history'](self.admin, contact_id=self.contact.pk)
        self._assert_json_safe(res)
        self.assertEqual(res['link'], f'/registers/contacts/{self.contact.pk}')
        self.assertEqual(res['total_count'], 3)
        kinds = {ev['kind'] for ev in res['events']}
        self.assertEqual(kinds, {'activity', 'interaction', 'call'})
        promise_ev = next(ev for ev in res['events'] if ev['kind'] == 'interaction')
        self.assertEqual(promise_ev['promise_amount'], '250.00')

    def test_audit_log(self):
        tx = finance.create_transaction_service(
            user=self.admin, company_id=self.company.pk, subgroup_id=self.sub_rev.pk,
            date=self.today, amount=Decimal('100.00'), type=TransactionType.INFLOW,
        )
        with pghistory.context(user=self.admin.pk, source='manual_test'):
            tx.amount = Decimal('150.00')
            tx.save(update_fields=['amount', 'updated_at'])

        res_obj = HANDLERS['audit_log'](self.admin, target='transaction', target_id=tx.pk)
        self._assert_json_safe(res_obj)
        self.assertEqual(res_obj['link'], f'/transactions?transaction={tx.pk}')
        self.assertEqual(res_obj['list_link'], '/admin/audit')
        update_ev = next(ev for ev in res_obj['events'] if ev['action'] == 'update')
        self.assertEqual(update_ev['user'], 'admin@test.com')
        self.assertEqual(update_ev['source'], 'manual_test')
        self.assertEqual(update_ev['changes']['amount'], {'old': 100.0, 'new': 150.0})

        res_feed = HANDLERS['audit_log'](self.admin, target='transaction')
        self._assert_json_safe(res_feed)
        self.assertGreaterEqual(res_feed['shown'], 2)

        with self.assertRaises(ValidationError):
            HANDLERS['audit_log'](self.admin, target_id=tx.pk)

    def test_compare_months(self):
        Transaction.objects.create(
            company=self.company, subgroup=self.sub_rev, contact=self.contact,
            date=dt.date(2025, 11, 10), amount=Decimal('1000.00'), type=TransactionType.INFLOW,
        )
        Transaction.objects.create(
            company=self.company, subgroup=self.sub_rev, contact=self.contact,
            date=dt.date(2026, 11, 10), amount=Decimal('1500.00'), type=TransactionType.INFLOW,
        )

        res = HANDLERS['compare_months'](self.admin, year=2026, month=11)
        self._assert_json_safe(res)
        self.assertEqual(res['period'], '2026-11')
        self.assertEqual(res['compare_period'], '2025-11')
        self.assertEqual(res['link'], '/reports/dre?year=2026')
        rev = next(line for line in res['lines'] if line['key'] == 'group:operating_revenue')
        self.assertEqual(rev['current'], '1500.00')
        self.assertEqual(rev['previous'], '1000.00')
        self.assertEqual(rev['diff'], '500.00')
        self.assertEqual(rev['diff_percent'], '50.00')

    def test_investments_summary(self):
        inv = investments.create_investment_service(
            user=self.admin, company_id=self.company.pk, holder=Holder.COMPANY,
            institution='C6 Bank', kind=InvestmentKind.CDB, description='Liquidez diária',
        )
        investments.create_movement_service(
            user=self.admin, investment_id=inv.pk, date=self.today - dt.timedelta(days=10),
            kind=MovementKind.APPLICATION, amount=Decimal('1000.00'),
        )
        investments.create_movement_service(
            user=self.admin, investment_id=inv.pk, date=self.today,
            kind=MovementKind.BALANCE, amount=Decimal('1050.00'),
        )

        res = HANDLERS['investments_summary'](self.admin, holder=Holder.COMPANY)
        self._assert_json_safe(res)
        self.assertEqual(res['total_count'], 1)
        self.assertEqual(res['totals']['applied'], '1000.00')
        self.assertEqual(res['totals']['balance'], '1050.00')
        self.assertEqual(res['totals']['yield_amount'], '50.00')
        self.assertEqual(res['by_company_holder'][0]['company'], 'Enriquecedor')
        self.assertEqual(res['by_company_holder'][0]['yield_amount'], '50.00')
        self.assertEqual(res['link'], '/investments')
