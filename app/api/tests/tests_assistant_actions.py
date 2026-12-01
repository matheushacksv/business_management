import datetime as dt
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.utils import timezone
from ninja_jwt.tokens import AccessToken

from api.tests.tests_asaas import FakeAsaas
from apps.assistant import actions
from apps.assistant.models import Action, Conversation
from apps.companies.models import Company
from apps.dunning.models import Activity, ActivityEvent, Card, Stage
from apps.finance import services as finance
from apps.finance.models import Contact, ContactEvent, Group, Transaction, TransactionEvent
from apps.integrations.models import AsaasConfig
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
