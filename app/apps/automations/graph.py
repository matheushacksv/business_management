import datetime as dt
import math
import operator
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from graphlib import CycleError, TopologicalSorter

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.automations.catalog import ACTIONS, FIELDS, OPERATORS_BY_TYPE
from apps.automations.models import AutomationSticker, NodeType, Trigger


WAIT_UNITS = ('minutes', 'hours', 'days')
TEMPLATE = re.compile(r'{{\s*([\w.]+)\s*}}')
EXACT_TEMPLATE = re.compile(r'\s*' + TEMPLATE.pattern + r'\s*')
COMPARISONS = {
    'eq': operator.eq, 'neq': operator.ne, 'gt': operator.gt, 'gte': operator.ge,
    'lt': operator.lt, 'lte': operator.le,
}


def empty(value):
    return value is None or value == '' or value == []


def _finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _valid_id(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 255 and '\x00' not in value


def _number(value):
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, str) and ',' in value:
        value = value.removeprefix('R$').strip().replace('.', '').replace(',', '.')
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError
    return result


def _coerce(value, kind):
    if kind == 'number':
        return _number(value)
    if kind == 'date':
        return dt.date.fromisoformat(value)
    if kind == 'datetime':
        stamp = dt.datetime.fromisoformat(value)
        return timezone.make_aware(stamp) if timezone.is_naive(stamp) else stamp
    if kind == 'text' and isinstance(value, str):
        return value
    if kind == 'list' and isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    raise ValueError


def _validate_rule(rule, *, complete):
    if not isinstance(rule, dict):
        raise ValidationError('Regra da condição inválida.')
    field, op = rule.get('field'), rule.get('op')
    if not complete and (empty(field) or empty(op)):
        return
    if not isinstance(field, str) or field not in FIELDS:
        raise ValidationError('Selecione um campo válido para a condição.')
    kind = FIELDS[field][1]
    if op not in OPERATORS_BY_TYPE[kind]:
        raise ValidationError(f'Operador inválido para o campo {field}.')
    if op in ('empty', 'not_empty'):
        return
    value = rule.get('value')
    if not complete and empty(value):
        return
    try:
        _coerce(value, 'text' if op == 'contains' else kind)
    except (TypeError, ValueError, InvalidOperation, OverflowError):
        raise ValidationError(f'Valor inválido para a condição do campo {field}.')


def _condition_rules(data, *, complete):
    keys = [key for key in ('all', 'any') if key in data]
    if not keys and not complete:
        return
    if len(keys) != 1 or not isinstance(rules := data[keys[0]], list):
        raise ValidationError('Use uma lista de regras em “todas” ou “qualquer”.')
    if complete and not rules:
        raise ValidationError('Adicione pelo menos uma regra à condição.')
    for rule in rules:
        _validate_rule(rule, complete=complete)


def _positive_id(value):
    return type(value) is int and 0 < value <= 2**63 - 1


def _valid_param(value, spec):
    kind = spec['type']
    if kind == 'number':
        if type(value) is not int:
            return False
        try:
            timezone.localdate() + dt.timedelta(days=value)
        except OverflowError:
            return False
        return True
    if kind in ('stage', 'pipedrive_user', 'user', 'sector'):
        return _positive_id(value)
    if kind == 'stickers':
        return isinstance(value, list) and len(value) <= 50 and len(set(value)) == len(value) and all(
            _positive_id(item) for item in value)
    if kind == 'whatsapp_session':
        return _valid_id(value) and value == value.strip()
    if kind == 'whatsapp_group':
        return _valid_id(value) and re.fullmatch(r'[^@\s]+@g\.us', value) is not None
    if kind == 'users':
        return isinstance(value, list) and all(_positive_id(item) for item in value)
    if kind == 'checklist':
        return isinstance(value, list) and len(value) <= 32768 and all(
            isinstance(item, str) and 0 < len(item.strip()) <= 300 for item in value)
    if kind == 'boolean':
        return type(value) is bool
    if kind == 'select':
        return any(item['value'] == value for item in spec['options'])
    return isinstance(value, str)


def whatsapp_legacy_destination(params):
    to = params.get('to')
    if empty(params.get('target')) and isinstance(to, str) and (to := to.strip()):
        return ('customer', None) if to == 'customer' else ('phone', to)
    return None


def whatsapp_sticker_ids(params):
    """Sticker ids of a WhatsApp action; the legacy single `sticker_id` counts as a one-item list.
    Returns None when the stored value is malformed."""
    ids = params.get('sticker_ids')
    if empty(ids):
        legacy = params.get('sticker_id')
        ids = [] if empty(legacy) else [legacy]
    if not isinstance(ids, list) or not all(_positive_id(item) for item in ids):
        return None
    return ids


def _action_data(data, *, complete):
    kind = data.get('action')
    if not complete and empty(kind):
        return
    if not isinstance(kind, str) or kind not in ACTIONS:
        raise ValidationError('Selecione um tipo de ação válido.')
    params = data.get('params', {})
    if not isinstance(params, dict):
        raise ValidationError('Os parâmetros da ação devem ser um objeto.')
    legacy = whatsapp_legacy_destination(params) if kind == 'system.whatsapp' else None
    if legacy:
        target, phone = legacy
        params = {**params, 'target': target, 'phone': phone}
    for spec in ACTIONS[kind][1]:
        if any(params.get(key) != expected for key, expected in spec.get('visible_if', {}).items()):
            continue
        key, label = spec['key'], spec['label']
        value = params.get(key)
        if key == 'value' and key in params and not isinstance(value, str):
            if value is None or type(value) is bool or _finite_number(value):
                continue
            if isinstance(value, list) and all(_positive_id(item) for item in value):
                continue
            raise ValidationError(f'Valor inválido para o parâmetro “{label}”.')
        blank = empty(value) or (kind == 'system.whatsapp' and isinstance(value, str) and not value.strip())
        if blank and not (key == 'value' and value == ''):
            if complete and spec['required'] and not (legacy and key == 'session'):
                raise ValidationError(f'Informe o parâmetro “{label}”.')
            continue
        if not _valid_param(value, spec):
            raise ValidationError(f'Valor inválido para o parâmetro “{label}”.')
        if complete and spec['type'] in ('text', 'template', 'checklist'):
            for item in value if isinstance(value, list) else [value]:
                for field in TEMPLATE.findall(item):
                    if field not in FIELDS:
                        raise ValidationError(f'Campo de modelo desconhecido: {field}.')
    if kind == 'system.notify' and complete and bool(params.get('admins')) == bool(params.get('user_ids')):
        raise ValidationError('Selecione os usuários ou os administradores para a notificação.')
    if kind == 'system.whatsapp':
        sticker_ids = whatsapp_sticker_ids(params)
        if not isinstance(sticker_ids, list):
            raise ValidationError('Valor inválido para o parâmetro “Figurinhas”.')
        if complete and not (str(params.get('text') or '').strip() or sticker_ids):
            raise ValidationError('Informe uma mensagem ou selecione uma figurinha.')
        return sticker_ids
    return []


def validate_graph(*, graph, trigger, active, lock_stickers=False):
    if trigger not in Trigger.values:
        raise ValidationError('Gatilho inválido.')
    if not isinstance(graph, dict) or not isinstance(graph.get('nodes'), list) or not isinstance(graph.get('edges'), list):
        raise ValidationError('O fluxo deve conter listas de nós e conexões.')
    nodes = {}
    sticker_ids = set()
    root = None
    for node in graph['nodes']:
        if not isinstance(node, dict) or not _valid_id(node.get('id')):
            raise ValidationError('Cada nó deve ter um identificador válido.')
        node_id, kind = node['id'], node.get('type')
        if node_id in nodes:
            raise ValidationError('Os identificadores dos nós devem ser únicos.')
        if kind not in NodeType.values:
            raise ValidationError('Tipo de nó inválido.')
        position, data = node.get('position'), node.get('data')
        if not isinstance(position, dict) or not all(_finite_number(position.get(axis)) for axis in ('x', 'y')):
            raise ValidationError('Posição de nó inválida.')
        if not isinstance(data, dict):
            raise ValidationError('Os dados do nó devem ser um objeto.')
        nodes[node_id] = node
        if kind == NodeType.TRIGGER:
            if root is not None:
                raise ValidationError('O fluxo deve ter um único gatilho.')
            root = node_id
            if data.get('trigger') != trigger and (active or not empty(data.get('trigger'))):
                raise ValidationError('O gatilho do nó deve corresponder ao gatilho da automação.')
        elif kind == NodeType.CONDITION:
            _condition_rules(data, complete=active)
        elif kind == NodeType.WAIT:
            amount, unit = data.get('amount'), data.get('unit')
            if not empty(unit) and unit not in WAIT_UNITS:
                raise ValidationError('Selecione uma unidade de espera válida.')
            if not empty(amount):
                if not _finite_number(amount) or not 0 < amount:
                    raise ValidationError('Informe um tempo de espera válido.')
                if unit in WAIT_UNITS:
                    try:
                        timezone.now() + dt.timedelta(**{unit: amount})
                    except OverflowError:
                        raise ValidationError('Informe um tempo de espera válido.') from None
            elif active:
                raise ValidationError('Informe o tempo de espera.')
            if active and empty(unit):
                raise ValidationError('Selecione uma unidade de espera.')
        else:
            sticker_ids.update(_action_data(data, complete=active) or ())

    if sticker_ids:
        stickers = AutomationSticker.objects.filter(pk__in=sticker_ids).order_by('pk')
        if lock_stickers:
            stickers = stickers.select_for_update()
        if set(stickers.values_list('pk', flat=True)) != sticker_ids:
            raise ValidationError('Figurinha não encontrada.')

    outgoing = defaultdict(list)
    sorter = TopologicalSorter({node_id: () for node_id in nodes})
    edge_ids = set()
    for edge in graph['edges']:
        if not isinstance(edge, dict) or not _valid_id(edge.get('id')) or edge['id'] in edge_ids:
            raise ValidationError('Cada conexão deve ter um identificador único e válido.')
        edge_ids.add(edge['id'])
        source, target, handle = edge.get('source'), edge.get('target'), edge.get('sourceHandle')
        if not _valid_id(source) or not _valid_id(target) or source not in nodes or target not in nodes:
            raise ValidationError('Cada conexão deve ligar dois nós existentes.')
        if target == root:
            raise ValidationError('O nó de gatilho não pode receber conexões.')
        if nodes[source]['type'] == NodeType.CONDITION:
            if handle not in ('yes', 'no') and (active or handle is not None):
                raise ValidationError('Selecione a saída “Sim” ou “Não” da condição.')
        elif handle is not None:
            raise ValidationError('Somente condições podem conectar saídas “Sim” ou “Não”.')
        outgoing[source].append(target)
        sorter.add(target, source)
    try:
        tuple(sorter.static_order())
    except CycleError:
        raise ValidationError('O fluxo não pode conter ciclos.')

    if active:
        if root is None:
            raise ValidationError('Adicione um gatilho à automação.')
        pending = [root]
        connected = {root}
        while pending:
            for target in outgoing[pending.pop()]:
                if target not in connected:
                    connected.add(target)
                    pending.append(target)
        if connected != nodes.keys():
            raise ValidationError('Conecte todos os nós ao gatilho antes de ativar o fluxo.')
    return root


def snapshot_sale(*, sale):
    return {
        'sale': {
            'id': sale.pk, 'amount': str(sale.amount), 'date': sale.date.isoformat(),
            'plan': getattr(sale.plan, 'name', None), 'product': getattr(sale.product, 'name', None),
            'payment_method': sale.payment_method, 'installments_count': sale.installments_count,
            'company': sale.company.name, 'salesperson': getattr(sale.salesperson, 'name', None),
            'add_ons': list(sale.add_ons.values_list('name', flat=True)), 'pipedrive_id': sale.pipedrive_id,
        },
        'customer': {field: getattr(sale.contact, field, None) for field in ('name', 'email', 'phone', 'document')},
        'contract': {'signed_at': sale.contract_signed_at.isoformat() if sale.contract_signed_at else None},
    }


def context_value(context, field):
    group, key = field.split('.', 1)
    return context[group][key]


def _rule_matches(context, rule):
    field, op = rule['field'], rule['op']
    actual = context_value(context, field)
    if op == 'empty':
        return empty(actual)
    if op == 'not_empty':
        return not empty(actual)
    expected = rule['value']
    kind = FIELDS[field][1]
    if op == 'contains':
        return actual is not None and expected in actual
    if actual is None:
        return op == 'neq'
    return COMPARISONS[op](_coerce(actual, kind), _coerce(expected, kind))


def condition_matches(context, data):
    if 'all' in data:
        return all(_rule_matches(context, rule) for rule in data['all'])
    return any(_rule_matches(context, rule) for rule in data['any'])


def render_template(value, *, context):
    def replace(match):
        field = match[1]
        result = context_value(context, field)
        if result is None:
            return ''
        if field == 'sale.amount':
            from apps.sales.statement_pdf import money  # sales services dispatch automation triggers
            return money(_number(result))
        if isinstance(result, list):
            return ', '.join(result)
        return str(result)

    return TEMPLATE.sub(replace, value)
