import datetime as dt
from typing import Literal

from ninja import Schema
from pydantic import Field

from apps.tasks.models import Priority


class SectorIn(Schema):
    name: str = Field(min_length=1, max_length=60)


class SectorOut(SectorIn):
    id: int
    order: int


class TaskChecklistItemIn(Schema):
    text: str = Field(min_length=1, max_length=300)


class PatchTaskChecklistItem(Schema):
    text: str | None = Field(None, min_length=1, max_length=300)
    done: bool | None = None
    order: int | None = Field(None, ge=0)


class TaskChecklistItemOut(Schema):
    id: int
    text: str
    done: bool
    order: int


class TaskIn(Schema):
    title: str = Field(min_length=1, max_length=200)
    description: str = ''
    priority: Priority = Priority.MEDIUM
    due_date: dt.date | None = None
    sector_id: int | None = None
    checklist: list[str] = []


class PatchTask(Schema):
    title: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = None
    priority: Priority | None = None
    due_date: dt.date | None = None  # null clears it
    sector_id: int | None = None  # null clears it
    done: bool | None = None


class TaskFilters(Schema):
    search: str = ''
    sector_id: list[int] = []
    priority: list[Priority] = []
    status: Literal['open', 'done', 'all'] = 'open'
    due_from: dt.date | None = None
    due_to: dt.date | None = None


class TaskOut(Schema):
    id: int
    title: str
    description: str
    priority: Priority
    due_date: dt.date | None
    sector: SectorOut | None
    done: bool
    done_at: dt.datetime | None
    created_by_name: str | None = None
    assignee_id: int | None = None
    created_at: dt.datetime
    checklist_total: int
    checklist_done: int

    @staticmethod
    def resolve_created_by_name(obj) -> str | None:
        return (obj.created_by.name or obj.created_by.email) if obj.created_by else None


class TaskDetailOut(TaskOut):
    checklist: list[TaskChecklistItemOut]

    @staticmethod
    def resolve_checklist(obj):
        return obj.checklist.all()
