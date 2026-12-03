import base64
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from api.tests.tests_attachment import MEMORY_STORAGES, auth_for
from apps.proposals.models import Presentation, PresentationMedia
from apps.users.models import Role, User

PASSWORD = 'Str@ngPassw8rd2026'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==')
MP4 = b'\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom'


def data_url(content: bytes, mime: str) -> str:
    return f'data:{mime};base64,{base64.b64encode(content).decode()}'


def state(pool=None) -> dict:
    return {
        'meta': {'title': 'Plano Teste', 'file': 'teste.html'},
        'pool': pool or {},
        'tabs': [{'id': 'a', 'name': 'Plano A', 'sections': [
            {'id': 's1', 'type': 'gallery', 'items': [{'k': 'img', 'ref': 'p0'}, {'k': 'vid', 'ref': 'v0'}]},
        ]}],
    }


def html_file(body: dict, name='propostas.html') -> SimpleUploadedFile:
    payload = json.dumps(body).replace('<', '\\u003c')
    html = (f'<!doctype html><html><head><title>x</title></head><body><div id="app"></div>'
            f'<script type="application/json" id="state">{payload}</script>'
            f'<script id="app-js">window.evil = 1</script></body></html>')
    return SimpleUploadedFile(name, html.encode(), content_type='text/html')


@override_settings(STORAGES=MEMORY_STORAGES)
class ProposalsTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user(email='prop-manager@test.com', password=PASSWORD, role=Role.MANAGER)
        self.auth = auth_for(self.manager)

    def api(self, method, path, body=None, user=None, **extra):
        kwargs = {'headers': auth_for(user) if user else self.auth, **extra}
        if body is not None:
            kwargs.update(data=body, content_type='application/json')
        return getattr(self.client, method)(f'/api{path}', **kwargs)

    def presentation(self, **extra) -> Presentation:
        return Presentation.objects.create(title=extra.pop('title', 'Plano Teste'), state=extra.pop('state', state()), **extra)

    def import_html(self, body, **kwargs):
        return self.client.post('/api/proposals/import', {'file': html_file(body)}, headers=self.auth, **kwargs)

    def test_import_moves_pool_media_to_urls(self):
        pool = {'p0': data_url(PNG, 'image/png'), 'v0': data_url(MP4, 'video/mp4')}

        response = self.import_html(state(pool))

        self.assertEqual(response.status_code, 200, response.content)
        presentation = Presentation.objects.get(pk=response.json()['id'])
        self.assertEqual((presentation.title, presentation.updated_by), ('Plano Teste', self.manager))
        self.assertEqual(PresentationMedia.objects.count(), 2)
        for pool_id, mime, content in (('p0', 'image/png', PNG), ('v0', 'video/mp4', MP4)):
            url = presentation.state['pool'][pool_id]
            self.assertTrue(url.startswith('/api/proposals/media/'))
            media = self.api('get', url.removeprefix('/api'))
            self.assertEqual((media.status_code, media['Content-Type']), (200, mime))
            self.assertEqual(b''.join(media.streaming_content), content)
            self.assertEqual(media['Cache-Control'], 'private, max-age=86400')
        self.assertNotIn('evil', json.dumps(presentation.state))  # scripts are never stored

    def test_import_title_falls_back_to_file_name(self):
        body = state()
        body['meta'] = {}

        response = self.import_html(body)

        self.assertEqual(response.json()['title'], 'propostas')

    def test_import_rejects_bad_input(self):
        cases = {
            'bad mime': state({'p0': data_url(b'<svg/>', 'image/svg+xml')}),
            'not base64': state({'p0': 'data:image/png;base64,@@@'}),
            'not a data url': state({'p0': 'https://example.com/a.png'}),
            'no tabs': {**state(), 'tabs': []},
        }
        for name, body in cases.items():
            with self.subTest(name):
                response = self.import_html(body)
                self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('p0', self.import_html(cases['bad mime']).json()['detail'][0])
        no_state = self.client.post('/api/proposals/import', {'file': SimpleUploadedFile('a.html', b'<html></html>')}, headers=self.auth)
        not_html = self.client.post('/api/proposals/import', {'file': SimpleUploadedFile('a.txt', b'x')}, headers=self.auth)
        self.assertEqual((no_state.status_code, not_html.status_code), (400, 400))
        self.assertEqual((Presentation.objects.count(), PresentationMedia.objects.count()), (0, 0))

    def test_get_and_put_round_trip(self):
        presentation = self.presentation()
        new_state = state({'p0': '/api/proposals/media/1'})
        new_state['tabs'][0]['name'] = 'Plano B'

        response = self.api('put', f'/proposals/{presentation.pk}', {'title': 'Novo título', 'state': new_state})

        self.assertEqual(response.status_code, 200, response.content)
        detail = self.api('get', f'/proposals/{presentation.pk}').json()
        self.assertEqual((detail['title'], detail['state'], detail['can_edit']), ('Novo título', new_state, True))
        presentation.refresh_from_db()
        self.assertEqual(presentation.updated_by, self.manager)
        listed = self.api('get', '/proposals').json()
        self.assertEqual([(p['id'], p['title']) for p in listed], [(presentation.pk, 'Novo título')])

    def test_put_title_only_keeps_state(self):
        presentation = self.presentation()

        self.api('put', f'/proposals/{presentation.pk}', {'title': 'Só título'})

        presentation.refresh_from_db()
        self.assertEqual((presentation.title, presentation.state), ('Só título', state()))

    def test_put_rejects_invalid_state(self):
        presentation = self.presentation()
        huge = state()
        huge['tabs'][0]['blob'] = 'x' * (3 * 1024 * 1024)
        cases = {
            'data url': state({'p0': data_url(PNG, 'image/png')}),
            'no tabs': {'pool': {}},
            'empty tabs': {'pool': {}, 'tabs': []},
            'no pool': {'tabs': [{}]},
            'oversize': huge,
        }
        for name, body in cases.items():
            with self.subTest(name):
                response = self.api('put', f'/proposals/{presentation.pk}', {'state': body})
                self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('Envie as mídias pelo upload', self.api('put', f'/proposals/{presentation.pk}', {'state': cases['data url']}).json()['detail'][0])
        presentation.refresh_from_db()
        self.assertEqual(presentation.state, state())

    def test_duplicate_shares_media(self):
        presentation = self.presentation(title='Plano', state=state({'p0': '/api/proposals/media/7'}))

        response = self.api('post', f'/proposals/{presentation.pk}/duplicate')

        self.assertEqual(response.status_code, 201, response.content)
        copy = Presentation.objects.get(pk=response.json()['id'])
        self.assertEqual((copy.title, copy.state), ('Plano (cópia)', presentation.state))
        self.assertNotEqual(copy.pk, presentation.pk)

    def test_delete_keeps_media(self):
        media = self.client.post('/api/proposals/media', {'file': SimpleUploadedFile('a.png', PNG, content_type='image/png')}, headers=self.auth)
        presentation = self.presentation()

        response = self.api('delete', f'/proposals/{presentation.pk}')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Presentation.objects.exists())
        self.assertEqual(media.status_code, 200)
        self.assertEqual(PresentationMedia.objects.count(), 1)
        self.assertEqual(self.api('get', f'/proposals/{presentation.pk}').status_code, 404)

    def test_media_upload_and_download(self):
        response = self.client.post('/api/proposals/media', {'file': SimpleUploadedFile('../../x.png', PNG, content_type='image/png')}, headers=self.auth)

        self.assertEqual(response.status_code, 200, response.content)
        url = response.json()['url']
        self.assertRegex(url, r'^/api/proposals/media/\d+$')
        media = PresentationMedia.objects.get()
        self.assertRegex(media.file.name, r'^proposals/[0-9a-f]{32}\.png$')  # random name, never the client's
        download = self.client.get(url, headers=self.auth)
        self.assertEqual((download.status_code, download['Content-Type']), (200, 'image/png'))
        self.assertEqual(b''.join(download.streaming_content), PNG)
        self.assertEqual(self.client.get('/api/proposals/media/999999', headers=self.auth).status_code, 404)

    def test_media_upload_rejects_bad_mime(self):
        for name, content_type in (('a.svg', 'image/svg+xml'), ('a.html', 'text/html'), ('a.png', '')):
            with self.subTest(content_type):
                response = self.client.post('/api/proposals/media', {'file': SimpleUploadedFile(name, b'x', content_type=content_type)}, headers=self.auth)
                self.assertEqual(response.status_code, 400, response.content)

    def test_requires_login(self):
        self.assertEqual(self.client.get('/api/proposals').status_code, 401)
        self.assertEqual(self.client.get('/api/proposals/media/1').status_code, 401)

    def test_denied_roles(self):
        presentation = self.presentation()
        for role in (Role.ACCOUNTANT, Role.LEGAL):
            user = User.objects.create_user(email=f'prop-{role}@test.com', password=PASSWORD, role=role)
            with self.subTest(role=role):
                self.assertEqual(self.api('get', '/proposals', user=user).status_code, 403)
                self.assertEqual(self.api('get', f'/proposals/{presentation.pk}', user=user).status_code, 403)
                self.assertEqual(self.api('get', '/proposals/media/1', user=user).status_code, 403)

    def test_seller_can_only_view(self):
        seller = User.objects.create_user(email='prop-seller@test.com', password=PASSWORD, role=Role.SELLER)
        presentation = self.presentation(state=state({'p0': '/api/proposals/media/1'}))
        uploaded = self.client.post('/api/proposals/media', {'file': SimpleUploadedFile('a.png', PNG, content_type='image/png')}, headers=self.auth)
        url = uploaded.json()['url']

        self.assertEqual([p['id'] for p in self.api('get', '/proposals', user=seller).json()], [presentation.pk])
        detail = self.api('get', f'/proposals/{presentation.pk}', user=seller)
        self.assertEqual((detail.status_code, detail.json()['can_edit']), (200, False))
        self.assertEqual(self.client.get(url, headers=auth_for(seller)).status_code, 200)
        denied = [
            self.api('put', f'/proposals/{presentation.pk}', {'title': 'X'}, user=seller),
            self.api('delete', f'/proposals/{presentation.pk}', user=seller),
            self.api('post', f'/proposals/{presentation.pk}/duplicate', user=seller),
            self.client.post('/api/proposals/import', {'file': html_file(state())}, headers=auth_for(seller)),
            self.client.post('/api/proposals/media', {'file': SimpleUploadedFile('a.png', PNG, content_type='image/png')}, headers=auth_for(seller)),
            self.api('get', '/transaction', user=seller),
        ]
        self.assertEqual([r.status_code for r in denied], [403] * len(denied))
        self.assertEqual(Presentation.objects.get().title, 'Plano Teste')
