from io import BytesIO
from uuid import uuid4

import pghistory
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from PIL import Image, ImageOps

from apps.automations.catalog import catalog_data
from apps.automations.graph import snapshot_sale, validate_graph
from apps.automations.models import Automation, AutomationRun, AutomationSticker, NodeType
from apps.automations.runner import run_automation
from apps.automations.triggers import run_defaults
from apps.companies.services import list_companies_service
from apps.integrations import openwa, pipedrive_api
from apps.sales.models import Sale
from apps.users.permissions import CHANGE, CREATE, DELETE, VIEW, check_permission


MODULE = 'automations'
STICKER_MAX_BYTES = 2 * 1024 * 1024
STICKER_FORMATS = ('PNG', 'JPEG', 'GIF', 'WEBP')


def _check(user, action):
    check_permission(user, MODULE, action)


def _get(queryset, pk, message):
    try:
        return queryset.get(pk=pk)
    except queryset.model.DoesNotExist:
        raise queryset.model.DoesNotExist(message) from None


def _automation_scope(user):
    queryset = Automation.objects.all()
    return queryset if user.is_admin else queryset.filter(company__in=list_companies_service(user=user))


def _run_scope(user, queryset):
    return queryset if user.is_admin else queryset.filter(sale__company__in=list_companies_service(user=user))


def _validate(user, *, name, company_id, active, trigger, graph):
    if not name.strip() or len(name) > 160:
        raise ValidationError('Informe um nome de até 160 caracteres.')
    if company_id is None and not user.is_admin:
        raise PermissionDenied('Somente administradores podem criar automações para todas as empresas.')
    if company_id is not None:
        _get(list_companies_service(user=user), company_id, 'Empresa não encontrada.')
    validate_graph(graph=graph, trigger=trigger, active=active, lock_stickers=True)


def list_automations_service(*, user):
    _check(user, VIEW)
    last = AutomationRun.objects.filter(automation=OuterRef('pk'), test=False).order_by('-created_at', '-pk')
    return _automation_scope(user).annotate(
        last_run_status=Subquery(last.values('status')[:1]), last_run_at=Subquery(last.values('created_at')[:1]),
    )


def get_automation_service(*, user, automation_id):
    return _get(list_automations_service(user=user), automation_id, 'Automação não encontrada.')


@transaction.atomic
def create_automation_service(*, user, name, description, active, trigger, company_id, graph):
    _check(user, CREATE)
    name = name.strip()
    _validate(user, name=name, company_id=company_id, active=active, trigger=trigger, graph=graph)
    with pghistory.context(user=user.pk):
        return Automation.objects.create(name=name, description=description, active=active, trigger=trigger,
                                         company_id=company_id, graph=graph, created_by=user)


@transaction.atomic
def update_automation_service(*, user, automation_id, name, description, active, trigger, company_id, graph):
    _check(user, CHANGE)
    automation = _get(_automation_scope(user).select_for_update(), automation_id, 'Automação não encontrada.')
    automation.name = name.strip()
    automation.description = description
    automation.active = active
    automation.trigger = trigger
    automation.company_id = company_id
    automation.graph = graph
    _validate(user, name=automation.name, company_id=company_id, active=active, trigger=trigger, graph=graph)
    with pghistory.context(user=user.pk):
        automation.save()
    return automation


@transaction.atomic
def set_automation_active_service(*, user, automation_id, active):
    _check(user, CHANGE)
    automation = _get(_automation_scope(user).select_for_update(), automation_id, 'Automação não encontrada.')
    validate_graph(graph=automation.graph, trigger=automation.trigger, active=active)
    automation.active = active
    with pghistory.context(user=user.pk):
        automation.save(update_fields=['active', 'updated_at'])
    return automation


def duplicate_automation_service(*, user, automation_id):
    _check(user, CREATE)
    original = _get(_automation_scope(user), automation_id, 'Automação não encontrada.')
    return create_automation_service(user=user, name=f'{original.name[:152]} (cópia)',
                                     description=original.description, active=False, trigger=original.trigger,
                                     company_id=original.company_id, graph=original.graph)


def delete_automation_service(*, user, automation_id):
    _check(user, DELETE)
    with transaction.atomic(), pghistory.context(user=user.pk):
        _get(_automation_scope(user).select_for_update(), automation_id, 'Automação não encontrada.').delete()


def test_automation_service(*, user, automation_id, sale_id):
    _check(user, CHANGE)
    with transaction.atomic():
        automation = _get(_automation_scope(user).select_for_update(), automation_id, 'Automação não encontrada.')
        sales = Sale.objects.filter(company__in=list_companies_service(user=user))
        if automation.company_id is not None:
            sales = sales.filter(company_id=automation.company_id)
        sale = _get(sales.select_related('company', 'contact', 'plan', 'product', 'salesperson'), sale_id,
                    'Venda não encontrada.')
        defaults = run_defaults(automation=automation, context=snapshot_sale(sale=sale))
        run = AutomationRun.objects.create(
            automation=automation, sale=sale, trigger=automation.trigger, test=True, **defaults,
        )
    run_automation.call(run.pk)
    run.refresh_from_db()
    return run


def list_automation_runs_service(*, user, automation_id):
    automation = get_automation_service(user=user, automation_id=automation_id)
    return _run_scope(user, automation.runs.all())


def get_automation_run_service(*, user, run_id):
    _check(user, VIEW)
    runs = AutomationRun.objects.filter(automation__in=_automation_scope(user))
    return _get(_run_scope(user, runs).prefetch_related('steps'), run_id, 'Execução não encontrada.')


def automation_catalog_service(*, user):
    _check(user, VIEW)
    return catalog_data()


def pipedrive_lookup_service(*, user, lookup):
    _check(user, VIEW)
    return {
        'stages': pipedrive_api.stages,
        'deal-fields': pipedrive_api.deal_fields,
        'activity-types': pipedrive_api.activity_types,
        'users': pipedrive_api.users,
    }[lookup]()


def whatsapp_sessions_service(*, user):
    _check(user, VIEW)
    sessions = []
    for item in openwa.list_sessions():
        name = item.get('name') or item['id']
        phone = item.get('phone') or ''
        status = item.get('status') or ''
        sessions.append({'id': item['id'], 'name': name, 'phone': phone, 'status': status, 'connected': status == 'ready',
                         'label': f'{name} ({phone})' if phone else name})
    return sessions


def whatsapp_groups_service(*, user, session_id):
    _check(user, VIEW)
    groups = [{'id': item['id'], 'name': item.get('name') or item['id']} for item in openwa.list_groups(session_id)]
    return sorted(groups, key=lambda item: item['name'].casefold())


def list_stickers_service(*, user):
    _check(user, VIEW)
    return AutomationSticker.objects.all()


def get_sticker_service(*, user, sticker_id):
    return _get(list_stickers_service(user=user), sticker_id, 'Figurinha não encontrada.')


def upload_sticker_service(*, user, name, file):
    _check(user, CREATE)
    name = name.strip()
    if not name or len(name) > 160:
        raise ValidationError('Informe um nome de até 160 caracteres.')
    if file.size > STICKER_MAX_BYTES:
        raise ValidationError('A imagem deve ter no máximo 2 MB.')
    output = BytesIO()
    try:
        with Image.open(file, formats=STICKER_FORMATS) as source:
            frame = ImageOps.exif_transpose(source).convert('RGBA')
            scale = 512 / max(frame.size)
            size = tuple(max(1, round(side * scale)) for side in frame.size)
            frame = frame.resize(size, Image.Resampling.LANCZOS)
            canvas = Image.new('RGBA', (512, 512))
            canvas.paste(frame, ((512 - frame.width) // 2, (512 - frame.height) // 2))
            canvas.save(output, format='WEBP', lossless=True)
    except (Image.DecompressionBombError, OSError, OverflowError, ValueError) as exc:
        raise ValidationError('Envie uma imagem PNG, JPG, GIF ou WebP válida.') from exc
    sticker = AutomationSticker(name=name, created_by=user, file=ContentFile(output.getvalue(), name=f'{uuid4().hex}.webp'))
    try:
        with transaction.atomic(), pghistory.context(user=user.pk):
            sticker.save()
    except Exception:
        if sticker.file._committed:
            sticker.file.delete(save=False)
        raise
    return sticker


@transaction.atomic
def delete_sticker_service(*, user, sticker_id):
    _check(user, DELETE)
    sticker = _get(AutomationSticker.objects.select_for_update(), sticker_id, 'Figurinha não encontrada.')
    uses = Q()
    for params in ({'sticker_id': sticker_id}, {'sticker_ids': [sticker_id]}):
        reference = {'nodes': [{'type': NodeType.ACTION, 'data': {'action': 'system.whatsapp', 'params': params}}]}
        uses |= Q(graph__contains=reference)
    references = Automation.objects.filter(uses)
    if references.exists():
        names = list(_automation_scope(user).filter(pk__in=references).values_list('name', flat=True))
        message = f'Figurinha usada nas automações: {", ".join(names)}.' if names else 'Figurinha usada em uma automação.'
        raise ValidationError(message)
    file = sticker.file
    with pghistory.context(user=user.pk):
        sticker.delete()
    transaction.on_commit(lambda: file.delete(save=False), robust=True)
