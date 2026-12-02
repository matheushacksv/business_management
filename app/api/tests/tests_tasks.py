import datetime as dt

from django.test import TestCase
from ninja_jwt.tokens import AccessToken

from apps.assistant import actions, tools
from apps.assistant.models import Conversation
from apps.tasks.models import ChecklistItem, Sector, Task, TaskEvent
from apps.users.models import Role, User


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


class TaskTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.auth = auth_for(self.admin)
        self.fin = Sector.objects.get(name='Financeiro')  # seeded by migration 0002

    def api(self, method, url, data=None, user=None):
        return getattr(self.client, method)(f'/api{url}', data=data, content_type='application/json',
                                            headers=auth_for(user) if user else self.auth)

    def create(self, **data):
        r = self.api('post', '/task', {'title': 'Tarefa', **data})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def test_seeded_sectors_and_inline_create(self):
        r = self.api('get', '/task-sector')
        self.assertEqual([s['name'] for s in r.json()], ['Adm', 'Financeiro', 'Mkt', 'RH'])
        r = self.api('post', '/task-sector', {'name': ' Comercial '})
        self.assertEqual((r.status_code, r.json()['name']), (201, 'Comercial'))
        again = self.api('post', '/task-sector', {'name': 'mkt'})  # same name in another case: the existing one
        self.assertEqual(again.json()['name'], 'Mkt')
        self.assertEqual(Sector.objects.count(), 5)

    def test_crud_and_history(self):
        t = self.create(title='Renovar alvará', description='Prefeitura', priority='high', sector_id=self.fin.pk,
                        due_date='2026-12-10', checklist=['Separar documentos', 'Pagar taxa'])
        self.assertEqual((t['priority'], t['sector']['name'], t['created_by_name']), ('high', 'Financeiro', 'admin@test.com'))
        self.assertEqual([i['text'] for i in t['checklist']], ['Separar documentos', 'Pagar taxa'])
        self.assertEqual((t['checklist_total'], t['checklist_done']), (2, 0))
        r = self.api('patch', f'/task/{t["id"]}', {'title': 'Renovar alvará 2027', 'sector_id': None, 'due_date': None})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['title'], r.json()['sector'], r.json()['due_date']), ('Renovar alvará 2027', None, None))
        self.assertEqual(self.api('get', f'/task/{t["id"]}').json()['description'], 'Prefeitura')
        self.assertTrue(TaskEvent.objects.filter(pgh_obj_id=t['id'], pgh_label='update').exists())
        self.assertEqual(self.api('delete', f'/task/{t["id"]}').status_code, 204)
        self.assertFalse(Task.objects.exists())
        self.assertFalse(ChecklistItem.objects.exists())
        self.assertEqual(self.api('get', f'/task/{t["id"]}').status_code, 404)

    def test_done_toggle_sets_done_at(self):
        t = self.create()
        r = self.api('patch', f'/task/{t["id"]}', {'done': True}).json()
        self.assertTrue(r['done'])
        self.assertIsNotNone(r['done_at'])
        r = self.api('patch', f'/task/{t["id"]}', {'done': False}).json()
        self.assertEqual((r['done'], r['done_at']), (False, None))

    def test_checklist(self):
        t = self.create()
        a = self.api('post', f'/task/{t["id"]}/checklist', {'text': 'Primeiro'}).json()
        b = self.api('post', f'/task/{t["id"]}/checklist', {'text': 'Segundo'}).json()
        self.assertEqual((a['order'], b['order']), (0, 1))
        r = self.api('patch', f'/task-checklist/{a["id"]}', {'done': True, 'text': 'Primeiro passo'})
        self.assertEqual((r.json()['done'], r.json()['text']), (True, 'Primeiro passo'))
        self.api('patch', f'/task-checklist/{b["id"]}', {'order': 0})
        self.api('patch', f'/task-checklist/{a["id"]}', {'order': 1})
        detail = self.api('get', f'/task/{t["id"]}').json()
        self.assertEqual([i['text'] for i in detail['checklist']], ['Segundo', 'Primeiro passo'])
        self.assertEqual((detail['checklist_total'], detail['checklist_done']), (2, 1))
        self.assertEqual(self.api('delete', f'/task-checklist/{b["id"]}').status_code, 204)
        self.assertEqual(self.api('get', f'/task/{t["id"]}').json()['checklist_total'], 1)
        self.assertEqual(self.api('post', f'/task/{t["id"]}/checklist', {'text': ''}).status_code, 422)

    def test_filters_and_ordering(self):
        low = self.create(title='Baixa', priority='low')
        med_late = self.create(title='Média sem prazo')
        med_soon = self.create(title='Média com prazo', due_date='2026-12-05', sector_id=self.fin.pk)
        high = self.create(title='Alta', priority='high', description='ligar contador')
        done = self.create(title='Feita', priority='high')
        self.api('patch', f'/task/{done["id"]}', {'done': True})

        def ids(query=''):
            return [t['id'] for t in self.api('get', f'/task{query}').json()]

        self.assertEqual(ids(), [high['id'], med_soon['id'], med_late['id'], low['id']])  # open by default
        self.api('patch', f'/task/{low["id"]}', {'done': True})
        self.assertEqual(ids('?status=done'), [low['id'], done['id']])  # most recently done first
        self.api('patch', f'/task/{low["id"]}', {'done': False})
        self.assertEqual(ids('?status=all'), [high['id'], med_soon['id'], med_late['id'], low['id'], done['id']])
        self.assertEqual(ids('?search=contador'), [high['id']])
        self.assertEqual(ids(f'?sector_id={self.fin.pk}'), [med_soon['id']])
        self.assertEqual(ids('?priority=high&priority=low'), [high['id'], low['id']])
        self.assertEqual(ids('?due_from=2026-12-01&due_to=2026-12-31'), [med_soon['id']])

    def test_permissions(self):
        accountant = User.objects.create_user(email='c@test.com', password='Str@ngPassw8rd2026', role=Role.ACCOUNTANT)
        self.assertEqual(self.api('get', '/task', user=accountant).status_code, 403)
        self.assertEqual(self.api('post', '/task', {'title': 'x'}, user=accountant).status_code, 403)
        manager = User.objects.create_user(email='m@test.com', password='Str@ngPassw8rd2026', role=Role.MANAGER)
        self.assertEqual(self.api('post', '/task', {'title': 'x'}, user=manager).status_code, 201)

    def test_assistant_tool_and_proposal(self):
        self.create(title='Pagar DAS', priority='high', sector_id=self.fin.pk)
        out = tools.tasks(self.admin, sector='financeiro')
        self.assertEqual([(t['title'], t['priority'], t['sector']) for t in out['tasks']], [('Pagar DAS', 'Alta', 'Financeiro')])
        self.assertIn('tasks', tools.LABELS)
        conv = Conversation.objects.create(user=self.admin)
        p = actions.propose(user=self.admin, conversation=conv, tool_use_id='tu_1', name='propose_create_task',
                            args={'title': 'Post do Instagram', 'priority': 'low', 'sector': 'mkt', 'due_date': '2026-12-20'})
        self.assertEqual((p['title'], p['link']), ('Nova tarefa', '/tasks'))
        self.assertIn('Setor: Mkt', p['lines'])
        self.assertEqual(Task.objects.count(), 1)  # proposing changes nothing
        r = self.client.post(f'/api/assistant/actions/{p["id"]}/confirm', headers=self.auth)
        self.assertEqual(r.json()['status'], 'confirmed', r.content)
        task = Task.objects.get(title='Post do Instagram')
        self.assertEqual((task.priority, task.sector.name, task.due_date, task.created_by),  # type:ignore
                         ('low', 'Mkt', dt.date(2026, 12, 20), self.admin))
