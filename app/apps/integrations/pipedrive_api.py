"""Outbound Pipedrive REST calls. The inbound webhook uses separate credentials."""

import datetime as dt
import hashlib
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from urllib import error, parse, request

import simplejson as json
from django.core.cache import cache
from django.core.exceptions import ValidationError

from apps.integrations.errors import RetryableIntegrationError
from apps.integrations.models import PipedriveConfig


DOMAIN = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
CUSTOM_KEY = re.compile(r'[a-f0-9]{40}')
CACHE_SECONDS = 300
STANDARD_ALIASES = {'user_id': 'owner_id', 'label': 'label_ids'}


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def normalize_domain(domain):
    domain = domain.strip().lower().removeprefix('https://').rstrip('/').removesuffix('.pipedrive.com')
    if domain and not DOMAIN.fullmatch(domain):
        raise ValidationError('Informe um domínio válido do Pipedrive.')
    return domain


def _configured():
    config = PipedriveConfig.get()
    if not config.api_token or not config.company_domain:
        raise ValidationError('Configure o domínio e o token da API do Pipedrive.')
    normalize_domain(config.company_domain)
    return config


def _read_failure(exc):
    try:
        return json.loads(exc.read() or b'{}')
    except (ValueError, OSError, HTTPException):
        return {}


def _error_message(data, config, fallback):
    detail = (data.get('error') or data.get('message')) if isinstance(data, dict) else None
    return str(detail or fallback).replace(config.api_token, '***')


def _request(config, method, path, *, params=None, body=None):
    url = f'https://{normalize_domain(config.company_domain)}.pipedrive.com/api/{path}'
    if params:
        url += '?' + parse.urlencode(params)
    req = request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None, headers={
        'X-API-Token': config.api_token, 'Content-Type': 'application/json', 'User-Agent': 'gestao-empresarial',
    })
    try:
        with request.build_opener(_NoRedirect).open(req, timeout=30) as response:
            data = json.loads(response.read())
    except error.HTTPError as exc:
        cls = RetryableIntegrationError if exc.code in (408, 429) or exc.code >= 500 else ValidationError
        message = _error_message(_read_failure(exc), config, f'HTTP {exc.code}')
        raise cls(f'Pipedrive: {message}', code=str(exc.code)) from None
    except (OSError, HTTPException):
        raise RetryableIntegrationError('Pipedrive indisponível. Tente novamente.') from None
    except ValueError:
        raise ValidationError('Resposta inválida do Pipedrive.') from None
    if not isinstance(data, dict) or data.get('success') is not True:
        message = _error_message(data, config, 'Resposta inválida.')
        raise ValidationError(f'Pipedrive: {message}')
    return data


def _get_all(config, path, *, paginated=True):
    rows = []
    params = {'limit': 500} if paginated else {}
    while True:
        response = _request(config, 'GET', path, params=params)
        rows.extend(response.get('data') or [])
        extra = response.get('additional_data') or {}
        if cursor := extra.get('next_cursor'):
            if params.get('cursor') == cursor:
                raise ValidationError('Paginação inválida do Pipedrive.')
            params['cursor'] = cursor
            continue
        pagination = extra.get('pagination') or {}
        if pagination.get('more_items_in_collection'):
            start = pagination.get('next_start')
            if not isinstance(start, int) or start <= params.get('start', -1):
                raise ValidationError('Paginação inválida do Pipedrive.')
            params['start'] = start
            continue
        return rows


def _cached(config, name, loader):
    fingerprint = hashlib.sha256(f'{config.company_domain}:{config.api_token}'.encode()).hexdigest()
    return cache.get_or_set(f'pipedrive:{fingerprint}:{name}', loader, CACHE_SECONDS)


def stages():
    config = _configured()

    def load():
        pipelines = _get_all(config, 'v2/pipelines')
        stages_by_pipeline = defaultdict(list)
        stages = _get_all(config, 'v2/stages')
        for stage in sorted(stages, key=lambda item: (item['order_nr'], item['id'])):
            stages_by_pipeline[stage['pipeline_id']].append({'id': stage['id'], 'name': stage['name']})
        return [{'id': pipe['id'], 'name': pipe['name'], 'stages': stages_by_pipeline[pipe['id']]}
                for pipe in pipelines]

    return _cached(config, 'stages', load)


def deal_fields(config=None):
    config = config or _configured()

    def load():
        return [{
            'key': field.get('field_code') or field['key'],
            'name': field.get('field_name') or field['name'],
            'field_type': field['field_type'],
            'options': [{'id': option['id'], 'label': option['label']} for option in field.get('options') or []],
        } for field in _get_all(config, 'v2/dealFields')]

    return _cached(config, 'deal-fields', load)


def activity_types():
    config = _configured()
    return _cached(config, 'activity-types', lambda: [
        {'key': item['key_string'], 'name': item['name']}
        for item in _get_all(config, 'v1/activityTypes', paginated=False)
        if item.get('active_flag', True)
    ])


def users():
    config = _configured()
    return _cached(config, 'users', lambda: [
        {'id': item['id'], 'name': item['name']}
        for item in _get_all(config, 'v1/users', paginated=False)
        if item.get('active_flag', True)
    ])


def _mutation(method, path, body, *, config=None):
    result = _request(config or _configured(), method, path, body=body).get('data') or {}
    return {'id': result['id']} if result.get('id') is not None else {}


def move_stage(*, deal_id, stage_id, status=None):
    body = {'stage_id': stage_id}
    if status:
        body['status'] = status
    return _mutation('PATCH', f'v2/deals/{deal_id}', body)


def add_note(*, deal_id, content):
    return _mutation('POST', 'v1/notes', {'deal_id': deal_id, 'content': content})


def create_activity(*, deal_id, subject, type_key, due_date, user_id=None, note=None):
    body = {'deal_id': deal_id, 'subject': subject, 'type': type_key, 'due_date': due_date.isoformat()}
    if user_id:
        body['owner_id'] = user_id
    if note:
        body['note'] = note
    return _mutation('POST', 'v2/activities', body)


def _decimal(value):
    value = str(value).strip().removeprefix('R$').strip()
    if ',' in value:
        value = value.replace('.', '').replace(',', '.')
    result = Decimal(value)
    if not result.is_finite():
        raise ValueError
    return result


def _option(field, value):
    value = str(value).strip().casefold()
    for option in field['options']:
        if value in (str(option['id']), option['label'].casefold()):
            return option['id']
    if value.isascii() and value.isdecimal() and not field['options']:
        return int(value)
    raise ValueError


def _typed_value(field, value, *, custom, key):
    kind = field['field_type']
    if value is None:
        return None
    if kind in ('double', 'numeric', 'monetary'):
        amount = _decimal(value)
        return {'value': amount, 'currency': 'BRL'} if custom and kind == 'monetary' else amount
    if kind in ('int', 'integer', 'user', 'org', 'people'):
        return int(value)
    if kind == 'date':
        return dt.date.fromisoformat(value).isoformat()
    if kind == 'time':
        return dt.time.fromisoformat(value).isoformat()
    if kind == 'set' or key == 'label_ids':
        values = value if isinstance(value, list) else str(value).split(',')
        return list(dict.fromkeys(_option(field, item) for item in values)) if value else None
    if kind == 'enum':
        if not custom and key in ('status', 'currency'):
            return str(value)
        return _option(field, value)
    if kind in ('bool', 'boolean'):
        normalized = str(value).casefold()
        if normalized in ('true', '1'):
            return True
        if normalized in ('false', '0'):
            return False
        raise ValueError
    return value


def update_field(*, deal_id, field_key, value):
    config = _configured()
    key = STANDARD_ALIASES.get(field_key, field_key)
    field = next((field for field in deal_fields(config) if field['key'] in (key, field_key)), None)
    if field is None:
        raise ValidationError('Campo do negócio não encontrado no Pipedrive.')
    custom = bool(CUSTOM_KEY.fullmatch(key))
    try:
        value = _typed_value(field, value, custom=custom, key=key)
    except (ValueError, TypeError, InvalidOperation, OverflowError):
        raise ValidationError(f'Valor inválido para o campo “{field["name"]}” do Pipedrive.') from None
    body = {'custom_fields': {key: value}} if custom else {key: value}
    return _mutation('PATCH', f'v2/deals/{deal_id}', body, config=config)
