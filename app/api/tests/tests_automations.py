import base64
import json
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from django_tasks_db.models import DBTaskResult
from ninja_jwt.tokens import AccessToken
from PIL import Image

from api.tests.tests_integrations import DEAL
from apps.automations import services
from apps.automations.graph import validate_graph
from apps.automations.models import (
    Automation, AutomationEvent, AutomationRun, AutomationSticker, AutomationStickerEvent, RunStatus, Trigger,
)
from apps.automations.runner import run_automation
from apps.automations.triggers import fire_trigger
from apps.companies.models import Company
from apps.finance.models import Contact
from apps.integrations.models import PipedriveConfig, WhatsAppConfig, ZapSignConfig
from apps.notifications.models import Notification
from apps.sales.models import ContractSignature, Sale
from apps.sales.services import create_sale_service
from apps.tasks.models import Sector, Task, TaskEvent
from apps.users.models import Role, User


CUSTOM_AMOUNT = 'a' * 40
CUSTOM_OPTION = 'b' * 40
CUSTOM_DATE = 'c' * 40
MEMORY_STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def node(id_, type_, data, y=0):
    return {'id': id_, 'type': type_, 'position': {'x': 0, 'y': y}, 'data': data}


def action(id_, kind, y=0, **params):
    return node(id_, 'action', {'action': kind, 'params': params}, y)


def graph(*nodes, links=None, trigger=Trigger.SALE_CREATED):
    nodes = [node('start', 'trigger', {'trigger': trigger}), *nodes]
    if links is None:
        links = [(source['id'], target['id'], None) for source, target in zip(nodes, nodes[1:])]
    return {
        'nodes': nodes,
        'edges': [{'id': str(i), 'source': source, 'target': target, 'sourceHandle': handle}
                  for i, (source, target, handle) in enumerate(links)],
    }


def sticker_image(format='PNG'):
    stream = BytesIO()
    image = Image.new('RGB', (64, 32), 'red')
    if format == 'GIF':
        image.save(stream, format, save_all=True, append_images=[Image.new('RGB', image.size, 'blue')])
    else:
        image.save(stream, format)
    return SimpleUploadedFile(f'sticker.{format.lower()}', stream.getvalue())


class FakePipedrive:
    def __init__(self):
        self.calls = []
        self.failure = None

    def __call__(self, request, timeout):
        url = urlsplit(request.full_url)
        assert url.netloc == 'example.pipedrive.com'
        assert request.get_header('X-api-token') == 'automation-token'
        assert timeout == 30
        method, path = request.get_method(), url.path
        body = json.loads(request.data, parse_float=Decimal) if request.data else None
        self.calls.append((method, path, body))

        if self.failure is not None:
            raise self.failure
        next_cursor = None
        if path == '/api/v2/dealFields':
            if parse_qs(url.query).get('cursor') == ['next-page']:
                result = [{'field_code': CUSTOM_DATE, 'field_type': 'date', 'field_name': 'Data'}]
            else:
                result = [
                    {'field_code': 'value', 'field_name': 'Valor', 'field_type': 'monetary'},
                    {'field_code': CUSTOM_AMOUNT, 'field_name': 'Preço', 'field_type': 'monetary'},
                    {'field_code': CUSTOM_OPTION, 'field_name': 'Opção', 'field_type': 'enum',
                     'options': [{'id': 5, 'label': 'Ouro'}]},
                ]
                next_cursor = 'next-page'
        elif path == '/api/v2/pipelines':
            result = [{'id': 1, 'name': 'Vendas'}]
        elif path == '/api/v2/stages':
            result = [{'id': 6, 'name': 'Aceito', 'pipeline_id': 1, 'order_nr': 1}]
        elif path == '/api/v1/activityTypes':
            result = [{'name': 'Ligar', 'key_string': 'call', 'active_flag': True}]
        elif path == '/api/v1/users':
            result = [{'id': 9, 'name': 'Pessoa', 'active_flag': True}]
        else:
            result = {'id': 42}

        return BytesIO(json.dumps({'success': True, 'data': result,
                                   'additional_data': {'next_cursor': next_cursor}}).encode())


class AutomationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(email='automation-admin@example.com', password='pass')
        cls.manager = User.objects.create_user(email='automation-manager@example.com', password='pass', role=Role.MANAGER)
        cls.company = Company.objects.create(name='Empresa A', cnpj='81585365000127')
        cls.other_company = Company.objects.create(name='Empresa B', cnpj='81585365000128')
        cls.manager.companies.add(cls.company)
        cls.contact = Contact.objects.create(name='Ana', email='ana@example.com', phone='51999990000')

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.pipedrive = FakePipedrive()
        opener_patch = patch('apps.integrations.pipedrive_api.request.build_opener')
        opener = opener_patch.start()
        self.addCleanup(opener_patch.stop)
        opener.return_value.open.side_effect = self.pipedrive
        PipedriveConfig.objects.update_or_create(
            pk=1, defaults={'api_token': 'automation-token', 'company_domain': 'example'},
        )

    def api(self, method, path, data=None, *, user=None, **headers):
        headers.setdefault('Authorization', f'Bearer {AccessToken.for_user(user or self.admin)}')
        return getattr(self.client, method)(f'/api{path}', data=data, content_type='application/json', headers=headers)

    def automation(self, flow=None, *, active=True, trigger=Trigger.SALE_CREATED, company=None):
        return services.create_automation_service(
            user=self.admin, name='Automação de teste', description='', trigger=trigger, active=active,
            company_id=company.pk if company else None, graph=flow if flow is not None else graph(trigger=trigger),
        )

    def sale(self, *, deal_id=None, company=None):
        return Sale.objects.create(company=company or self.company, contact=self.contact, date=date(2026, 12, 10),
                                   amount=Decimal('1234.56'), pipedrive_id=deal_id)

    def upload_sticker(self, file=None, *, user=None, name='Obrigado'):
        return self.client.post('/api/automations/stickers', data={'name': name, 'file': file or sticker_image()},
                                headers={'Authorization': f'Bearer {AccessToken.for_user(user or self.admin)}'})

    def configure_whatsapp(self):
        WhatsAppConfig.objects.update_or_create(pk=1, defaults={
            'base_url': 'https://whatsapp.example.com/', 'api_key': 'key',
            'form_session': 'vendas br', 'signature_session': 'assinaturas',
        })

    def test_whatsapp_lookups_require_config_and_cache_sorted_groups_per_session(self):
        sessions_url = '/automations/whatsapp/sessions'
        groups_url = sessions_url + '/vendas%20br/groups'
        for url in (sessions_url, groups_url):
            response = self.api('get', url)
            self.assertEqual(response.status_code, 400, response.content)
            self.assertIn('WhatsApp não configurado', response.json()['detail'])
        self.configure_whatsapp()
        sessions = [
            {'id': 'vendas br', 'name': 'Wagner', 'phone': '5551999990000', 'status': 'ready', 'pushName': 'Wagner'},
            {'id': 'assinaturas', 'name': 'Assinaturas', 'phone': None, 'status': 'disconnected'},
        ]
        groups = [{'id': '2@g.us', 'name': 'Zebra', 'linkedParentJID': None}, {'id': '1@g.us', 'name': 'amigos'}]
        with patch('apps.integrations.openwa.urllib.request.urlopen', side_effect=[
            BytesIO(json.dumps(sessions).encode()), BytesIO(json.dumps(groups).encode()), BytesIO(b'[]'),
        ]) as http:
            response = self.api('get', sessions_url)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json(), [
                {'id': 'vendas br', 'name': 'Wagner', 'phone': '5551999990000', 'status': 'ready',
                 'label': 'Wagner (5551999990000)', 'connected': True},
                {'id': 'assinaturas', 'name': 'Assinaturas', 'phone': '', 'status': 'disconnected',
                 'label': 'Assinaturas', 'connected': False},
            ])
            for _ in range(2):
                self.assertEqual(self.api('get', groups_url).json(), [
                    {'id': '1@g.us', 'name': 'amigos'}, {'id': '2@g.us', 'name': 'Zebra'},
                ])
            self.assertEqual(self.api('get', sessions_url + '/assinaturas/groups').json(), [])
        requests = [call.args[0] for call in http.call_args_list]
        self.assertEqual([urlsplit(req.full_url).path for req in requests], [
            '/api/sessions', '/api/sessions/vendas%20br/groups', '/api/sessions/assinaturas/groups',
        ])
        self.assertTrue(all(req.get_method() == 'GET' and req.get_header('X-api-key') == 'key' for req in requests))

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_sticker_upload_converts_supported_formats_and_serves_authenticated_image(self):
        for format in ('PNG', 'JPEG', 'GIF', 'WEBP'):
            with self.subTest(format=format):
                response = self.upload_sticker(sticker_image(format), name=f' {format} ')
                self.assertEqual(response.status_code, 201, response.content)
                sticker_id = response.json()['id']
                self.assertEqual(response.json()['name'], format)
                sticker = AutomationSticker.objects.get(pk=sticker_id)
                self.assertTrue(sticker.file.name.startswith('automation-stickers/'))
                self.assertEqual(sticker.created_by, self.admin)
                self.assertEqual(AutomationStickerEvent.objects.get(pgh_obj_id=sticker_id).pgh_label, 'insert')
                url = f'/automations/stickers/{sticker_id}/image'
                self.assertEqual(self.client.get('/api' + url).status_code, 401)
                image_response = self.api('get', url)
                self.assertEqual(image_response.status_code, 200)
                self.assertEqual(image_response.headers['Content-Type'], 'image/webp')
                with Image.open(BytesIO(b''.join(image_response.streaming_content))) as image:
                    self.assertEqual((image.format, image.size, image.n_frames), ('WEBP', (512, 512), 1))
                    self.assertEqual(image.getpixel((256, 32))[3], 0)
                    red, _, blue, alpha = image.getpixel((256, 256))
                    self.assertGreater(red, 240)
                    self.assertLess(blue, 10)
                    self.assertEqual(alpha, 255)
        self.assertEqual(len(self.api('get', '/automations/stickers').json()), 4)

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_sticker_rejects_invalid_type_oversize_and_blank_name(self):
        bmp = sticker_image('BMP')
        bmp.name = 'fake.png'
        cases = [
            (bmp, 'Imagem', 'PNG, JPG, GIF ou WebP'),
            (SimpleUploadedFile('large.png', b'x' * (2 * 1024 * 1024 + 1)), 'Imagem', '2 MB'),
            (sticker_image(), ' ', 'Informe um nome'),
        ]
        for file, name, message in cases:
            with self.subTest(message=message):
                response = self.upload_sticker(file, name=name)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn(message, response.json()['detail'][0])
        self.assertFalse(AutomationSticker.objects.exists())

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_sticker_delete_lists_automations_using_it_then_removes_unused_file(self):
        sticker_id = self.upload_sticker().json()['id']
        sticker = AutomationSticker.objects.get(pk=sticker_id)
        flow = graph(action('send', 'system.whatsapp', target='customer', session='vendas', sticker_id=sticker_id))
        first = self.automation(flow)
        second = self.automation(flow, active=False, company=self.other_company)
        second.name = 'Vendas da empresa B'
        second.save(update_fields=['name'])
        path = f'/automations/stickers/{sticker_id}'
        response = self.api('delete', path)
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(first.name, response.json()['detail'][0])
        self.assertIn(second.name, response.json()['detail'][0])
        with patch.dict('apps.users.permissions.PERMISSIONS', {Role.MANAGER: {'automations': {'delete'}}}):
            scoped_response = self.api('delete', path, user=self.manager)
        self.assertEqual(scoped_response.json()['detail'], ['Figurinha usada em uma automação.'])
        self.assertTrue(default_storage.exists(sticker.file.name))
        first.delete()
        second.delete()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.api('delete', path).status_code, 204)
        self.assertFalse(default_storage.exists(sticker.file.name))
        self.assertFalse(AutomationSticker.objects.filter(pk=sticker_id).exists())
        self.assertTrue(AutomationStickerEvent.objects.filter(pgh_obj_id=sticker_id, pgh_label='delete').exists())

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_whatsapp_lookup_and_sticker_permissions(self):
        sticker_id = self.upload_sticker().json()['id']
        path = f'/automations/stickers/{sticker_id}'
        with patch('apps.integrations.openwa.urllib.request.urlopen') as http:
            for endpoint in ('/automations/stickers', f'{path}/image', '/automations/whatsapp/sessions',
                             '/automations/whatsapp/sessions/vendas/groups'):
                self.assertEqual(self.api('get', endpoint, user=self.manager).status_code, 403)
            http.assert_not_called()
        with patch.dict('apps.users.permissions.PERMISSIONS', {Role.MANAGER: {'automations': {'view'}}}):
            self.assertEqual(self.api('get', '/automations/stickers', user=self.manager).status_code, 200)
            self.assertEqual(self.upload_sticker(user=self.manager).status_code, 403)
            self.assertEqual(self.api('delete', path, user=self.manager).status_code, 403)

    def test_whatsapp_graph_validates_conditional_fields_and_sticker_reference(self):
        cases = [
            ({'target': 'customer', 'text': 'Olá'}, 'Número do WhatsApp'),
            ({'session': 'vendas', 'text': 'Olá'}, 'Destino'),
            ({'session': 'vendas', 'target': 'phone', 'text': 'Olá'}, 'Telefone'),
            ({'session': 'vendas', 'target': 'group', 'text': 'Olá'}, 'Grupo'),
            ({'session': 'vendas', 'target': 'group', 'group_id': '123@c.us', 'text': 'Olá'}, 'Grupo'),
            ({'session': 'vendas', 'target': 'customer', 'text': ' '}, 'mensagem ou selecione uma figurinha'),
            ({'session': 'vendas', 'target': 'customer', 'text': 'Olá', 'sticker_id': 999}, 'Figurinha não encontrada'),
        ]
        for params, message in cases:
            with self.subTest(params=params), self.assertRaisesMessage(ValidationError, message):
                validate_graph(graph=graph(action('send', 'system.whatsapp', **params)), trigger=Trigger.SALE_CREATED, active=True)
        with self.assertRaisesMessage(ValidationError, 'Figurinha não encontrada'):
            validate_graph(graph=graph(action('send', 'system.whatsapp', sticker_id=999)), trigger=Trigger.SALE_CREATED, active=False)

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_whatsapp_text_and_sticker_to_group_then_sticker_to_customer_and_text_to_phone(self):
        self.configure_whatsapp()
        sticker_id = self.upload_sticker().json()['id']
        automation = self.automation(graph(
            action('group', 'system.whatsapp', session='principal', target='group', group_id='23@g.us',
                   text='Olá {{customer.name}}', sticker_id=sticker_id),
            action('customer', 'system.whatsapp', session='principal', target='customer', sticker_id=sticker_id),
            action('phone', 'system.whatsapp', session='outro', target='phone', phone='{{customer.phone}}', text='Venda {{sale.id}}'),
        ))
        with patch('apps.integrations.openwa.urllib.request.urlopen', side_effect=[
            BytesIO(b'{}'), BytesIO(b'{}'), BytesIO(b'{"exists":true,"whatsappId":"customer@c.us"}'), BytesIO(b'{}'),
            BytesIO(b'{"exists":true,"whatsappId":"phone@c.us"}'), BytesIO(b'{}'),
        ]) as http:
            sale = self.sale()
            fire_trigger(Trigger.SALE_CREATED, sale_id=sale.pk)
        self.assertEqual(automation.runs.get().status, RunStatus.SUCCEEDED)
        group_text, group_sticker, customer_lookup, customer_sticker, phone_lookup, phone_text = [
            call.args[0] for call in http.call_args_list
        ]
        self.assertTrue(group_text.full_url.endswith('/principal/messages/send-text'))
        self.assertEqual(json.loads(group_text.data), {'chatId': '23@g.us', 'text': 'Olá Ana'})
        self.assertTrue(group_sticker.full_url.endswith('/principal/messages/send-sticker'))
        sticker_body = json.loads(group_sticker.data)
        self.assertEqual((sticker_body['chatId'], sticker_body['mimetype']), ('23@g.us', 'image/webp'))
        with AutomationSticker.objects.get(pk=sticker_id).file.open('rb') as image:
            self.assertEqual(base64.b64decode(sticker_body['base64']), image.read())
        self.assertTrue(customer_lookup.full_url.endswith('/principal/contacts/check/5551999990000'))
        self.assertEqual(json.loads(customer_sticker.data), {**sticker_body, 'chatId': 'customer@c.us'})
        self.assertTrue(phone_lookup.full_url.endswith('/outro/contacts/check/5551999990000'))
        self.assertEqual(json.loads(phone_text.data), {'chatId': 'phone@c.us', 'text': f'Venda {sale.pk}'})

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_whatsapp_sticker_retry_does_not_resend_text(self):
        self.configure_whatsapp()
        sticker_id = self.upload_sticker().json()['id']
        automation = self.automation(graph(action(
            'send', 'system.whatsapp', session='vendas', target='group', group_id='23@g.us', text='Olá', sticker_id=sticker_id,
        )))
        with patch('apps.integrations.openwa.urllib.request.urlopen', side_effect=[
            BytesIO(b'{}'), TimeoutError('timeout'), BytesIO(b'{}'),
        ]) as http:
            fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale().pk)
            run = automation.runs.get()
            self.assertEqual(run.status, RunStatus.WAITING)
            with patch('apps.automations.runner.timezone.now', return_value=run.run_after):
                run_automation.call(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, RunStatus.SUCCEEDED)
        self.assertEqual([call.args[0].full_url.rsplit('/', 1)[-1] for call in http.call_args_list],
                         ['send-text', 'send-sticker', 'send-sticker'])

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_whatsapp_random_sticker_is_picked_among_selected_and_recorded(self):
        self.configure_whatsapp()
        ids = [self.upload_sticker(name=f'Fig {n}').json()['id'] for n in range(3)]
        automation = self.automation(graph(action(
            'send', 'system.whatsapp', session='vendas', target='group', group_id='23@g.us', sticker_ids=ids,
        )))
        with patch('apps.automations.actions.random.choice', side_effect=lambda items: items[1]) as choice, \
                patch('apps.integrations.openwa.urllib.request.urlopen', side_effect=[BytesIO(b'{}')]) as http:
            fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale().pk)
        choice.assert_called_once_with(ids)
        body = json.loads(http.call_args.args[0].data)
        with AutomationSticker.objects.get(pk=ids[1]).file.open('rb') as image:
            self.assertEqual(base64.b64decode(body['base64']), image.read())
        step = automation.runs.get().steps.get(node_id='send')
        self.assertEqual((step.output['sticker_id'], step.output['sticker_name']), (ids[1], 'Fig 1'))

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_whatsapp_random_sticker_is_stable_across_retries(self):
        self.configure_whatsapp()
        ids = [self.upload_sticker(name=f'Fig {n}').json()['id'] for n in range(3)]
        automation = self.automation(graph(action(
            'send', 'system.whatsapp', session='vendas', target='group', group_id='23@g.us', text='Olá', sticker_ids=ids,
        )))
        with patch('apps.automations.actions.random.choice', side_effect=[ids[2], ids[0]]), \
                patch('apps.integrations.openwa.urllib.request.urlopen', side_effect=[
                    BytesIO(b'{}'), TimeoutError('timeout'), BytesIO(b'{}'),
                ]) as http:
            fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale().pk)
            run = automation.runs.get()
            self.assertEqual(run.status, RunStatus.WAITING)
            self.assertEqual(run.steps.filter(status=RunStatus.FAILED).get().output['sticker_id'], ids[2])
            with patch('apps.automations.runner.timezone.now', return_value=run.run_after):
                run_automation.call(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, RunStatus.SUCCEEDED)
        first, second = [json.loads(call.args[0].data)['base64'] for call in http.call_args_list[1:]]
        self.assertEqual(first, second)
        self.assertEqual(run.steps.filter(node_id='send', status=RunStatus.SUCCEEDED).get().output['sticker_id'], ids[2])

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_whatsapp_legacy_sticker_id_still_sends_and_validates(self):
        self.configure_whatsapp()
        sticker_id = self.upload_sticker().json()['id']
        automation = self.automation(graph(action(
            'send', 'system.whatsapp', session='vendas', target='group', group_id='23@g.us', sticker_id=sticker_id,
        )))
        with patch('apps.integrations.openwa.urllib.request.urlopen', side_effect=[BytesIO(b'{}')]) as http:
            fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale().pk)
        self.assertEqual(automation.runs.get().status, RunStatus.SUCCEEDED)
        self.assertTrue(http.call_args.args[0].full_url.endswith('/send-sticker'))
        with self.assertRaisesMessage(ValidationError, 'Figurinha não encontrada'):
            validate_graph(graph=graph(action('send', 'system.whatsapp', sticker_ids=[sticker_id, 999])),
                           trigger=Trigger.SALE_CREATED, active=False)
        with self.assertRaisesMessage(ValidationError, 'Figurinhas'):
            validate_graph(graph=graph(action('send', 'system.whatsapp', sticker_ids='x')),
                           trigger=Trigger.SALE_CREATED, active=False)

    @override_settings(STORAGES=MEMORY_STORAGES)
    def test_sticker_delete_refused_when_in_sticker_ids_list(self):
        ids = [self.upload_sticker(name=f'Fig {n}').json()['id'] for n in range(2)]
        automation = self.automation(graph(action('send', 'system.whatsapp', target='customer', session='vendas', sticker_ids=ids)))
        for sticker_id in ids:
            response = self.api('delete', f'/automations/stickers/{sticker_id}')
            self.assertEqual(response.status_code, 400, response.content)
            self.assertIn(automation.name, response.json()['detail'][0])
        automation.delete()
        self.assertEqual(self.api('delete', f'/automations/stickers/{ids[0]}').status_code, 204)

    def test_legacy_whatsapp_phone_uses_signature_session(self):
        self.configure_whatsapp()
        trigger = Trigger.CONTRACT_SIGNED
        automation = self.automation(graph(action('send', 'system.whatsapp', to='51999990001', text='Olá'), trigger=trigger),
                                     trigger=trigger)
        with patch('apps.integrations.openwa.urllib.request.urlopen', side_effect=[
            BytesIO(b'{"exists":true,"whatsappId":"phone@c.us"}'), BytesIO(b'{}'),
        ]) as http:
            fire_trigger(trigger, sale_id=self.sale().pk)
        self.assertEqual(automation.runs.get().status, RunStatus.SUCCEEDED)
        lookup, send = [call.args[0] for call in http.call_args_list]
        self.assertTrue(lookup.full_url.endswith('/assinaturas/contacts/check/5551999990001'))
        self.assertEqual(json.loads(send.data), {'chatId': 'phone@c.us', 'text': 'Olá'})

    def test_graph_validation_allows_draft_only_for_incomplete_nodes(self):
        empty = {'nodes': [], 'edges': []}
        base = {'name': 'Fluxo', 'trigger': Trigger.SALE_CREATED, 'graph': empty}
        response = self.api('post', '/automations', base)
        self.assertEqual(response.status_code, 201, response.content)
        automation_id = response.json()['id']
        response = self.api('patch', f'/automations/{automation_id}/active', {'active': True})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('gatilho', response.json()['detail'][0])
        missing = graph(action('send', 'pipedrive.add_note'))
        validate_graph(graph=missing, trigger=Trigger.SALE_CREATED, active=False)
        with self.assertRaisesMessage(ValidationError, 'Conteúdo'):
            validate_graph(graph=missing, trigger=Trigger.SALE_CREATED, active=True)

        note = action('note', 'pipedrive.add_note', content='Teste')
        other = action('other', 'pipedrive.add_note', content='Teste')
        condition = node('cond', 'condition', {'all': [{'field': 'sale.amount', 'op': 'gt', 'value': 100}]})
        invalid = (
            (graph(note, other, links=[('start', 'note', None), ('note', 'other', None), ('other', 'note', None)]), 'ciclos'),
            (graph(note, links=[('start', 'missing', None)]), 'dois nós existentes'),
            (graph(condition, note, links=[('start', 'cond', None), ('cond', 'note', 'wrong')]), 'saída'),
            (graph(node('other', 'trigger', {'trigger': Trigger.SALE_CREATED})), 'único gatilho'),
            (graph(action('note', 'unrecognized')), 'tipo de ação'),
            (graph(note, links=[]), 'Conecte todos'),
            (graph(node('wait', 'wait', {'amount': 0, 'unit': 'hours'})), 'tempo de espera'),
        )
        for flow, message in invalid:
            with self.subTest(message=message), self.assertRaisesMessage(ValidationError, message):
                validate_graph(graph=flow, trigger=Trigger.SALE_CREATED, active=True)

    def test_sale_creation_runs_after_commit_for_matching_companies(self):
        specific = self.automation(company=self.company)
        all_companies = self.automation()
        self.automation(company=self.other_company)
        self.automation(active=False)
        with self.captureOnCommitCallbacks(execute=True):
            sale = create_sale_service(user=self.admin, company_id=self.company.pk, date=date(2026, 12, 10),
                                       amount=Decimal('1234.56'), notify_form=False)
            self.assertFalse(AutomationRun.objects.exists())
        self.assertCountEqual(AutomationRun.objects.filter(sale=sale).values_list('automation_id', 'status'), [
            (specific.pk, RunStatus.SUCCEEDED), (all_companies.pk, RunStatus.SUCCEEDED),
        ])
        fire_trigger(Trigger.SALE_CREATED, sale_id=sale.pk)
        self.assertEqual(AutomationRun.objects.count(), 2)

    def test_broken_automation_does_not_raise_into_sales_or_block_other_runs(self):
        self.automation()
        Automation.objects.create(name='Inválida', active=True, trigger=Trigger.SALE_CREATED, graph={})
        with self.assertLogs('apps.automations.triggers', level='ERROR'):
            fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale().pk)
        self.assertEqual(AutomationRun.objects.get().status, RunStatus.SUCCEEDED)

    def test_pipedrive_import_fires_sale_trigger(self):
        automation = self.automation(company=self.company)
        creds = self.api('post', '/integrations/pipedrive/credentials').json()
        basic = base64.b64encode(f'{creds["username"]}:{creds["password"]}'.encode()).decode()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.api('post', '/webhooks/pipedrive/deal', DEAL, Authorization='Basic ' + basic)
        self.assertEqual(response.json()['status'], 'processed', response.content)
        run = automation.runs.get()
        self.assertEqual(run.context['sale']['pipedrive_id'], DEAL['deal_id'])
        self.assertEqual(run.context['customer']['name'], DEAL['person_name'])

    def test_contract_signature_webhook_and_manual_trigger_once(self):
        automation = self.automation(trigger=Trigger.CONTRACT_SIGNED)
        webhook_sale, manual_sale = self.sale(), self.sale()
        ZapSignConfig.objects.update_or_create(pk=1, defaults={'webhook_token': 'webhook-secret'})
        ContractSignature.objects.create(
            sale=webhook_sale, doc_token='contract-doc', sign_url='https://example.com/client-token',
            client_tokens=['client-token'], created_by=self.admin,
        )
        signed = {'event_type': 'doc_signed', 'token': 'contract-doc', 'signers': [
            {'token': 'client-token', 'status': 'signed', 'signed_at': '2026-12-10T12:30:00Z'},
        ]}
        for status in ('processed', 'ignored'):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.api('post', '/webhooks/zapsign', signed, **{'X-Zapsign-Secret': 'webhook-secret'})
            self.assertEqual(response.json()['status'], status, response.content)
        root = automation.runs.get(sale=webhook_sale)
        self.assertEqual(root.context['contract']['signed_at'], '2026-12-10T12:30:00+00:00')
        path = f'/sale/{manual_sale.pk}/contract/signed'
        for value, callbacks in [('2026-12-10', 1), ('2026-12-11', 0), (None, 0), ('2026-12-15', 1)]:
            with self.captureOnCommitCallbacks(execute=True) as queued:
                response = self.api('put', path, {'signed_on': value})
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(len(queued), callbacks)
        self.assertEqual(automation.runs.count(), 2)
        self.assertTrue(automation.runs.get(sale=manual_sale).context['contract']['signed_at'].startswith('2026-12-10'))

    def test_conditions_branch_and_targets_follow_vertical_order(self):
        cond = node('cond', 'condition', {'any': [
            {'field': 'sale.amount', 'op': 'gte', 'value': '1.000,00'},
            {'field': 'customer.phone', 'op': 'empty'},
        ]})
        above = action('above', 'system.notify', y=100, title='Primeiro', admins=True)
        below = action('below', 'system.notify', y=300, title='Segundo', admins=True)
        alternative = action('no', 'system.notify', title='Outro', admins=True)
        join = action('join', 'system.notify', title='Fim', admins=True)
        automation = self.automation(graph(cond, above, below, alternative, join, links=[
            ('start', 'cond', None), ('cond', 'below', 'yes'), ('cond', 'above', 'yes'), ('cond', 'no', 'no'),
            ('above', 'join', None), ('below', 'join', None),
        ]))
        yes, no = self.sale(), self.sale()
        Sale.objects.filter(pk=no.pk).update(amount=Decimal('20'))
        fire_trigger(Trigger.SALE_CREATED, sale_id=yes.pk)
        fire_trigger(Trigger.SALE_CREATED, sale_id=no.pk)
        yes_run = automation.runs.get(sale=yes)
        no_run = automation.runs.get(sale=no)
        self.assertEqual(list(yes_run.steps.values_list('node_id', flat=True)), ['start', 'cond', 'above', 'join', 'below'])
        self.assertEqual(no_run.steps.get(node_id='cond').output, {'branch': 'no'})
        self.assertEqual(list(no_run.steps.values_list('node_id', flat=True)), ['start', 'cond', 'no'])

    def test_wait_queues_a_continuation_with_run_after_and_keeps_the_graph_snapshot(self):
        before = action('before', 'pipedrive.add_note', content='Antes')
        wait = node('wait', 'wait', {'amount': 2, 'unit': 'minutes'})
        after = action('after', 'pipedrive.add_note', content='Depois {{customer.name}}')
        automation = self.automation(graph(before, wait, after))
        sale = self.sale(deal_id=123)
        now = timezone.now()
        with patch('apps.automations.runner.timezone.now', return_value=now):
            fire_trigger(Trigger.SALE_CREATED, sale_id=sale.pk)
            run = automation.runs.get()
            run_automation.call(run.pk)  # duplicate delivery before the delay ends
        job = DBTaskResult.objects.get()
        self.assertEqual(job.args_kwargs['args'], [run.pk])
        self.assertEqual(job.run_after, now + timedelta(minutes=2))
        self.assertEqual(run.status, RunStatus.WAITING)
        self.assertEqual(run.pending_nodes, ['after'])
        self.assertEqual(len(self.pipedrive.calls), 1)
        Automation.objects.filter(pk=automation.pk).update(graph=graph())
        Contact.objects.filter(pk=self.contact.pk).update(name='Outro nome')
        with patch('apps.automations.runner.timezone.now', return_value=job.run_after):
            run_automation.call(run.pk)
            run_automation.call(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, RunStatus.SUCCEEDED)
        self.assertEqual(self.pipedrive.calls[-1][2], {'deal_id': 123, 'content': 'Depois Ana'})
        self.assertEqual(len(self.pipedrive.calls), 2)
        self.assertEqual(run.steps.filter(node_id='wait').count(), 1)

    def test_recovers_a_frontier_containing_an_already_succeeded_step(self):
        automation = self.automation(graph(action('note', 'pipedrive.add_note', content='Uma vez')))
        sale = self.sale(deal_id=123)
        fire_trigger(Trigger.SALE_CREATED, sale_id=sale.pk)
        run = automation.runs.get()
        AutomationRun.objects.filter(pk=run.pk).update(status=RunStatus.RUNNING, pending_nodes=['note'])
        run_automation.call(run.pk)
        self.assertEqual(len(self.pipedrive.calls), 1)
        self.assertEqual(run.steps.filter(node_id='note').count(), 1)

    def test_pipedrive_actions_render_templates_and_coerce_fields(self):
        flow = graph(
            action('stage', 'pipedrive.move_stage', stage_id=6, status='won'),
            action('note', 'pipedrive.add_note', content='Venda de {{sale.amount}} para {{customer.name}}'),
            action('activity', 'pipedrive.create_activity', subject='Ligar para {{customer.name}}', type='call',
                   due_in_days=2, user_id=9, note='Contato: {{customer.phone}}'),
            action('standard', 'pipedrive.update_field', field_key='value', value='{{sale.amount}}'),
            action('amount', 'pipedrive.update_field', field_key=CUSTOM_AMOUNT, value='{{sale.amount}}'),
            action('option', 'pipedrive.update_field', field_key=CUSTOM_OPTION, value='Ouro'),
            action('date', 'pipedrive.update_field', field_key=CUSTOM_DATE, value='{{sale.date}}'),
        )
        automation = self.automation(flow)
        fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale(deal_id=123).pk)
        deal_path = '/api/v2/deals/123'
        self.assertEqual(self.pipedrive.calls[:3], [
            ('PATCH', deal_path, {'stage_id': 6, 'status': 'won'}),
            ('POST', '/api/v1/notes', {'deal_id': 123, 'content': 'Venda de R$ 1.234,56 para Ana'}),
            ('POST', '/api/v2/activities', {'deal_id': 123, 'subject': 'Ligar para Ana', 'type': 'call',
                                          'due_date': (timezone.localdate() + timedelta(days=2)).isoformat(),
                                          'owner_id': 9, 'note': 'Contato: 51999990000'}),
        ])
        self.assertEqual(self.pipedrive.calls[3:5], [('GET', '/api/v2/dealFields', None)] * 2)
        self.assertEqual(self.pipedrive.calls[5:], [
            ('PATCH', deal_path, {'value': Decimal('1234.56')}),
            ('PATCH', deal_path, {'custom_fields': {CUSTOM_AMOUNT: {'value': Decimal('1234.56'), 'currency': 'BRL'}}}),
            ('PATCH', deal_path, {'custom_fields': {CUSTOM_OPTION: 5}}),
            ('PATCH', deal_path, {'custom_fields': {CUSTOM_DATE: '2026-12-10'}}),
        ])
        self.assertEqual(automation.runs.get().status, RunStatus.SUCCEEDED)

    def test_system_actions_persist_the_creator_assignee_checklist_and_notifications(self):
        sector = Sector.objects.create(name='Setor de automações')
        flow = graph(
            action('task', 'system.create_task', title='Venda {{sale.amount}}', description='Cliente {{customer.name}}',
                   sector=sector.pk, priority='high', assignee=self.manager.pk, due_in_days=1, checklist=['Ligar {{customer.name}}']),
            action('admins', 'system.notify', title='Venda {{sale.id}}', body='Por {{sale.amount}}', admins=True),
            action('people', 'system.notify', title='Contato de {{customer.name}}', user_ids=[self.manager.pk]),
            action('whats', 'system.whatsapp', to='customer', text='Olá {{customer.name}}, sua venda é de {{sale.amount}}.'),
        )
        self.automation(flow)
        WhatsAppConfig.objects.update_or_create(pk=1, defaults={
            'base_url': 'https://whatsapp.example.com', 'api_key': 'key', 'form_session': 'vendas br',
        })
        with patch('apps.integrations.openwa.urllib.request.urlopen', side_effect=[
            BytesIO(b'{"exists":true,"whatsappId":"5551999990000@c.us"}'), BytesIO(b'{}'),
        ]) as http:
            sale = self.sale()
            fire_trigger(Trigger.SALE_CREATED, sale_id=sale.pk)

        task = Task.objects.get()
        self.assertEqual((task.title, task.description, task.priority), ('Venda R$ 1.234,56', 'Cliente Ana', 'high'))
        self.assertEqual((task.created_by, task.assignee, task.sector), (self.admin, self.manager, sector))
        self.assertEqual(task.due_date, timezone.localdate() + timedelta(days=1))
        self.assertEqual(task.checklist.get().text, 'Ligar Ana')
        event = TaskEvent.objects.get(pgh_obj_id=task.pk, pgh_label='insert')
        self.assertEqual(event.pgh_context.metadata, {'source': 'automation', 'user': self.admin.pk})
        self.assertEqual(Notification.objects.get(user=self.admin).body, 'Por R$ 1.234,56')
        self.assertEqual(Notification.objects.get(user=self.manager).title, 'Contato de Ana')
        check, send = (call.args[0] for call in http.call_args_list)
        self.assertTrue(check.full_url.endswith('/api/sessions/vendas%20br/contacts/check/5551999990000'))
        self.assertTrue(send.full_url.endswith('/api/sessions/vendas%20br/messages/send-text'))
        self.assertEqual(json.loads(send.data), {
            'chatId': '5551999990000@c.us', 'text': 'Olá Ana, sua venda é de R$ 1.234,56.',
        })

    def test_missing_pipedrive_deal_skips_the_step(self):
        automation = self.automation(graph(action('note', 'pipedrive.add_note', content='Sem negócio')))
        fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale().pk)
        step = automation.runs.get().steps.get(node_id='note')
        self.assertEqual(step.status, RunStatus.SKIPPED)
        self.assertEqual(step.output, {'reason': 'Venda sem deal do Pipedrive'})
        self.assertEqual(self.pipedrive.calls, [])

    def test_pipedrive_network_error_retries_at_one_five_and_fifteen_minutes(self):
        automation = self.automation(graph(action('note', 'pipedrive.add_note', content='Teste')))
        self.pipedrive.failure = URLError('connection refused')
        fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale(deal_id=123).pk)
        run = automation.runs.get()
        for expected_delay in (1, 5, 15):
            self.assertEqual(run.status, RunStatus.WAITING)
            last_job = DBTaskResult.objects.order_by('-enqueued_at').first()
            self.assertEqual(last_job.run_after, run.run_after)
            stamp = run.steps.filter(node_id='note').last().created_at
            self.assertAlmostEqual((run.run_after - stamp).total_seconds(), expected_delay * 60, delta=2)
            with patch('apps.automations.runner.timezone.now', return_value=run.run_after):
                run_automation.call(run.pk)
            run.refresh_from_db()
        self.assertEqual(run.status, RunStatus.FAILED)
        self.assertIn('Pipedrive indisponível', run.error)
        self.assertEqual(run.steps.filter(node_id='note', status=RunStatus.FAILED).count(), 4)
        self.assertEqual(len(self.pipedrive.calls), 4)
        self.assertEqual(DBTaskResult.objects.count(), 3)

    def test_pipedrive_field_error_fails_immediately_with_remote_message(self):
        automation = self.automation(graph(action('note', 'pipedrive.add_note', content='Teste')))
        self.pipedrive.failure = HTTPError(None, 400, 'Bad Request', {}, BytesIO(b'{"error":"Campo invalido"}'))
        fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale(deal_id=123).pk)
        run = automation.runs.get()
        self.assertEqual(run.status, RunStatus.FAILED)
        self.assertIn('Campo invalido', run.error)
        self.assertFalse(DBTaskResult.objects.exists())

    def test_whatsapp_network_error_requeues(self):
        automation = self.automation(graph(action('whats', 'system.whatsapp', to='customer', text='Mensagem')))
        WhatsAppConfig.objects.update_or_create(pk=1, defaults={'api_key': 'key', 'form_session': 'vendas'})
        with patch('apps.integrations.openwa.urllib.request.urlopen', side_effect=TimeoutError('timeout')):
            fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale().pk)
        self.assertEqual(automation.runs.get().status, RunStatus.WAITING)
        self.assertEqual(DBTaskResult.objects.count(), 1)

    def test_list_permissions_company_scope_and_test_endpoint(self):
        local = self.automation(company=self.company)
        self.automation(company=self.other_company)
        self.automation()
        self.assertEqual(self.api('get', '/automations', user=self.manager).status_code, 403)
        self.assertEqual(self.api('get', '/automations/catalog', user=self.manager).status_code, 403)
        with patch.dict('apps.users.permissions.PERMISSIONS', {Role.MANAGER: {'automations': {'view', 'create', 'change'}}}):
            response = self.api('get', '/automations', user=self.manager)
            self.assertEqual([item['id'] for item in response.json()], [local.pk])
            self.assertEqual(self.api('post', '/automations', {
                'name': 'Todas', 'trigger': Trigger.SALE_CREATED, 'graph': graph(),
            }, user=self.manager).status_code, 403)

        path = f'/automations/{local.pk}'
        allowed, forbidden = self.sale(), self.sale(company=self.other_company)
        fire_trigger(Trigger.SALE_CREATED, sale_id=allowed.pk)
        for _ in range(2):
            response = self.api('post', path + '/test', {'sale_id': allowed.pk})
            self.assertEqual(response.status_code, 200, response.content)
            self.assertTrue(response.json()['test'])
            self.assertEqual(response.json()['steps'][0]['node_id'], 'start')
        run_id = response.json()['id']
        self.assertEqual(self.api('post', path + '/test', {'sale_id': forbidden.pk}).status_code, 404)
        self.assertEqual(self.api('get', f'/automation-runs/{run_id}').json()['sale_id'], allowed.pk)
        runs = self.api('get', path + '/runs').json()
        self.assertEqual(runs['count'], 3)
        self.assertEqual(runs['items'][0]['id'], run_id)

        duplicate = self.api('post', path + '/duplicate')
        self.assertEqual(duplicate.status_code, 201, duplicate.content)
        self.assertFalse(duplicate.json()['active'])
        self.assertEqual(duplicate.json()['graph'], self.api('get', path).json()['graph'])
        changed = self.api('put', path, {
            'name': 'Novo nome', 'company_id': self.company.pk, 'trigger': Trigger.SALE_CREATED, 'graph': graph(),
        })
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(changed.json()['name'], 'Novo nome')
        self.assertEqual(self.api('delete', path).status_code, 204)
        self.assertEqual(AutomationEvent.objects.filter(pgh_obj_id=local.pk, pgh_label='delete').count(), 1)

    def test_catalog_pipedrive_lookups_and_settings(self):
        catalog = self.api('get', '/automations/catalog').json()
        self.assertEqual(len(catalog['fields']), 16)
        self.assertEqual(len(catalog['actions']), 7)
        self.assertIn('contains', [item['key'] for item in catalog['operators']['list']])
        whatsapp = next(action for action in catalog['actions'] if action['key'] == 'system.whatsapp')
        params = {param['key']: param for param in whatsapp['params']}
        self.assertEqual(params['session']['type'], 'whatsapp_session')
        self.assertEqual(params['group_id']['visible_if'], {'target': 'group'})
        self.assertEqual(params['group_id']['depends_on'], 'session')
        self.assertEqual(params['sticker_ids']['type'], 'stickers')
        for path, expected_key in [('stages', 'stages'), ('deal-fields', 'field_type'),
                                   ('activity-types', 'key'), ('users', 'id')]:
            url = '/automations/pipedrive/' + path
            response = self.api('get', url)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertIn(expected_key, response.json()[0])
            call_count = len(self.pipedrive.calls)
            self.assertEqual(response.json(), self.api('get', url).json())
            self.assertEqual(len(self.pipedrive.calls), call_count)
        path = '/integrations/pipedrive'
        response = self.api('put', path, {'company_domain': 'https://Example.pipedrive.com/', 'api_token': 'new-token'})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['company_domain'], 'example')
        self.assertTrue(response.json()['has_api_token'])
        self.assertNotIn('api_token', response.json())
        self.assertEqual(self.api('put', path, {'subgroup_id': None}).status_code, 200)
        self.assertEqual(PipedriveConfig.get().api_token, 'new-token')

    @override_settings(TASKS={'default': {'BACKEND': 'django_tasks_db.backend.DatabaseBackend'}})
    def test_database_worker_executes_a_persisted_trigger_job(self):
        automation = self.automation()
        fire_trigger(Trigger.SALE_CREATED, sale_id=self.sale().pk)
        self.assertEqual(automation.runs.get().status, RunStatus.PENDING)
        self.assertEqual(DBTaskResult.objects.count(), 1)
        # The in-process command shares this TestCase's database transaction.
        with patch('django_tasks_db.management.commands.db_worker.close_old_connections'), \
             patch('django_tasks_db.management.commands.db_worker.Worker.configure_signals'):
            call_command('db_worker', batch=True, startup_delay=False)
        self.assertEqual(automation.runs.get().status, RunStatus.SUCCEEDED)
