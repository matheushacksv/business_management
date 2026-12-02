from ninja import Query, Router

from api.schemas.tasks_dto import (
    TaskChecklistItemIn, TaskChecklistItemOut, PatchTaskChecklistItem, PatchTask, SectorIn, SectorOut, TaskDetailOut, TaskFilters, TaskIn, TaskOut,
)
from apps.tasks import services
from apps.tasks.models import Sector
from apps.users.permissions import CHANGE, CREATE, DELETE, VIEW, require_permission

router = Router(tags=['Tasks'])


@router.get('/task-sector', response=list[SectorOut])
@require_permission('tasks', VIEW)
def list_sectors_endpoint(request):
    return Sector.objects.all()


@router.post('/task-sector', response={201: SectorOut})
@require_permission('tasks', CREATE)
def create_sector_endpoint(request, data: SectorIn):
    return 201, services.create_sector_service(name=data.name)


@router.get('/task', response=list[TaskOut])
@require_permission('tasks', VIEW)
def list_tasks_endpoint(request, filters: Query[TaskFilters]):
    # ponytail: no pagination, a team notepad stays small; paginate if it reaches the thousands
    return services.list_tasks_service(**filters.dict())


@router.post('/task', response={201: TaskDetailOut})
@require_permission('tasks', CREATE)
def create_task_endpoint(request, data: TaskIn):
    return 201, services.create_task_service(user=request.user, **data.dict())


@router.get('/task/{task_id}', response=TaskDetailOut)
@require_permission('tasks', VIEW)
def get_task_endpoint(request, task_id: int):
    return services.get_task_service(task_id=task_id)


@router.patch('/task/{task_id}', response=TaskDetailOut)
@require_permission('tasks', CHANGE)
def update_task_endpoint(request, task_id: int, data: PatchTask):
    fields = data.dict(exclude_unset=True)
    for field in ('title', 'description', 'priority', 'done'):  # only due_date and sector_id may be nulled
        if fields.get(field, ...) is None:
            fields.pop(field)
    return services.update_task_service(user=request.user, task_id=task_id, **fields)


@router.delete('/task/{task_id}', response={204: None})
@require_permission('tasks', DELETE)
def delete_task_endpoint(request, task_id: int):
    services.delete_task_service(user=request.user, task_id=task_id)
    return 204, None


@router.post('/task/{task_id}/checklist', response={201: TaskChecklistItemOut})
@require_permission('tasks', CHANGE)
def add_checklist_item_endpoint(request, task_id: int, data: TaskChecklistItemIn):
    return 201, services.add_checklist_item_service(user=request.user, task_id=task_id, text=data.text)


@router.patch('/task-checklist/{item_id}', response=TaskChecklistItemOut)
@require_permission('tasks', CHANGE)
def update_checklist_item_endpoint(request, item_id: int, data: PatchTaskChecklistItem):
    fields = {k: v for k, v in data.dict(exclude_unset=True).items() if v is not None}
    return services.update_checklist_item_service(user=request.user, item_id=item_id, **fields)


@router.delete('/task-checklist/{item_id}', response={204: None})
@require_permission('tasks', CHANGE)
def delete_checklist_item_endpoint(request, item_id: int):
    services.delete_checklist_item_service(user=request.user, item_id=item_id)
    return 204, None
