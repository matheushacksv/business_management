import json
from types import SimpleNamespace as NS
from unittest.mock import patch

import anthropic
import httpx2
from django.test import TestCase, override_settings
from ninja_jwt.tokens import AccessToken

from apps.assistant.models import Action, Conversation
from apps.finance.models import Contact
from apps.users.models import Role, User


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


def reply(stop, *blocks):
    usage = NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return NS(stop_reason=stop, content=list(blocks), usage=usage,
              to_dict=lambda: {'content': [vars(b) for b in blocks]})


class FakeStream:
    """What client.beta.messages.stream gives: block starts and text deltas, then the final message."""

    def __init__(self, response):
        self.response = response

    def __enter__(self):
        if isinstance(self.response, Exception):
            raise self.response
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for b in self.response.content:
            yield NS(type='content_block_start', content_block=NS(type=b.type))
            if b.type == 'text':
                yield NS(type='text', text=b.text)

    def get_final_message(self):
        return self.response


class FakeClient:
    def __init__(self, responses):
        self.sent, self.responses = [], list(responses)
        self.beta = NS(messages=NS(stream=self.stream))

    def stream(self, **kwargs):
        self.sent.append(json.loads(json.dumps(kwargs['messages'], default=str)))
        self.tools = [t['name'] for t in kwargs['tools']]
        return FakeStream(self.responses.pop(0))


def events(response):
    body = b''.join(response.streaming_content).decode()
    return [json.loads(chunk.removeprefix('data: ')) for chunk in body.split('\n\n') if chunk]


@override_settings(ANTHROPIC_API_KEY='k')
class AssistantTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.contact = Contact.objects.create(name='New Marketing', kind='customer')

    def ask(self, body, user=None):
        return self.client.post('/api/assistant/stream', data=body, content_type='application/json',
                                headers=auth_for(user or self.admin))

    def get(self, path, user=None):
        return self.client.get(f'/api/assistant/{path}', headers=auth_for(user or self.admin))

    def test_streams_tool_status_then_answer_and_follow_up_keeps_history(self):
        fake = FakeClient([
            reply('tool_use', NS(type='text', text='Vou procurar.'),
                  NS(type='tool_use', id='tu_1', name='search_customers', input={'text': 'new marketing'})),
            reply('end_turn', NS(type='text', text='Achei: [New Marketing](/registers/contacts/1)')),
            reply('end_turn', NS(type='text', text='De nada!')),
        ])
        with patch('apps.assistant.services._client', return_value=fake):
            r = self.ask({'message': 'cadê a New Marketing?', 'page': '/dunning',
                          'selection': {'kind': 'transactions', 'ids': [7, 9]}})
            self.assertEqual((r.status_code, r['Content-Type'], r['X-Accel-Buffering']), (200, 'text/event-stream', 'no'))
            got = events(r)
            self.assertEqual([e['type'] for e in got], ['delta', 'status', 'delta', 'delta', 'done'])
            self.assertEqual(''.join(e['text'] for e in got if e['type'] == 'delta'),
                             'Vou procurar.\n\nAchei: [New Marketing](/registers/contacts/1)')
            self.assertEqual(got[1]['text'][-1], '…')
            context, question = fake.sent[0][0]['content']
            self.assertIn('Tela atual do usuário: /dunning', context['text'])
            self.assertIn('Linhas selecionadas na tela: lançamentos #7, #9', context['text'])
            self.assertEqual(question['text'], 'cadê a New Marketing?')
            tool_result = fake.sent[1][-1]['content'][0]
            self.assertEqual(tool_result['tool_use_id'], 'tu_1')
            self.assertIn(f'/registers/contacts/{self.contact.pk}', tool_result['content'])
            self.assertIn('propose_contact_note', fake.tools)
            events(self.ask({'message': 'obrigado', 'conversation_id': got[-1]['conversation_id']}))
        self.assertEqual(len(fake.sent[2]), 5)  # question, tool call, tool result, answer, new question: replayed as is
        conv = Conversation.objects.get()
        self.assertEqual((conv.title, conv.output_tokens), ('cadê a New Marketing?', 60))

    def test_proposal_becomes_an_action_card_and_its_outcome_reaches_the_next_turn(self):
        fake = FakeClient([
            reply('tool_use', NS(type='tool_use', id='tu_1', name='propose_contact_note',
                                 input={'contact_id': self.contact.pk, 'text': 'Ligar amanhã'})),
            reply('end_turn', NS(type='text', text='Confirme no card.')),
            reply('end_turn', NS(type='text', text='Pronto.')),
        ])
        with patch('apps.assistant.services._client', return_value=fake):
            got = events(self.ask({'message': 'anota na ficha: ligar amanhã'}))
            self.assertEqual([e['type'] for e in got], ['status', 'action', 'delta', 'done'])
            action = Action.objects.get()
            self.assertEqual((got[0]['text'], got[1]['action']['id'], got[1]['action']['status']),
                             ('Preparando ação…', action.pk, 'pending'))
            self.assertIn(f'Proposta #{action.pk}', fake.sent[1][-1]['content'][0]['content'])
            action.status, action.result = 'cancelled', ''
            action.save()
            events(self.ask({'message': 'e aí?', 'conversation_id': got[-1]['conversation_id']}))
        self.assertIn('[Ações resolvidas pelo usuário:', fake.sent[2][-1]['content'][0]['text'])
        msgs = self.get(f'conversations/{got[-1]["conversation_id"]}').json()['messages']
        self.assertEqual([(m['role'], m['text']) for m in msgs], [
            ('user', 'anota na ficha: ligar amanhã'), ('assistant', 'Confirme no card.'),
            ('user', 'e aí?'), ('assistant', 'Pronto.')])
        self.assertEqual([a['status'] for a in msgs[1]['actions']], ['cancelled'])

    def test_bad_proposal_args_go_back_to_the_model_as_error(self):
        fake = FakeClient([
            reply('tool_use', NS(type='tool_use', id='tu_1', name='propose_contact_note', input={'contact_id': 999999})),
            reply('end_turn', NS(type='text', text='Não achei.')),
        ])
        with patch('apps.assistant.services._client', return_value=fake):
            got = events(self.ask({'message': 'anota'}))
        self.assertNotIn('action', [e['type'] for e in got])
        self.assertTrue(fake.sent[1][-1]['content'][0]['is_error'])

    def test_error_mid_stream_still_saves_the_conversation(self):
        fake = FakeClient([
            reply('tool_use', NS(type='tool_use', id='tu_1', name='search_customers', input={'text': 'x'})),
            anthropic.APIConnectionError(request=httpx2.Request('POST', 'https://api.anthropic.com')),
        ])
        with patch('apps.assistant.services._client', return_value=fake):
            got = events(self.ask({'message': 'cadê?'}))
        conv = Conversation.objects.get()
        self.assertEqual(got[-1], {'type': 'error', 'message': 'Assistente indisponível: sem conexão com a Anthropic',
                                   'conversation_id': conv.pk})
        self.assertEqual([m['role'] for m in conv.messages], ['user', 'assistant', 'user'])  # call and its result kept

    def test_fallback_resets_the_text_and_history_rebuilds_old_and_new_turns(self):
        conv = Conversation.objects.create(user=self.admin, title='antiga', messages=[
            {'role': 'user', 'content': '[Hoje: 01/11/2026 (Sunday). Tela atual do usuário: /]\n\nquanto entrou?'},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Vejo.'},
                                              {'type': 'tool_use', 'id': 'tu_0', 'name': 'month_summary', 'input': {}}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'tu_0', 'content': '{}'}]},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': 'R$ 10,00.'}]},
        ])
        fake = FakeClient([reply('end_turn', NS(type='text', text='rascunho'), NS(type='fallback'),
                                 NS(type='text', text='final'))])
        with patch('apps.assistant.services._client', return_value=fake):
            got = events(self.ask({'message': 'e hoje?', 'conversation_id': conv.pk}))
        self.assertEqual([(e['type'], e.get('text')) for e in got[:-1]],
                         [('delta', 'rascunho'), ('reset', ''), ('delta', 'final')])
        msgs = self.get(f'conversations/{conv.pk}').json()['messages']
        self.assertEqual([(m['id'], m['role'], m['text']) for m in msgs], [
            ('0', 'user', 'quanto entrou?'), ('1', 'assistant', 'Vejo.\n\nR$ 10,00.'),
            ('2', 'user', 'e hoje?'), ('3', 'assistant', 'final')])

    def test_list_delete_and_usage(self):
        mine = Conversation.objects.create(user=self.admin, title='a', input_tokens=1000, output_tokens=50)
        other = User.objects.create_superuser(email='b@test.com', password='Str@ngPassw8rd2026')
        Conversation.objects.create(user=other, title='b', input_tokens=500, output_tokens=5)
        self.assertEqual([c['title'] for c in self.get('conversations').json()], ['a'])
        usage = self.get('usage').json()
        self.assertEqual(len(usage), 1)
        self.assertEqual({k: usage[0][k] for k in ('conversations', 'input_tokens', 'output_tokens')},
                         {'conversations': 2, 'input_tokens': 1500, 'output_tokens': 55})
        self.assertRegex(usage[0]['month'], r'^\d{4}-\d{2}$')
        r = self.client.delete(f'/api/assistant/conversations/{mine.pk}', headers=auth_for(self.admin))
        self.assertEqual(r.status_code, 204)
        self.assertEqual(self.get(f'conversations/{mine.pk}').status_code, 404)

    def test_admin_only_and_needs_the_key(self):
        member = User.objects.create_user(email='m@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.assertEqual(self.ask({'message': 'oi'}, user=member).status_code, 403)
        for path in ('conversations', 'usage'):
            self.assertEqual(self.get(path, user=member).status_code, 403)
        with override_settings(ANTHROPIC_API_KEY=''):
            r = self.ask({'message': 'oi'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('ANTHROPIC_API_KEY', r.content.decode())
        self.assertEqual(self.ask({'message': 'oi', 'selection': {'kind': 'transactions', 'ids': list(range(201))}}).status_code, 422)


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
