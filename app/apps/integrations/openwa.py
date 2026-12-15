"""OpenWA (self-hosted WhatsApp gateway): sessions, groups, and text and sticker delivery.
API: POST /api/sessions/{session}/messages/send-text {chatId, text} and GET /api/sessions/{session}/contacts/check/{number}
(`{exists, whatsappId}`), header `X-API-Key`. Chat ids: `<digits>@c.us` (person), `<id>@g.us` (group)."""

import base64
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException

from django.core.cache import cache
from django.core.exceptions import ValidationError

from apps.integrations.errors import RetryableIntegrationError
from apps.integrations.models import WhatsAppConfig

TIMEOUT = 20


def _request(config: WhatsAppConfig, method: str, session: str | None, path: str, body: dict | None = None) -> dict | list:
    if not (config.base_url and config.api_key):
        raise ValidationError('WhatsApp não configurado')
    if session == '' or (session is None and path):
        raise ValidationError('Sessão do WhatsApp não configurada')
    url = f'{config.base_url.rstrip("/")}/api/sessions'
    if session is not None:
        url += '/' + urllib.parse.quote(session, safe='')
    url += path
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None, headers={
        'X-API-Key': config.api_key, 'Content-Type': 'application/json', 'User-Agent': 'gestao-empresarial'})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read() or b'{}')
        except ValueError:
            data = {}
        message = data.get('message') if isinstance(data, dict) else None
        if isinstance(message, list):  # Nest validation errors
            message = '; '.join(map(str, message))
        cls = RetryableIntegrationError if e.code in (408, 429) or e.code >= 500 else ValidationError
        raise cls(f'WhatsApp: {message or f"HTTP {e.code}"}')
    except (OSError, HTTPException) as e:
        raise RetryableIntegrationError(f'WhatsApp indisponível: {getattr(e, "reason", e)}')
    except ValueError as e:
        raise ValidationError(f'WhatsApp indisponível: {getattr(e, "reason", e)}')


def send_text(session: str, chat_id: str, text: str) -> None:
    _request(WhatsAppConfig.get(), 'POST', session, '/messages/send-text', {'chatId': chat_id, 'text': text})


def send_sticker(session: str, chat_id: str, webp_bytes: bytes) -> None:
    _request(WhatsAppConfig.get(), 'POST', session, '/messages/send-sticker', {
        'chatId': chat_id, 'base64': base64.b64encode(webp_bytes).decode('ascii'), 'mimetype': 'image/webp',
    })


def _list(config, session, path):
    items = _request(config, 'GET', session, path)
    if not isinstance(items, list) or any(not isinstance(item, dict) or not item.get('id') for item in items):
        raise ValidationError('O WhatsApp retornou uma lista inválida.')
    return items


def list_sessions() -> list[dict]:
    return _list(WhatsAppConfig.get(), None, '')


def list_groups(session: str) -> list[dict]:
    config = WhatsAppConfig.get()
    fingerprint = hashlib.sha256(json.dumps([config.base_url, config.api_key, session]).encode()).hexdigest()
    return cache.get_or_set(f'openwa:groups:{fingerprint}', lambda: _list(config, session, '/groups'), 300)


def _digits(phone: str) -> str:
    """Brazilian number with the country code: 55 + DDD + number."""
    digits = re.sub(r'\D', '', phone)
    return digits if digits.startswith('55') and len(digits) >= 12 else '55' + digits.lstrip('0')


def chat_id_for_phone(session: str, phone: str) -> str:
    """The WhatsApp id of a Brazilian number. Old numbers exist with and without the 9th digit: the one WhatsApp knows
    is asked (check endpoint) and used."""
    number = _digits(phone)
    if not 12 <= len(number) <= 13:
        raise ValidationError(f'Telefone inválido: {phone}')
    ddd, local = number[2:4], number[4:]
    candidates = [number, f'55{ddd}9{local}' if len(local) == 8 else f'55{ddd}{local[1:]}' if len(local) == 9 and local[0] == '9' else '']
    config = WhatsAppConfig.get()
    for candidate in filter(None, dict.fromkeys(candidates)):
        found = _request(config, 'GET', session, f'/contacts/check/{candidate}')
        if found.get('exists') and found.get('whatsappId'):
            return found['whatsappId']
    raise ValidationError(f'O número {phone} não tem WhatsApp')
