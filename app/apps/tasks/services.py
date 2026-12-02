import datetime as dt

import pghistory
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, F, IntegerField, Q, Value, When
from django.utils import timezone

from apps.tasks.models import ChecklistItem, Priority, Sector, Task
from apps.users.models import User

PRIORITY_RANK = Case(When(priority=Priority.HIGH, then=Value(0)), When(priority=Priority.MEDIUM, then=Value(1)),
                     default=Value(2), output_field=IntegerField())


def list_tasks_service(*, search: str = '', sector_id: list[int] | None = None, priority: list[str] | None = None,
                       status: str = 'open', due_from: dt.date | None = None, due_to: dt.date | None = None):
    """Open first, then high→low priority, due date (none last), oldest first; only done ones: most recently done first."""
    qs = Task.objects.select_related('sector', 'created_by').annotate(
        checklist_total=Count('checklist'), checklist_done=Count('checklist', filter=Q(checklist__done=True)))
    if status in ('open', 'done'):
        qs = qs.filter(done=status == 'done')
    if search:
        qs = qs.filter(Q(title__icontains=search) | Q(description__icontains=search))
    if sector_id:
        qs = qs.filter(sector_id__in=sector_id)
    if priority:
        qs = qs.filter(priority__in=priority)
    if due_from:
        qs = qs.filter(due_date__gte=due_from)
    if due_to:
        qs = qs.filter(due_date__lte=due_to)
    if status == 'done':
        return qs.order_by('-done_at', '-id')
    return qs.order_by('done', PRIORITY_RANK, F('due_date').asc(nulls_last=True), 'created_at', 'id')


def get_task_service(*, task_id: int) -> Task:
    return list_tasks_service(status='all').prefetch_related('checklist').get(pk=task_id)


def _save(user: User, obj) -> None:
    with pghistory.context(user=user.pk):
        obj.save()


def create_task_service(*, user: User, checklist: list[str] | None = None, **fields) -> Task:
    with transaction.atomic(), pghistory.context(user=user.pk):
        task = Task.objects.create(created_by=user, **fields)
        ChecklistItem.objects.bulk_create(ChecklistItem(task=task, text=t, order=i) for i, t in enumerate(checklist or []))
    return get_task_service(task_id=task.pk)


def update_task_service(*, user: User, task_id: int, **fields) -> Task:
    task = Task.objects.get(pk=task_id)
    if 'done' in fields and fields['done'] != task.done:
        task.done_at = timezone.now() if fields['done'] else None
    for field, value in fields.items():
        setattr(task, field, value)
    _save(user, task)
    return get_task_service(task_id=task.pk)


def delete_task_service(*, user: User, task_id: int) -> None:
    with pghistory.context(user=user.pk):
        Task.objects.get(pk=task_id).delete()


def add_checklist_item_service(*, user: User, task_id: int, text: str) -> ChecklistItem:
    task = Task.objects.get(pk=task_id)
    last = task.checklist.order_by('-order').values_list('order', flat=True).first()  # type:ignore
    item = ChecklistItem(task=task, text=text, order=0 if last is None else last + 1)
    _save(user, item)
    return item


def update_checklist_item_service(*, user: User, item_id: int, **fields) -> ChecklistItem:
    item = ChecklistItem.objects.get(pk=item_id)
    for field, value in fields.items():
        setattr(item, field, value)
    _save(user, item)
    return item


def delete_checklist_item_service(*, user: User, item_id: int) -> None:
    with pghistory.context(user=user.pk):
        ChecklistItem.objects.get(pk=item_id).delete()


def create_sector_service(*, name: str) -> Sector:
    name = name.strip()
    if not name:
        raise ValidationError('Informe o nome do setor')
    if existing := Sector.objects.filter(name__iexact=name).first():  # "mkt" typed again picks "Mkt"
        return existing
    last = Sector.objects.order_by('-order').values_list('order', flat=True).first()
    try:
        with transaction.atomic():
            return Sector.objects.create(name=name, order=(last or 0) + 1)
    except IntegrityError:
        raise ValidationError('Já existe um setor com esse nome')
