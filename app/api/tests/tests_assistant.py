import json
from types import SimpleNamespace as NS
from unittest.mock import patch

from django.test import TestCase, override_settings
from ninja_jwt.tokens import AccessToken

from apps.assistant.models import Conversation
from apps.finance.models import Contact
from apps.users.models import Role, User


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


def reply(stop, *blocks):
    usage = NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return NS(stop_reason=stop, content=list(blocks), usage=usage,
              to_dict=lambda: {'content': [vars(b) for b in blocks]})


class FakeClient:
    def __init__(self, responses):
        self.sent, self.responses = [], list(responses)
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **kwargs):
        self.sent.append(json.loads(json.dumps(kwargs['messages'], default=str)))
        return self.responses.pop(0)


@override_settings(ANTHROPIC_API_KEY='k')
class AssistantTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.contact = Contact.objects.create(name='New Marketing', kind='customer')

    def ask(self, body, user=None):
        return self.client.post('/api/assistant', data=body, content_type='application/json', headers=auth_for(user or self.admin))

    def test_tool_round_then_answer_and_follow_up_keeps_history(self):
        fake = FakeClient([
            reply('tool_use', NS(type='tool_use', id='tu_1', name='search_customers', input={'text': 'new marketing'})),
            reply('end_turn', NS(type='text', text='Achei: [New Marketing](/registers/contacts/1)')),
            reply('end_turn', NS(type='text', text='De nada!')),
        ])
        with patch('apps.assistant.services._client', return_value=fake):
            r = self.ask({'message': 'cadê a New Marketing?', 'page': '/dunning'})
            self.assertEqual(r.status_code, 200, r.content)
            self.assertIn('New Marketing', r.json()['reply'])
            tool_result = fake.sent[1][-1]['content'][0]
            self.assertEqual(tool_result['tool_use_id'], 'tu_1')
            self.assertIn(f'/registers/contacts/{self.contact.pk}', tool_result['content'])
            self.assertIn('Tela atual do usuário: /dunning', fake.sent[0][0]['content'])
            r = self.ask({'message': 'obrigado', 'conversation_id': r.json()['conversation_id']})
        self.assertEqual(len(fake.sent[2]), 5)  # question, tool call, tool result, answer, new question: replayed as is
        conv = Conversation.objects.get()
        self.assertEqual((conv.title, conv.output_tokens), ('cadê a New Marketing?', 60))

    def test_admin_only_and_needs_the_key(self):
        member = User.objects.create_user(email='m@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.assertEqual(self.ask({'message': 'oi'}, user=member).status_code, 403)
        with override_settings(ANTHROPIC_API_KEY=''):
            r = self.ask({'message': 'oi'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('ANTHROPIC_API_KEY', r.content.decode())


class AssistantToolsTests(TestCase):
    def test_every_tool_runs_on_real_data(self):
        import datetime as dt
        from decimal import Decimal

        from apps.assistant.services import _run_tool
        from apps.companies.models import Company
        from apps.finance import services as finance
        from apps.finance.models import Group, Transaction
        from apps.sales import services as sales
        admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        company = Company.objects.create(name='A', cnpj='81585365000127')
        contact = Contact.objects.create(name='Souto Digital', kind='customer')
        sub = finance.create_subgroup_service(name='Assessorias', group=Group.OPERATING_REVENUE)
        Transaction.objects.create(company=company, subgroup=sub, contact=contact, date=dt.date(2026, 11, 27),
                                   amount=Decimal('2600'), type='inflow')
        sales.create_sale_service(user=admin, company_id=company.pk, date=dt.date(2026, 11, 1), amount=Decimal('3000'),
                                  contact_id=contact.pk)
        calls = {'search_customers': {'text': 'souto'}, 'list_transactions': {'contact_id': contact.pk, 'status': ['planned']},
                 'month_summary': {'year': 2026, 'month': 11}, 'dunning_cards': {'only_open': True},
                 'customer_sales': {'contact_id': contact.pk}}
        for name, args in calls.items():
            content, is_error = _run_tool(admin, name, args)
            self.assertFalse(is_error, (name, content))
        self.assertIn('2600.00', _run_tool(admin, 'list_transactions', {'contact_id': contact.pk})[0])
        self.assertIn('2600.00', _run_tool(admin, 'month_summary', {'year': 2026, 'month': 11})[0])
        self.assertTrue(_run_tool(admin, 'month_summary', {'year': 2026})[1])  # missing argument: error for the model
