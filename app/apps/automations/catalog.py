"""Action editor fields and validation rules.

`visible_if` lists parameter values that must all match for a field to apply.
`depends_on` names the parameter that supplies the context for a field's choices.
"""

from apps.automations.models import Trigger
from apps.tasks.models import Priority


FIELDS = {
    'sale.id': ('ID da venda', 'number'),
    'sale.amount': ('Valor da venda', 'number'),
    'sale.date': ('Data da venda', 'date'),
    'sale.plan': ('Plano', 'text'),
    'sale.product': ('Produto', 'text'),
    'sale.payment_method': ('Forma de pagamento', 'text'),
    'sale.installments_count': ('Número de parcelas', 'number'),
    'sale.company': ('Empresa', 'text'),
    'sale.salesperson': ('Vendedor', 'text'),
    'sale.add_ons': ('Adicionais', 'list'),
    'sale.pipedrive_id': ('ID do negócio no Pipedrive', 'number'),
    'customer.name': ('Nome do cliente', 'text'),
    'customer.email': ('E-mail do cliente', 'text'),
    'customer.phone': ('Telefone do cliente', 'text'),
    'customer.document': ('CPF/CNPJ do cliente', 'text'),
    'contract.signed_at': ('Data de assinatura do contrato', 'datetime'),
}
OPERATORS = dict(eq='É igual a', neq='É diferente de', gt='Maior que', gte='Maior ou igual a',
                 lt='Menor que', lte='Menor ou igual a', contains='Contém', empty='Está vazio',
                 not_empty='Está preenchido')
OPERATORS_BY_TYPE = {
    kind: ('eq', 'neq', 'empty', 'not_empty', *extra)
    for kind, extra in {
        'text': ('contains',), 'list': ('contains',),
        'number': ('gt', 'gte', 'lt', 'lte'), 'date': ('gt', 'gte', 'lt', 'lte'),
        'datetime': ('gt', 'gte', 'lt', 'lte'),
    }.items()
}


def _param(key, label, type_, required=False, *, options=(), visible_if=None, depends_on=None):
    spec = {'key': key, 'label': label, 'type': type_, 'required': required}
    if options:
        spec['options'] = [{'value': value, 'label': label} for value, label in options]
    if visible_if:
        spec['visible_if'] = visible_if
    if depends_on:
        spec['depends_on'] = depends_on
    return spec


ACTIONS = {
    'pipedrive.move_stage': ('Mover etapa no Pipedrive', (
        _param('stage_id', 'Etapa', 'stage', True),
        _param('status', 'Situação', 'select', options=[('won', 'Ganho')]),
    )),
    'pipedrive.add_note': ('Adicionar nota no Pipedrive', (
        _param('content', 'Conteúdo', 'template', True),
    )),
    'pipedrive.create_activity': ('Criar atividade no Pipedrive', (
        _param('subject', 'Assunto', 'template', True),
        _param('type', 'Tipo de atividade', 'activity_type', True),
        _param('due_in_days', 'Prazo em dias', 'number', True),
        _param('user_id', 'Responsável no Pipedrive', 'pipedrive_user'),
        _param('note', 'Nota', 'template'),
    )),
    'pipedrive.update_field': ('Atualizar campo no Pipedrive', (
        _param('field_key', 'Campo do negócio', 'deal_field', True),
        _param('value', 'Valor', 'template', True),
    )),
    'system.create_task': ('Criar tarefa', (
        _param('title', 'Título', 'template', True),
        _param('description', 'Descrição', 'template'),
        _param('sector', 'Setor', 'sector'),
        _param('priority', 'Prioridade', 'select', options=Priority.choices),
        _param('assignee', 'Responsável', 'user'),
        _param('due_in_days', 'Prazo em dias', 'number'),
        _param('checklist', 'Lista de verificação', 'checklist'),
    )),
    'system.notify': ('Enviar notificação', (
        _param('title', 'Título', 'template', True),
        _param('body', 'Mensagem', 'template'),
        _param('user_ids', 'Usuários', 'users'),
        _param('admins', 'Administradores', 'boolean'),
    )),
    'system.whatsapp': ('Enviar WhatsApp', (
        _param('session', 'Número do WhatsApp', 'whatsapp_session', True),
        _param('target', 'Destino', 'select', True, options=[('customer', 'Cliente'), ('phone', 'Telefone'), ('group', 'Grupo')]),
        _param('phone', 'Telefone', 'template', True, visible_if={'target': 'phone'}),
        _param('group_id', 'Grupo', 'whatsapp_group', True, visible_if={'target': 'group'}, depends_on='session'),
        _param('text', 'Mensagem', 'template'),
        _param('sticker_ids', 'Figurinhas', 'stickers'),
    )),
}


def catalog_data():
    return {
        'triggers': [{'key': value, 'label': label} for value, label in Trigger.choices],
        'fields': [{'name': name, 'label': label, 'type': kind} for name, (label, kind) in FIELDS.items()],
        'operators': {
            kind: [{'key': op, 'label': OPERATORS[op]} for op in ops]
            for kind, ops in OPERATORS_BY_TYPE.items()
        },
        'actions': [{'key': key, 'label': label, 'params': list(params)}
                    for key, (label, params) in ACTIONS.items()],
    }
