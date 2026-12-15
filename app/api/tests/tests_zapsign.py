import base64
import io
import json
import urllib.error
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.utils import timezone

from api.tests.tests_commissions import Base
from apps.companies.models import Company
from apps.integrations.models import ZapSignConfig
from apps.sales import services
from apps.sales.models import ContractSignature, Sale, Salesperson, SignatureStatus, StatementSignature
from apps.users.models import Role, User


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
        signers = [{'token': 'sig1', 'status': 'signed', 'signed_at': '2026-12-02T14:30:00.000Z'}]
        self.assertEqual(self.webhook({'event_type': 'doc_signed', 'token': 'doc1', 'status': 'pending',
                                       'signers': signers}).status_code, 200)
        self.assertEqual(StatementSignature.objects.get().status, SignatureStatus.PENDING)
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


class ContractClientSignatureTests(Base):
    def setUp(self):
        super().setUp()
        ZapSignConfig.objects.create(pk=1, api_token='t', webhook_token='s')
        Sale.objects.filter(pk=self.sale.pk).update(contract_signed_at=None)
        self.sale.refresh_from_db()
        self.signature = ContractSignature.objects.create(
            sale=self.sale, doc_token='contract-doc', sign_url='https://app.zapsign.com.br/verificar/client-token',
            client_tokens=['client-token'], created_by=self.admin)
        patcher = patch('apps.integrations.zapsign.request')
        self.zapsign_request = patcher.start()
        self.addCleanup(patcher.stop)

    def webhook(self, payload):
        return self.client.post('/api/webhooks/zapsign', data=json.dumps(payload), content_type='application/json',
                                headers={'X-Zapsign-Secret': 's'})

    def test_legacy_signature_uses_the_sign_url_token(self):
        self.signature.client_tokens = []
        self.signature.save(update_fields=['client_tokens'])
        r = self.webhook({'event_type': 'doc_signed', 'token': 'contract-doc', 'status': 'pending', 'signers': [
            {'token': 'client-token', 'status': 'signed', 'signed_at': '2026-12-02T14:30:00.000Z'},
            {'token': 'contractor-token', 'status': 'new', 'signed_at': None},
        ]})
        self.assertEqual(r.json()['status'], 'processed')
        self.signature.refresh_from_db()
        self.assertEqual(self.signature.status, SignatureStatus.SIGNED)
        self.assertEqual(self.signature.signed_at, datetime(2026, 12, 2, 14, 30, tzinfo=UTC))
        self.assertEqual(Sale.objects.get(pk=self.sale.pk).contract_signed_at, self.signature.signed_at)

    def test_later_full_document_event_does_not_move_signed_at(self):
        client = {'token': 'client-token', 'status': 'signed', 'signed_at': '2026-12-02T14:30:00.000Z'}
        contractor = {'token': 'contractor-token', 'status': 'new', 'signed_at': None}
        self.webhook({'event_type': 'doc_signed', 'token': 'contract-doc', 'status': 'pending',
                      'signers': [client, contractor]})
        self.signature.refresh_from_db()
        original = self.signature.signed_at
        contractor.update(status='signed', signed_at='2026-12-05T18:00:00.000Z')
        r = self.webhook({'event_type': 'doc_signed', 'token': 'contract-doc', 'status': 'signed',
                          'signers': [client, contractor]})
        self.assertEqual(r.json()['status'], 'ignored')
        self.signature.refresh_from_db()
        self.assertEqual(self.signature.signed_at, original)
        self.assertEqual(Sale.objects.get(pk=self.sale.pk).contract_signed_at, original)

    def test_refresh_service_applies_the_rule_and_throttles(self):
        self.zapsign_request.return_value = {'signers': [
            {'token': 'client-token', 'status': 'new', 'signed_at': None}]}
        signature = services.refresh_contract_signature_service(user=self.admin, sale_id=self.sale.pk)
        self.assertEqual(signature.status, SignatureStatus.PENDING)
        self.assertIsNotNone(signature.checked_at)
        self.zapsign_request.return_value = {'signers': [
            {'token': 'client-token', 'status': 'signed', 'signed_at': '2026-12-02T14:30:00.000Z'}]}
        signature = services.refresh_contract_signature_service(user=self.admin, sale_id=self.sale.pk)
        self.assertEqual(signature.status, SignatureStatus.PENDING)
        self.assertEqual(self.zapsign_request.call_count, 1)  # the second call is inside the 60-second slot
        ContractSignature.objects.filter(pk=self.signature.pk).update(checked_at=timezone.now() - timedelta(seconds=61))
        signature = services.refresh_contract_signature_service(user=self.admin, sale_id=self.sale.pk)
        self.assertEqual(signature.status, SignatureStatus.SIGNED)
        self.assertEqual(signature.signed_at, datetime(2026, 12, 2, 14, 30, tzinfo=UTC))
        self.assertEqual(Sale.objects.get(pk=self.sale.pk).contract_signed_at, signature.signed_at)
        self.assertEqual(self.zapsign_request.call_count, 2)
        self.zapsign_request.assert_called_with('GET', '/docs/contract-doc/')

    def test_refresh_service_swallows_zapsign_errors(self):
        self.zapsign_request.side_effect = ValidationError('ZapSign indisponível')
        with self.assertLogs('apps.sales.services', level='ERROR'):
            signature = services.refresh_contract_signature_service(user=self.admin, sale_id=self.sale.pk)
        self.assertEqual(signature.status, SignatureStatus.PENDING)
        self.assertIsNotNone(signature.checked_at)
        self.assertIsNone(Sale.objects.get(pk=self.sale.pk).contract_signed_at)

    def test_sale_read_refreshes_the_pending_signature(self):
        self.zapsign_request.return_value = {'signers': [
            {'token': 'client-token', 'status': 'signed', 'signed_at': '2026-12-02T14:30:00.000Z'}]}
        r = self.api('get', f'/sale/{self.sale.pk}')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['contract_signature']['status'], 'signed')
        self.assertEqual(r.json()['contract_signed_at'], '2026-12-02T14:30:00Z')
        self.zapsign_request.assert_called_once_with('GET', '/docs/contract-doc/')

    def test_refresh_endpoint_ignores_throttle_and_checks_company_scope(self):
        self.signature.checked_at = timezone.now()
        self.signature.save(update_fields=['checked_at'])
        other_company = Company.objects.create(name='B', cnpj='11222333000181')
        outsider = User.objects.create_user(email='outside@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        outsider.companies.add(other_company)
        path = f'/sale/{self.sale.pk}/contract/signature/refresh'
        r = self.api('post', path, {}, user=outsider)
        self.assertEqual(r.status_code, 404)
        self.zapsign_request.assert_not_called()
        self.zapsign_request.return_value = {'signers': [
            {'token': 'client-token', 'status': 'signed', 'signed_at': '2026-12-02T14:30:00.000Z'}]}
        r = self.api('post', path, {})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['status'], 'signed')
        self.zapsign_request.assert_called_once_with('GET', '/docs/contract-doc/')

    def test_management_command_refreshes_recently_checked_pending_rows(self):
        self.signature.checked_at = timezone.now()
        self.signature.save(update_fields=['checked_at'])
        self.zapsign_request.return_value = {'signers': [
            {'token': 'client-token', 'status': 'signed', 'signed_at': '2026-12-02T14:30:00.000Z'}]}
        out = io.StringIO()
        call_command('refresh_contract_signatures', stdout=out)
        self.signature.refresh_from_db()
        self.assertEqual(self.signature.status, SignatureStatus.SIGNED)
        self.assertIn('checked: 1; signed: 1', out.getvalue())
