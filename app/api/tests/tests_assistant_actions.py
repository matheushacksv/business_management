import datetime as dt
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.utils import timezone
from ninja_jwt.tokens import AccessToken

from api.tests.tests_asaas import FakeAsaas
from api.tests.tests_bling import ADDRESS, FakeBling
from apps.assistant import actions
from apps.assistant.models import Action, Conversation
from apps.companies.models import Company
from apps.dunning.models import Activity, ActivityEvent, Card, Stage
from apps.finance import services as finance
from apps.finance.models import Contact, ContactEvent, Group, Invoice, InvoiceEvent, InvoiceKind, Transaction, TransactionEvent, TransactionStatus
from apps.finance.services import INVOICE_ISSUE_REQUIRES_REALIZED
from apps.integrations.models import AsaasConfig, BlingConfig
from apps.sales import services as sales
from apps.users.models import Role, User


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


def sources(event_model) -> set:
    return {e.pgh_context.metadata.get('source') for e in event_model.objects.filter(pgh_context__isnull=False)}


class AssistantActionTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.account = finance.create_account_service(user=self.admin, company_id=self.company.pk, name='Banco')
        self.subgroup = finance.create_subgroup_service(name='Assessorias', group=Group.OPERATING_REVENUE)
        self.contact = Contact.objects.create(name='Fulano', kind='customer', document='12345678000190', email='f@x.com',
                                              postal_code='90000000', address_number='10', address_district='Centro')
        self.tx = finance.create_transaction_service(
            user=self.admin, company_id=self.company.pk, subgroup_id=self.subgroup.pk, contact_id=self.contact.pk,
            date=self.today + dt.timedelta(days=9), amount=Decimal('1500'), type='inflow', reference='Parcela 3/12')
        self.conv = Conversation.objects.create(user=self.admin)

    def propose(self, name, **args):
        return actions.propose(user=self.admin, conversation=self.conv, tool_use_id='tu_1', name=name, args=args)

    def confirm(self, action_id, user=None):
        return self.client.post(f'/api/assistant/actions/{action_id}/confirm', headers=auth_for(user or self.admin))

    def test_definitions_are_proposals(self):
        self.assertTrue(all(actions.is_proposal(d['name']) for d in actions.DEFINITIONS))
        self.assertEqual({d['name'].removeprefix('propose_') for d in actions.DEFINITIONS}, set(actions.KINDS))
        self.assertFalse(actions.is_proposal('search_customers'))

    def test_settle_proposed_then_confirmed_once(self):
        paid = self.today - dt.timedelta(days=1)
        p = self.propose('propose_settle_transaction', transaction_id=self.tx.pk, paid_on=paid.isoformat(),
                         account_id=self.account.pk)
        self.assertEqual((p['status'], p['title'], p['link']), ('pending', 'Dar baixa', f'/transactions?transaction={self.tx.pk}'))
        self.assertIn('Cliente: Fulano', p['lines'])
        self.assertIn('Valor: R$ 1.500,00', p['lines'])
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.status, 'planned')  # proposing changes nothing
        r = self.confirm(p['id'])
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['status'], 'confirmed')
        self.tx.refresh_from_db()
        self.assertEqual((self.tx.status, self.tx.date, self.tx.account_id), ('realized', paid, self.account.pk))
        self.assertIn('assistant', sources(TransactionEvent))
        events = TransactionEvent.objects.count()
        r = self.confirm(p['id'])  # double click: nothing runs again
        self.assertEqual(r.json()['status'], 'confirmed')
        self.assertEqual(TransactionEvent.objects.count(), events)

    def test_partial_settle_splits_like_the_drawer(self):
        p = self.propose('propose_settle_transaction', transaction_id=self.tx.pk, amount='500')
        self.assertTrue(any('R$ 1.000,00 continua em aberto' in line for line in p['lines']))
        actions.confirm_action_service(user=self.admin, action_id=p['id'])
        rows = sorted(Transaction.objects.values_list('amount', 'status'))
        self.assertEqual(rows, [(Decimal('500'), 'realized'), (Decimal('1000'), 'planned')])

    def test_settle_rejects_bad_args(self):
        with self.assertRaises(LookupError):
            self.propose('propose_settle_transaction', transaction_id=999999)
        with self.assertRaises(ValueError):
            self.propose('propose_settle_transaction', transaction_id=self.tx.pk, paid_on='31/12/2026')
        with self.assertRaises(ValidationError):
            self.propose('propose_settle_transaction', transaction_id=self.tx.pk, paid_on=(self.today + dt.timedelta(days=1)).isoformat())
        with self.assertRaises(ValueError):
            self.propose('propose_settle_transaction')
        with self.assertRaises(LookupError):
            self.propose('propose_delete_everything', transaction_id=self.tx.pk)
        Transaction.objects.filter(pk=self.tx.pk).update(status='realized')
        with self.assertRaises(ValidationError):
            self.propose('propose_settle_transaction', transaction_id=self.tx.pk)
        self.assertFalse(Action.objects.exists())

    def test_confirm_fails_when_data_changed_since_proposal(self):
        p = self.propose('propose_change_due_date', transaction_id=self.tx.pk, new_date='2027-01-15')
        Transaction.objects.filter(pk=self.tx.pk).update(status='realized')
        action = actions.confirm_action_service(user=self.admin, action_id=p['id'])
        self.assertEqual(action.status, 'failed')
        self.assertIn('realizado', action.result)
        self.assertIsNotNone(action.resolved_at)

    def test_change_due_date_and_cancel(self):
        p = self.propose('propose_change_due_date', transaction_id=self.tx.pk, new_date='2027-01-15')
        self.assertIn('Novo vencimento: 15/01/2027', p['lines'])
        r = self.client.post(f'/api/assistant/actions/{p["id"]}/cancel', headers=auth_for(self.admin))
        self.assertEqual(r.json()['status'], 'cancelled')
        self.assertEqual(self.confirm(p['id']).json()['status'], 'cancelled')  # cancelled stays cancelled
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.date, self.today + dt.timedelta(days=9))
        p = self.propose('propose_change_due_date', transaction_id=self.tx.pk, new_date='2027-01-15')
        self.assertEqual(self.confirm(p['id']).json()['status'], 'confirmed')
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.date, dt.date(2027, 1, 15))
        self.assertIn('assistant', sources(TransactionEvent))

    def test_dunning_activity(self):
        card = Card.objects.create(company=self.company, contact=self.contact, stage=Stage.objects.first(), overdue_since=self.today)
        with self.assertRaises(ValidationError):
            self.propose('propose_dunning_activity', card_id=card.pk, title='  ', due_date='2026-12-10')
        p = self.propose('propose_dunning_activity', card_id=card.pk, title='Ligar para o cliente', due_date='2026-12-10',
                         notes='Prometeu pagar')
        self.assertEqual(p['link'], f'/dunning?card={card.pk}')
        self.assertFalse(Activity.objects.exists())
        self.assertEqual(self.confirm(p['id']).json()['status'], 'confirmed')
        a = Activity.objects.get()
        self.assertEqual((a.title, a.due_date, a.notes, a.kind), ('Ligar para o cliente', dt.date(2026, 12, 10), 'Prometeu pagar', 'task'))
        self.assertIn('assistant', sources(ActivityEvent))

    def test_contact_note_appends(self):
        Contact.objects.filter(pk=self.contact.pk).update(notes='Antiga')
        p = self.propose('propose_contact_note', contact_id=self.contact.pk, text='Pediu boleto novo')
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.notes, 'Antiga')
        self.assertEqual(self.confirm(p['id']).json()['status'], 'confirmed')
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.notes, f'Antiga\n\n{self.today:%d/%m/%Y}: Pediu boleto novo')
        self.assertIn('assistant', sources(ContactEvent))

    def test_asaas_charge(self):
        with self.assertRaises(ValidationError):  # company without Asaas
            self.propose('propose_asaas_charge', transaction_id=self.tx.pk)
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='tok', sandbox=True)
        fake = FakeAsaas(self.company.cnpj)
        with patch('apps.integrations.asaas.request', fake):
            p = self.propose('propose_asaas_charge', transaction_id=self.tx.pk)
            self.assertFalse(fake.made('POST', '/payments'))
            r = self.confirm(p['id']).json()
        self.assertEqual(r['status'], 'confirmed')
        self.assertTrue(r['result'].startswith('https://www.asaas.com/i/'))
        self.tx.refresh_from_db()
        self.assertTrue(self.tx.asaas_id)
        self.assertEqual(fake.made('POST', '/payments')[0][2]['dueDate'], self.today.isoformat())
        with self.assertRaises(ValidationError):  # already charged
            self.propose('propose_asaas_charge', transaction_id=self.tx.pk)

    def test_only_owner_admin_resolves(self):
        p = self.propose('propose_change_due_date', transaction_id=self.tx.pk, new_date='2027-01-15')
        other = User.objects.create_superuser(email='other@test.com', password='Str@ngPassw8rd2026')
        member = User.objects.create_user(email='m@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.assertEqual(self.confirm(p['id'], other).status_code, 403)
        self.assertEqual(self.confirm(p['id'], member).status_code, 403)
        with self.assertRaises(PermissionDenied):
            actions.propose(user=member, conversation=self.conv, tool_use_id='tu', name='propose_change_due_date',
                            args={'transaction_id': self.tx.pk, 'new_date': '2027-01-15'})
        self.assertEqual(Action.objects.get(pk=p['id']).status, 'pending')

    def test_resolved_note_reports_once(self):
        a = self.propose('propose_change_due_date', transaction_id=self.tx.pk, new_date='2027-01-15')
        b = self.propose('propose_contact_note', contact_id=self.contact.pk, text='Oi')
        c = self.propose('propose_settle_transaction', transaction_id=self.tx.pk)
        self.assertEqual(actions.resolved_note(self.conv), '')
        actions.confirm_action_service(user=self.admin, action_id=a['id'])
        actions.cancel_action_service(user=self.admin, action_id=b['id'])
        note = actions.resolved_note(self.conv)
        self.assertEqual(note, f'[Ações resolvidas pelo usuário: #{a["id"]} Mudar vencimento — confirmada '
                               f'(Vencimento alterado para 15/01/2027); #{b["id"]} Nota no cliente — cancelada]')
        self.assertEqual(actions.resolved_note(self.conv), '')
        self.assertFalse(Action.objects.get(pk=c['id']).reported)


class IssueInvoicesActionTests(TestCase):
    """propose_issue_invoices: product NF-e via Bling, NFS-e via Asaas (linked to the charge or standalone)."""

    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        subgroup = finance.create_subgroup_service(name='Assessorias', group=Group.OPERATING_REVENUE)
        self.contact = Contact.objects.create(name='Fulano', kind='customer', document='12345678000190', state_registration='1234567890',
                                              email='f@x.com', postal_code='90000000', address_number='10', address_district='Centro')
        plan = sales.create_plan_service(name='Starter', nfe_skus=['AP01', 'AP02'])
        sale = sales.create_sale_service(user=self.admin, company_id=self.company.pk, date=dt.date(2026, 11, 1),
                                         amount=Decimal('3000'), contact_id=self.contact.pk, plan_id=plan.pk)
        sales.generate_receivables_service(user=self.admin, sale_id=sale.pk, subgroup_id=subgroup.pk,
                                           first_date=dt.date(2026, 12, 10), installments=2)
        self.charged, self.cash = Transaction.objects.filter(sale=sale).order_by('date')
        Transaction.objects.filter(pk__in=[self.charged.pk, self.cash.pk]).update(status=TransactionStatus.REALIZED)
        self.charged.refresh_from_db()
        self.cash.refresh_from_db()
        Transaction.objects.filter(pk=self.charged.pk).update(asaas_id='pay_9')
        self.nfse_charged = Invoice.objects.get_or_create(transaction=self.charged, kind=InvoiceKind.SERVICE)[0]
        self.nfse_cash = Invoice.objects.get_or_create(transaction=self.cash, kind=InvoiceKind.SERVICE)[0]
        self.nfe = Invoice.objects.get_or_create(transaction=self.charged, kind=InvoiceKind.PRODUCT)[0]
        expense = finance.create_transaction_service(
            user=self.admin, company_id=self.company.pk, subgroup_id=subgroup.pk, contact_id=self.contact.pk,
            date=dt.date(2026, 12, 5), amount=Decimal('100'), type='outflow')
        self.to_receive = Invoice.objects.get_or_create(transaction=expense, kind=InvoiceKind.SERVICE)[0]
        AsaasConfig.objects.create(company=self.company, api_key='k', webhook_token='tok', service_name='Consultoria')
        BlingConfig.objects.create(company=self.company, client_id='cid', client_secret='s', nature_id=7, access_token='at',
                                   refresh_token='rt', expires_at=timezone.now() + dt.timedelta(hours=6))
        self.conv = Conversation.objects.create(user=self.admin)
        self.asaas, self.bling, self.refuse = FakeAsaas(self.company.cnpj), FakeBling(), set()

        def asaas_request(config, method, path, body=None, **query):
            if path == '/payments/pay_9':
                return {'id': 'pay_9', 'value': 1500.0, 'customer': 'cus_9'}
            if method == 'POST' and path == '/invoices' and self.refuse & set(body):
                raise ValidationError('Asaas: Município não habilitado')
            return self.asaas(config, method, path, body, **query)

        for target, value in (('apps.integrations.asaas.request', asaas_request), ('apps.integrations.bling.request', self.bling),
                              ('apps.integrations.bling._address', lambda c: ADDRESS),
                              ('apps.integrations.bling.attach_files', lambda *a: [])):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def propose(self, *invoices, user=None):
        return actions.propose(user=user or self.admin, conversation=self.conv, tool_use_id='tu_1',
                               name='propose_issue_invoices', args={'invoice_ids': [i.pk for i in invoices]})

    def test_propose_lists_and_changes_nothing(self):
        p = self.propose(self.nfse_charged, self.nfse_cash, self.nfe, self.to_receive)
        self.assertEqual((p['title'], p['link']),
                         ('Emitir 3 nota(s)', '/invoices?direction=issue&reason=missing_invoice&transaction_status=realized'))
        self.assertEqual(p['lines'][0], 'NF de Serviço · Fulano · R$ 100,00 · parcela única — não será emitida: '
                                        'NF a receber do fornecedor, não a emitir')
        self.assertIn('NF de Produto · Fulano · R$ 1.500,00 · parcela 1/2', p['lines'])
        self.assertEqual(p['lines'][-1], 'Total: R$ 4.500,00 em 3 nota(s)')
        self.assertFalse(self.asaas.calls or self.bling.calls)
        self.assertFalse(Invoice.objects.exclude(asaas_id='', bling_id='').exists())

    def test_confirm_issues_product_and_service_with_and_without_charge(self):
        p = self.propose(self.nfse_charged, self.nfse_cash, self.nfe)
        r = actions.confirm_action_service(user=self.admin, action_id=p['id'])
        self.assertEqual((r.status, r.result), ('confirmed', '3 enviada(s) para emissão'))
        self.nfe.refresh_from_db()
        self.assertEqual((self.nfe.bling_id, self.nfe.done, self.nfe.number), ('99', True, '000123'))
        linked, standalone = (c[2] for c in self.asaas.made('POST', '/invoices'))
        self.assertEqual((linked['payment'], linked['value']), ('pay_9', 750.0))  # 50% of the charge
        self.assertNotIn('customer', linked)
        self.assertNotIn('payment', standalone)
        self.assertEqual(standalone['externalReference'], f'nfse-tx-{self.cash.pk}')
        self.assertTrue(standalone['customer'].startswith('cus_'))
        self.assertEqual(standalone['effectiveDate'], timezone.localdate().isoformat())
        self.nfse_charged.refresh_from_db()
        self.nfse_cash.refresh_from_db()
        self.assertTrue(self.nfse_charged.asaas_id and self.nfse_cash.asaas_id)
        self.assertFalse(self.nfse_cash.done)  # authorized only by the webhook
        with self.assertRaisesRegex(ValidationError, 'NF já enviada para emissão'):  # nothing issued twice
            self.propose(self.nfse_cash)

    def test_one_failure_keeps_the_others_and_all_failing_fails(self):
        self.refuse = {'customer'}  # the standalone NFS-e is refused by Asaas
        p = self.propose(self.nfse_charged, self.nfse_cash)
        r = actions.confirm_action_service(user=self.admin, action_id=p['id'])
        self.assertEqual((r.status, r.result),
                         ('confirmed', '1 enviada(s) para emissão; 1 com erro: Fulano: Asaas: Município não habilitado'))
        self.nfse_charged.refresh_from_db()
        self.assertTrue(self.nfse_charged.asaas_id)
        self.assertIn('assistant', sources(InvoiceEvent))  # (with a Bling NF-e in the same run, its 'bling' context wins)
        p = self.propose(self.nfse_cash)
        r = actions.confirm_action_service(user=self.admin, action_id=p['id'])
        self.assertEqual(r.status, 'failed')
        self.assertIn(f'#{p["id"]} Emitir 1 nota(s) — falhou (0 enviada(s) para emissão; 1 com erro: Fulano: '
                      'Asaas: Município não habilitado)', actions.resolved_note(self.conv))

    def test_only_planned_invoices_cannot_be_proposed(self):
        Transaction.objects.filter(pk=self.charged.pk).update(status=TransactionStatus.PLANNED)

        with self.assertRaisesRegex(ValidationError, 'Realizado'):
            self.propose(self.nfse_charged, self.nfe)

        self.assertFalse(self.asaas.calls or self.bling.calls)
        self.assertFalse(Action.objects.exists())

    def test_confirm_rechecks_realized_status_before_sending(self):
        proposal = self.propose(self.nfse_cash)
        Transaction.objects.filter(pk=self.cash.pk).update(status=TransactionStatus.PLANNED)

        result = actions.confirm_action_service(user=self.admin, action_id=proposal['id'])

        self.assertEqual(result.status, 'failed')
        self.assertIn(INVOICE_ISSUE_REQUIRES_REALIZED, result.result)
        self.assertFalse(self.asaas.made('GET', '/invoices'))
        self.assertFalse(self.asaas.made('POST', '/invoices'))

    def test_refuses_done_sent_and_to_receive(self):
        Invoice.objects.filter(pk=self.nfse_charged.pk).update(done=True, issue_date=dt.date(2026, 11, 30))
        Invoice.objects.filter(pk=self.nfe.pk).update(bling_id='77')
        with self.assertRaisesRegex(ValidationError, 'NF já emitida.*NF já enviada para emissão.*NF a receber do fornecedor'):
            self.propose(self.nfse_charged, self.nfe, self.to_receive)
        member = User.objects.create_user(email='m@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        with self.assertRaises(PermissionDenied):
            self.propose(self.nfse_cash, user=member)
        self.assertFalse(Action.objects.exists())
