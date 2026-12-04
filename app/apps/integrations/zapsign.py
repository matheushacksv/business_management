"""ZapSign: e-signature of the monthly commission statement (one document per salesperson + month) and of the sale
contract (one per sale); the webhook
(configured once in the ZapSign panel) reports when it is signed or refused.
"""

import datetime as dt
import hmac
import json
import urllib.error
import urllib.request

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
import pghistory

from apps.integrations.models import ZapSignConfig
from apps.sales.models import ContractSignature, Sale, SignatureStatus, StatementSignature

BASE_URL = {True: 'https://sandbox.api.zapsign.com.br/api/v1', False: 'https://api.zapsign.com.br/api/v1'}


def check_configured(config: ZapSignConfig | None = None) -> None:
    if not (config or ZapSignConfig.get()).api_token:
        raise ValidationError('ZapSign não configurado')


# HTTP

def request(method: str, path: str, body: dict | None = None, config: ZapSignConfig | None = None) -> dict:
    config = config or ZapSignConfig.get()
    check_configured(config)
    req = urllib.request.Request(BASE_URL[config.sandbox] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None, headers={
        'Authorization': f'Bearer {config.api_token}', 'Content-Type': 'application/json',
        'User-Agent': 'gestao-empresarial',
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read() or b'{}')
        except ValueError:
            data = {}
        message = (data.get('detail') or data.get('message')) if isinstance(data, dict) else None
        raise ValidationError(f'ZapSign: {message or f"HTTP {e.code}"}', code=e.code)
    except (urllib.error.URLError, TimeoutError) as e:
        raise ValidationError(f'ZapSign indisponível: {getattr(e, "reason", e)}')


# Webhook

def authenticate(secret: str | None) -> bool:
    expected = ZapSignConfig.get().webhook_token
    return bool(expected) and bool(secret) and hmac.compare_digest(secret.encode(), expected.encode())


def _signed_at(payload: dict) -> dt.datetime:
    stamps = []
    for signer in payload.get('signers') or []:
        try:
            stamp = dt.datetime.fromisoformat(signer.get('signed_at') or '')
        except (TypeError, ValueError):
            continue
        stamps.append(timezone.make_aware(stamp) if timezone.is_naive(stamp) else stamp)
    return max(stamps, default=timezone.now())


def receive_event_service(payload: dict) -> dict:
    token = payload.get('token')
    signature = next((found for model in (StatementSignature, ContractSignature)
                      if token and (found := model.objects.filter(doc_token=token).first())), None)
    if signature is None:
        return {'status': 'ignored', 'message': 'Documento desconhecido'}
    if signature.status == SignatureStatus.REVOKED:  # a late event of a revoked document changes nothing
        return {'status': 'ignored', 'message': 'Documento revogado'}
    event = payload.get('event_type')
    with transaction.atomic(), pghistory.context(source='zapsign'):
        if event == 'doc_signed' and payload.get('status') == 'signed':
            signature.status = SignatureStatus.SIGNED
            signature.signed_at = _signed_at(payload)
            signature.save(update_fields=['status', 'signed_at'])
            if isinstance(signature, ContractSignature):
                Sale.objects.filter(pk=signature.sale_id).update(contract_signed_at=signature.signed_at)
            return {'status': 'processed', 'message': 'Assinado'}
        if event == 'doc_refused':
            signature.status = SignatureStatus.REFUSED
            signature.save(update_fields=['status'])
            return {'status': 'processed', 'message': 'Recusado'}
        if event == 'doc_deleted' and signature.status == SignatureStatus.PENDING:
            signature.delete()
            return {'status': 'processed', 'message': 'Removido no ZapSign'}
    return {'status': 'ignored', 'message': f'Evento {event} sem efeito'}
