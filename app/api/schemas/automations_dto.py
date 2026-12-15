from datetime import datetime
from typing import Any, Literal

from ninja import Schema
from pydantic import ConfigDict, Field

from apps.automations.models import NodeType, RunStatus, Trigger


class NodePosition(Schema):
    x: float
    y: float


class GraphNode(Schema):
    model_config = ConfigDict(extra='allow')

    id: str
    type: NodeType
    position: NodePosition
    data: dict[str, Any]


class GraphEdge(Schema):
    model_config = ConfigDict(extra='allow')

    id: str
    source: str
    target: str
    sourceHandle: Literal['yes', 'no'] | None = None


class AutomationGraph(Schema):
    model_config = ConfigDict(extra='allow')

    nodes: list[GraphNode]
    edges: list[GraphEdge]


class AutomationIn(Schema):
    name: str
    description: str = ''
    active: bool = False
    trigger: str
    company_id: int | None = None
    graph: dict[str, Any] = Field(default_factory=lambda: {'nodes': [], 'edges': []})


class AutomationOut(Schema):
    id: int
    name: str
    description: str
    active: bool
    trigger: Trigger
    company_id: int | None
    graph: AutomationGraph
    created_by_id: int | None
    created_at: datetime
    updated_at: datetime
    last_run_status: str | None = None  # latest real (non-test) run
    last_run_at: datetime | None = None


class AutomationActiveIn(Schema):
    active: bool


class AutomationTestIn(Schema):
    sale_id: int


class AutomationRunStepOut(Schema):
    id: int
    node_id: str
    type: NodeType
    status: RunStatus
    output: dict[str, Any]
    error: str
    created_at: datetime


class AutomationRunOut(Schema):
    id: int
    automation_id: int
    sale_id: int | None
    trigger: Trigger
    status: RunStatus
    test: bool
    started_at: datetime | None
    finished_at: datetime | None
    run_after: datetime | None
    error: str
    created_at: datetime


class AutomationRunDetailOut(AutomationRunOut):
    context: dict[str, Any]
    steps: list[AutomationRunStepOut]

    @staticmethod
    def resolve_steps(obj):
        return obj.steps.all()


class CatalogChoice(Schema):
    key: str
    label: str


class CatalogField(Schema):
    name: str
    label: str
    type: Literal['text', 'number', 'date', 'datetime', 'list']


class CatalogOption(Schema):
    value: str
    label: str


class CatalogParam(CatalogChoice):
    type: Literal['text', 'template', 'number', 'select', 'user', 'users', 'stage', 'deal_field', 'activity_type',
                  'pipedrive_user', 'sector', 'checklist', 'boolean', 'whatsapp_session', 'whatsapp_group', 'stickers']
    required: bool
    options: list[CatalogOption] | None = None
    visible_if: dict[str, str] | None = None
    depends_on: str | None = None


class CatalogAction(CatalogChoice):
    params: list[CatalogParam]


class AutomationCatalogOut(Schema):
    triggers: list[CatalogChoice]
    fields: list[CatalogField]
    operators: dict[str, list[CatalogChoice]]
    actions: list[CatalogAction]


class PipedriveItemOut(Schema):
    id: int
    name: str


class PipedrivePipelineOut(PipedriveItemOut):
    stages: list[PipedriveItemOut]


class PipedriveFieldOptionOut(Schema):
    id: int
    label: str


class PipedriveDealFieldOut(Schema):
    key: str
    name: str
    field_type: str
    options: list[PipedriveFieldOptionOut]


class PipedriveActivityTypeOut(Schema):
    key: str
    name: str


class WhatsAppGroupOut(Schema):
    id: str
    name: str


class WhatsAppSessionOut(Schema):
    id: str
    name: str
    phone: str
    status: str
    label: str
    connected: bool


class AutomationStickerOut(Schema):
    id: int
    name: str
    created_by_id: int | None
    created_at: datetime
