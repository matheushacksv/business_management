import random
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.automations.graph import EXACT_TEMPLATE, context_value, empty, render_template, whatsapp_legacy_destination, whatsapp_sticker_ids
from apps.automations.models import AutomationSticker, RunStatus, Trigger
from apps.integrations import openwa, pipedrive_api
from apps.integrations.errors import RetryableIntegrationError
from apps.integrations.models import WhatsAppConfig
from apps.notifications.services import notify_admins_service, notify_users_service
from apps.tasks.models import Priority, Sector
from apps.tasks.services import create_task_service
from apps.users.models import User
from apps.users.permissions import CREATE, has_permission


def _due_date(days):
    return timezone.localdate() + timedelta(days=days)


def _required_text(value, label, max_length=None):
    value = value.strip()
    if not value:
        raise ValidationError(f'O campo “{label}” ficou vazio após preencher o modelo.')
    if max_length is not None and len(value) > max_length:
        raise ValidationError(f'O campo “{label}” excede {max_length} caracteres.')
    return value


def _task(run, params, render):
    user = run.automation.created_by
    if not user or not has_permission(user, 'tasks', CREATE):
        raise ValidationError('O autor da automação não pode criar tarefas.')
    sector = params.get('sector')
    if sector is not None and not Sector.objects.filter(pk=sector).exists():
        raise ValidationError('Setor da tarefa não encontrado.')
    assignee = params.get('assignee')
    if assignee is not None and not User.objects.filter(pk=assignee, is_active=True).exists():
        raise ValidationError('Responsável da tarefa não encontrado ou inativo.')
    days = params.get('due_in_days')
    task = create_task_service(
        user=user, title=_required_text(render(params['title']), 'Título', 200),
        description=render(params.get('description') or ''), sector_id=sector,
        priority=params.get('priority') or Priority.MEDIUM, assignee_id=assignee,
        due_date=_due_date(days) if days is not None else None,
        checklist=[_required_text(render(item), 'Item da lista de verificação', 300)
                   for item in params.get('checklist') or []],
    )
    return {'task_id': task.pk}


def _notify(params, render):
    fields = {
        'kind': 'automation',
        'title': _required_text(render(params['title']), 'Título', 160),
        'body': render(params.get('body') or ''),
    }
    if params.get('admins'):
        count = notify_admins_service(**fields)
    else:
        count = notify_users_service(user_ids=params['user_ids'], **fields)
    return {'recipients': count}


class WhatsAppStickerRetry(RetryableIntegrationError):
    def __init__(self, messages, *, session, chat_id, **sent):
        super().__init__(messages)
        self.destination = {'session': session, 'chat_id': chat_id}
        self.sent = sent


def _whatsapp(run, node_id, params, render):
    legacy = whatsapp_legacy_destination(params)
    target, phone = legacy or (params['target'], params.get('phone'))
    session = (params.get('session') or '').strip()
    if not session:
        config = WhatsAppConfig.get()
        preferred = config.signature_session if run.trigger == Trigger.CONTRACT_SIGNED else config.form_session
        session = preferred or config.form_session or config.signature_session
        if not session:
            raise ValidationError('Sessão do WhatsApp não configurada.')

    previous = run.steps.filter(node_id=node_id, status=RunStatus.FAILED).last()
    previous_output = previous.output if previous else {}
    sticker_ids = whatsapp_sticker_ids(params) or []
    # Pick once per run/node: a retry reuses the sticker chosen by the failed attempt.
    sticker_id = previous_output.get('sticker_id') if previous_output.get('sticker_id') in sticker_ids else None
    if sticker_id is None and sticker_ids:
        sticker_id = random.choice(sticker_ids)
    sticker_bytes = None
    sent = {}
    if sticker_id:
        sticker = AutomationSticker.objects.filter(pk=sticker_id).first()
        if sticker is None:
            raise ValidationError('Figurinha não encontrada.')
        sent = {'sticker_id': sticker.pk, 'sticker_name': sticker.name}
        with sticker.file.open('rb') as image:
            sticker_bytes = image.read()
    text = render(params.get('text') or '').strip()
    if not text and sticker_bytes is None:
        _required_text(text, 'Mensagem')

    destination = None
    if text and sticker_bytes is not None:
        destination = previous_output.get('whatsapp_text_destination')
    if destination:
        session, chat_id = destination['session'], destination['chat_id']
    else:
        if target == 'group':
            chat_id = params['group_id']
        else:
            if target == 'customer':
                phone = run.context['customer']['phone']
                if not phone:
                    raise ValidationError('O cliente da venda está sem telefone.')
            elif not legacy:
                phone = _required_text(render(phone), 'Telefone')
            chat_id = openwa.chat_id_for_phone(session, phone)
        if text:
            openwa.send_text(session, chat_id, text)
    if sticker_bytes is not None:
        try:
            openwa.send_sticker(session, chat_id, sticker_bytes)
        except RetryableIntegrationError as exc:
            if text:
                raise WhatsAppStickerRetry(exc.messages, session=session, chat_id=chat_id, **sent) from exc
            raise
    return sent


def _pipedrive(kind, deal_id, params, context, render):
    if kind == 'pipedrive.move_stage':
        return pipedrive_api.move_stage(deal_id=deal_id, stage_id=params['stage_id'], status=params.get('status'))
    if kind == 'pipedrive.add_note':
        return pipedrive_api.add_note(deal_id=deal_id, content=_required_text(render(params['content']), 'Conteúdo'))
    if kind == 'pipedrive.create_activity':
        return pipedrive_api.create_activity(
            deal_id=deal_id, subject=_required_text(render(params['subject']), 'Assunto'), type_key=params['type'],
            due_date=_due_date(params['due_in_days']), user_id=params.get('user_id'), note=render(params.get('note') or ''),
        )
    value = params['value']
    if isinstance(value, str):
        # Preserve lists and nulls from a single placeholder for typed Pipedrive fields.
        match = EXACT_TEMPLATE.fullmatch(value)
        actual = context_value(context, match[1]) if match else ''
        value = actual if actual is None or isinstance(actual, list) else render(value)
    return pipedrive_api.update_field(deal_id=deal_id, field_key=params['field_key'], value=value)


def execute_action(*, run, node_id, data):
    kind = data['action']
    # Optional fields may be blank in a canvas form.
    params = {key: value for key, value in data['params'].items() if key == 'value' or not empty(value)}

    def render(text):
        return render_template(text, context=run.context)

    if kind.startswith('pipedrive.'):
        deal_id = run.context['sale']['pipedrive_id']
        if not deal_id:
            return RunStatus.SKIPPED, {'reason': 'Venda sem deal do Pipedrive'}
        output = _pipedrive(kind, deal_id, params, run.context, render)
    elif kind == 'system.create_task':
        output = _task(run, params, render)
    elif kind == 'system.notify':
        output = _notify(params, render)
    else:
        output = _whatsapp(run, node_id, params, render)
    return RunStatus.SUCCEEDED, output
