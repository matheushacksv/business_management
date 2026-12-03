import base64
import io
import json
import urllib.error
from datetime import UTC, datetime
from unittest.mock import patch

from api.tests.tests_commissions import Base
from apps.integrations.models import ZapSignConfig
from apps.sales.models import Salesperson, SignatureStatus, StatementSignature


class Response:
    def __init__(self, data):
        self.data = data if isinstance(data, bytes) else json.dumps(data).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.data


class FakeZapSign:
    """Records the ZapSign calls (method, path, body) and answers like the API; `missing`: docs already gone."""

    def __init__(self):
        self.calls, self.n, self.missing, self.error = [], 0, set(), None

    def __call__(self, req, timeout=None):
        method, path = req.get_method(), req.full_url.split('/api/v1', 1)[1]
        self.calls.append((method, path, json.loads(req.data) if req.data else None))
        if self.error:
            raise urllib.error.HTTPError(req.full_url, self.error, 'Error', {}, io.BytesIO(b'{"detail": "Error"}'))
        if method == 'POST':
            self.n += 1
            return Response({'token': f'doc{self.n}', 'status': 'pending', 'signers': [
                {'token': f'sig{self.n}', 'sign_url': f'https://app.zapsign.com.br/verificar/sig{self.n}', 'status': 'new'}]})
        doc = path.strip('/').split('/')[-1]
        if method == 'DELETE':
            if doc in self.missing:
                raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', {}, io.BytesIO(b'{"detail": "Not found."}'))
            return Response(b'')
        return Response({'token': doc, 'status': 'signed', 'signed_file': f'https://files.zapsign.com.br/{doc}.pdf'})


class ZapSignStatementTests(Base):
    def setUp(self):
        super().setUp()
        ZapSignConfig.objects.create(pk=1, api_token='t', webhook_token='s')
        self.add(self.matheus, 'seller', percent='10')
        self.zapsign = FakeZapSign()
        for patcher in (patch('urllib.request.urlopen', self.zapsign),
                        patch('apps.sales.statement_pdf.statement_pdf', return_value=b'%PDF-1.4 fake')):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.params = f'salesperson_id={self.matheus.pk}&month=2026-11-01'

    def send(self):
        return self.api('post', '/commission/statement/signature', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01'})

    def revoke(self):
        return self.api('post', '/commission/statement/signature/revoke', {'salesperson_id': self.matheus.pk, 'month': '2026-11-01'})

    def configure(self, **body):
        return self.api('put', '/integrations/zapsign',
                        {'api_token': None, 'sandbox': True, 'require_selfie': True, 'send_email': True, 'email_code': True, **body})

    def webhook(self, payload, secret='s'):
        headers = {'X-Zapsign-Secret': secret} if secret else {}
        return self.client.post('/api/webhooks/zapsign', data=json.dumps(payload), content_type='application/json',
                                headers=headers)

    def test_send_uploads_pdf_and_returns_sign_link(self):
        r = self.send()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['sign_url'], 'https://app.zapsign.com.br/verificar/sig1')
        method, path, body = self.zapsign.calls[0]
        self.assertEqual((method, path), ('POST', '/docs/'))
        self.assertEqual(base64.b64decode(body['base64_pdf']), b'%PDF-1.4 fake')
        self.assertEqual(body['external_id'], f'statement-{self.matheus.pk}-2026-11')
        self.assertFalse(body['disable_signer_emails'])
        self.assertEqual(body['signers'], [{
            'name': 'Matheus', 'email': 'matheus@test.com', 'lock_email': True, 'lock_name': True,
            'auth_mode': 'assinaturaTela-tokenEmail', 'send_automatic_email': True, 'require_selfie_photo': True, 'send_automatic_whatsapp': False,
            'signature_placement': '<<assinatura>>'}])
        sig = StatementSignature.objects.get()
        self.assertEqual((sig.status, sig.doc_token, sig.sign_url, sig.signed_at),
                         (SignatureStatus.PENDING, 'doc1', 'https://app.zapsign.com.br/verificar/sig1', None))
        st = self.api('get', f'/commission/statement?{self.params}').json()
        self.assertEqual((st['signature']['status'], st['signature']['sign_url']),
                         ('pending', 'https://app.zapsign.com.br/verificar/sig1'))

    def test_email_falls_back_to_linked_user(self):
        Salesperson.objects.filter(pk=self.matheus.pk).update(email='', user=self.admin)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.zapsign.calls[0][2]['signers'][0]['email'], self.admin.email)

    def test_without_email_refused_before_pdf_and_zapsign(self):
        Salesperson.objects.filter(pk=self.matheus.pk).update(email='')
        with patch('apps.sales.statement_pdf.statement_pdf') as pdf:
            r = self.send()
        self.assertEqual((r.status_code, r.json()), (400, {'detail': ['Cadastre o e-mail de Matheus na Equipe']}))
        self.assertEqual(self.zapsign.calls, [])
        pdf.assert_not_called()

    def test_options_off_need_no_email(self):
        self.configure(require_selfie=False, send_email=False)
        Salesperson.objects.filter(pk=self.matheus.pk).update(email='')
        r = self.send()
        self.assertEqual(r.status_code, 200, r.content)
        method, path, body = self.zapsign.calls[0]
        self.assertEqual((method, path), ('POST', '/docs/'))
        self.assertTrue(body['disable_signer_emails'])
        self.assertEqual(body['signers'], [{
            'name': 'Matheus', 'lock_name': True, 'auth_mode': 'assinaturaTela',
            'send_automatic_email': False, 'require_selfie_photo': False, 'send_automatic_whatsapp': False,
            'signature_placement': '<<assinatura>>'}])

    def test_email_code_off_signs_on_screen_only(self):
        self.configure(email_code=False)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.zapsign.calls[0][2]['signers'][0]['auth_mode'], 'assinaturaTela')

    def test_resend_while_pending_deletes_old_doc(self):
        self.send()
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual([c[:2] for c in self.zapsign.calls], [('POST', '/docs/'), ('DELETE', '/docs/doc1/'), ('POST', '/docs/')])
        self.assertEqual(StatementSignature.objects.get().doc_token, 'doc2')

    def test_resend_ignores_doc_already_gone_on_zapsign(self):
        self.send()
        self.zapsign.missing = {'doc1'}
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(StatementSignature.objects.get().doc_token, 'doc2')

    def test_revoke_pending_deletes_doc_on_zapsign(self):
        self.send()
        r = self.revoke()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['status'], 'revoked')
        self.assertEqual([c[:2] for c in self.zapsign.calls], [('POST', '/docs/'), ('DELETE', '/docs/doc1/')])
        self.assertEqual(StatementSignature.objects.get().status, SignatureStatus.REVOKED)

    def test_revoke_signed_keeps_doc_on_zapsign(self):
        self.send()
        self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'signed', 'signers': []})
        self.assertEqual(self.revoke().status_code, 200)
        self.assertEqual([c[:2] for c in self.zapsign.calls], [('POST', '/docs/')])
        sig = StatementSignature.objects.get()
        self.assertEqual((sig.status, sig.signed_at is None), (SignatureStatus.REVOKED, False))

    def test_revoke_nothing_to_revoke(self):
        refused = (400, {'detail': ['Nada para revogar']})
        self.assertEqual((self.revoke().status_code, self.revoke().json()), refused)
        self.send()
        self.assertEqual(self.revoke().status_code, 200)
        self.assertEqual((self.revoke().status_code, self.revoke().json()), refused)  # already revoked
        self.assertEqual([c[:2] for c in self.zapsign.calls], [('POST', '/docs/'), ('DELETE', '/docs/doc1/')])

    def test_send_after_revoke_creates_new_doc(self):
        self.send()
        self.revoke()
        r = self.send()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([c[:2] for c in self.zapsign.calls],
                         [('POST', '/docs/'), ('DELETE', '/docs/doc1/'), ('POST', '/docs/')])
        sig = StatementSignature.objects.get()
        self.assertEqual((sig.status, sig.doc_token, sig.sign_url),
                         (SignatureStatus.PENDING, 'doc2', 'https://app.zapsign.com.br/verificar/sig2'))

    def test_without_token_refused(self):
        ZapSignConfig.objects.update(api_token='')
        r = self.send()
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {'detail': ['ZapSign não configurado']})
        self.assertEqual(self.zapsign.calls, [])

    def test_get_config_hides_token(self):
        r = self.api('get', '/integrations/zapsign')
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()['has_token'], r.json()['sandbox']), (True, True))
        self.assertNotIn('api_token', r.json())
        self.assertTrue(r.json()['webhook_url'].endswith('?token=s'))

    def test_signer_options_round_trip(self):
        r = self.configure(require_selfie=False, send_email=False)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['require_selfie'], r.json()['send_email']), (False, False))
        got = self.api('get', '/integrations/zapsign').json()
        self.assertEqual((got['require_selfie'], got['send_email']), (False, False))
        config = ZapSignConfig.get()
        self.assertEqual((config.require_selfie, config.send_email), (False, False))
        r = self.configure()
        self.assertEqual((r.json()['require_selfie'], r.json()['send_email']), (True, True))
        self.assertEqual(self.api('put', '/integrations/zapsign', {'api_token': None, 'sandbox': True}).status_code, 422)

    def test_blank_token_keeps_saved_one(self):
        r = self.configure(api_token='', sandbox=False)
        self.assertEqual(r.status_code, 200, r.content)
        config = ZapSignConfig.get()
        self.assertEqual((config.api_token, config.sandbox), ('t', False))
        self.assertEqual(self.zapsign.calls, [])

    def test_new_token_is_validated_and_saved(self):
        r = self.configure(api_token='new', sandbox=False)
        self.assertEqual(r.status_code, 200, r.content)
        config = ZapSignConfig.get()
        self.assertEqual((config.api_token, config.sandbox), ('new', False))
        self.assertEqual(self.zapsign.calls, [('GET', '/docs/', None)])

    def test_invalid_new_token_is_not_saved(self):
        self.zapsign.error = 401
        r = self.configure(api_token='bad', sandbox=False)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {'detail': ['Token do ZapSign inválido']})
        config = ZapSignConfig.get()
        self.assertEqual((config.api_token, config.sandbox), ('t', True))

    def test_webhook_rejects_missing_or_wrong_secret(self):
        self.send()
        payload = {'event_type': 'doc_signed', 'token': 'doc1', 'status': 'signed', 'signers': []}
        for secret in ('x', None):
            r = self.webhook(payload, secret=secret)
            self.assertEqual((r.status_code, r.json()), (401, {'detail': 'Invalid token'}))
        self.assertEqual(StatementSignature.objects.get().status, SignatureStatus.PENDING)

    def test_webhook_secret_in_query_string(self):
        self.send()
        payload = {'event_type': 'doc_signed', 'token': 'doc1', 'status': 'signed', 'signers': []}
        post = lambda q: self.client.post(f'/api/webhooks/zapsign{q}', data=json.dumps(payload), content_type='application/json')
        self.assertEqual(post('?token=x').status_code, 401)
        self.assertEqual(post('?token=s').status_code, 200)
        self.assertEqual(StatementSignature.objects.get().status, SignatureStatus.SIGNED)

    def test_webhook_signed_only_when_status_signed(self):
        self.send()
        self.assertEqual(self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'pending'}).status_code, 200)
        self.assertEqual(StatementSignature.objects.get().status, SignatureStatus.PENDING)
        signers = [{'token': 'sig1', 'status': 'signed', 'signed_at': '2026-12-02T14:30:00.000Z'}]
        r = self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'signed', 'signers': signers})
        self.assertEqual(r.json()['status'], 'processed')
        sig = StatementSignature.objects.get()
        self.assertEqual((sig.status, sig.signed_at), (SignatureStatus.SIGNED, datetime(2026, 12, 2, 14, 30, tzinfo=UTC)))

    def test_webhook_refused(self):
        self.send()
        self.webhook({'event_type': 'doc_refused', 'token': 'doc1', 'status': 'pending'})
        self.assertEqual(StatementSignature.objects.get().status, SignatureStatus.REFUSED)

    def test_webhook_after_revoke_is_ignored(self):
        self.send()
        self.revoke()
        for event in ('doc_signed', 'doc_refused'):
            r = self.webhook({'event_type': event, 'token': 'doc1', 'status': 'signed'})
            self.assertEqual((r.status_code, r.json()['status']), (200, 'ignored'))
        sig = StatementSignature.objects.get()
        self.assertEqual((sig.status, sig.signed_at), (SignatureStatus.REVOKED, None))

    def test_webhook_deleted_removes_only_pending_row(self):
        self.send()
        self.webhook({'event_type': 'doc_deleted', 'token': 'doc1', 'status': 'pending'})
        self.assertFalse(StatementSignature.objects.exists())
        self.send()
        self.webhook({'event_type': 'doc_refused', 'token': 'doc2', 'status': 'pending'})
        self.webhook({'event_type': 'doc_deleted', 'token': 'doc2', 'status': 'pending'})
        self.assertEqual(StatementSignature.objects.get().status, SignatureStatus.REFUSED)

    def test_webhook_unknown_token_ignored(self):
        r = self.webhook({'event_type': 'doc_signed', 'token': 'nope', 'status': 'signed', 'signers': []})
        self.assertEqual((r.status_code, r.json()['status']), (200, 'ignored'))

    def test_signed_file_only_after_signing(self):
        self.send()
        self.assertEqual(self.api('get', f'/commission/statement/signature/file?{self.params}').status_code, 400)
        self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'signed', 'signers': []})
        r = self.api('get', f'/commission/statement/signature/file?{self.params}')
        self.assertEqual((r.status_code, r.json()), (200, {'url': 'https://files.zapsign.com.br/doc1.pdf'}))
