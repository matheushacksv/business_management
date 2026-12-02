import datetime as dt
from decimal import Decimal

from typing import Literal

from ninja import Schema
from pydantic import Field, model_validator

from apps.dunning.models import ActivityKind, InteractionKind, Outcome, Severity


class StageIn(Schema):
    name: str = Field(min_length=1, max_length=60)
    position: int = Field(0, ge=0)
    severity: Severity = Severity.ATTENTION


class StageOut(StageIn):
    id: int


class StepIO(Schema):
    id: int | None = None  # existing step (keeps the activities linked to it); none = new
    kind: ActivityKind
    title: str = Field(min_length=1, max_length=120)
    template: str = ''
    interval_days: int = Field(0, ge=0, le=365)  # after the previous step was done (1st: after entering the stage)
    active: bool = True


class CadenceIn(Schema):
    name: str = Field(min_length=1, max_length=80)
    stage_id: int
    skip_weekends: bool = True
    skip_holidays: bool = True
    active: bool = True
    steps: list[StepIO]  # in order


class CadenceOut(CadenceIn):
    id: int
    stage_name: str = Field(alias='stage.name')

    @staticmethod
    def resolve_steps(obj) -> list[dict]:
        return [{'id': s.pk, 'kind': s.kind, 'title': s.title, 'template': s.template, 'interval_days': s.interval_days,
                 'active': s.active} for s in obj.steps.all()]


class CardFilters(Schema):
    outcome: Outcome | Literal['all'] = Outcome.OPEN  # all = open first, then the closed ones (contact history)
    assignee_id: int | None = None
    company_id: list[int] | None = None
    contact_id: int | None = None
    search: str | None = None


class CardOut(Schema):
    id: int
    company_id: int
    company_name: str = Field(alias='company.name')
    contact_id: int
    contact_name: str = Field(alias='contact.name')
    contact_phone: str = Field(alias='contact.phone')
    contact_email: str = Field(alias='contact.email')
    stage_id: int
    assignee_id: int | None
    assignee_name: str | None = None
    overdue_since: dt.date
    closed_at: dt.date | None
    outcome: Outcome
    legal_case_id: int | None
    overdue_amount: Decimal
    overdue_count: int
    oldest_overdue: dt.date | None = None  # days late count from here: the due date moved to a business day

    @staticmethod
    def resolve_oldest_overdue(obj) -> dt.date | None:
        from apps.dunning.services import effective_due
        return effective_due(obj.oldest_overdue) if getattr(obj, 'oldest_overdue', None) else None
    next_activity: dt.date | None  # first pending activity: late (red), today (green) or later (grey)
    next_activity_title: str | None
    late_activities: int
    agreement: bool = False  # late installment of a court agreement (legal case)
    critical: bool

    @staticmethod
    def resolve_assignee_name(obj) -> str | None:
        return (obj.assignee.name or obj.assignee.email) if obj.assignee else None


class PatchCard(Schema):
    stage_id: int | None = None
    assignee_id: int | None = None
    outcome: Literal[Outcome.RESOLVED, Outcome.LEGAL] | None = None  # renegotiated: its own endpoint
    legal_case_id: int | None = None  # outcome legal: the case opened with the legal form
    paid_on: dt.date | None = None  # outcome resolved: settles the late installments on this date
    paid_amounts: dict[int, Decimal] | None = None  # {installment id: amount paid} when it differs (fine, interest)


class InstallmentOut(Schema):
    id: int
    date: dt.date
    flex_due: dt.date | None
    amount: Decimal
    reference: str
    sale_id: int | None
    asaas_url: str  # charge link (boleto / Pix): {link} in the messages
    asaas_error: str | None = None  # why the charge could not be created

    @staticmethod
    def resolve_asaas_error(obj):
        return getattr(obj, 'asaas_error', None)


class ActivityIn(Schema):
    kind: ActivityKind
    title: str = Field(min_length=1, max_length=120)
    message: str = ''
    due_date: dt.date


class PatchActivity(Schema):
    done: bool | None = None
    answered: bool | None = None
    notes: str | None = None
    due_date: dt.date | None = None
    title: str | None = Field(None, min_length=1, max_length=120)
    message: str | None = None


class ActivityOut(Schema):
    id: int
    card_id: int
    kind: ActivityKind
    title: str
    message: str
    due_date: dt.date
    done_at: dt.datetime | None
    done_by_name: str | None = None
    answered: bool | None
    notes: str

    @staticmethod
    def resolve_done_by_name(obj) -> str | None:
        return (obj.done_by.name or obj.done_by.email) if obj.done_by else None


class AgendaOut(ActivityOut):
    contact_name: str = Field(alias='card.contact.name')
    company_name: str = Field(alias='card.company.name')
    stage_name: str = Field(alias='card.stage.name')
    assignee_name: str | None = None

    @staticmethod
    def resolve_assignee_name(obj) -> str | None:
        a = obj.card.assignee
        return (a.name or a.email) if a else None


class AssigneeOut(Schema):
    id: int
    name: str | None
    email: str


class ProductivityParams(Schema):
    start: dt.date
    end: dt.date


class PersonProductivity(Schema):
    user_id: int | None
    name: str
    done: int
    messages: int
    calls: int
    no_answer: int
    pending: int
    late: int


class ProductivityOut(Schema):
    open_cards: int
    overdue_amount: Decimal
    resolved: int
    to_legal: int
    people: list[PersonProductivity]


class ConfigIO(Schema):
    start_date: dt.date | None
    critical_days: int = Field(30, ge=1, le=365)
    attention_days: int = Field(1, ge=1, le=365)
    legal_critical: bool = True


class NoteIn(Schema):
    text: str = Field(min_length=1)
    kind: InteractionKind = InteractionKind.NOTE
    occurred_at: dt.datetime | None = None  # when it happened (default: now)
    promise_date: dt.date | None = None
    promise_amount: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)
    follow_up_date: dt.date | None = None  # creates the next activity
    follow_up_title: str = Field('', max_length=120)


class NoteOut(Schema):
    id: int
    kind: InteractionKind
    text: str
    author_name: str | None = None
    occurred_at: dt.datetime
    promise_date: dt.date | None
    promise_amount: Decimal | None
    created_at: dt.datetime

    @staticmethod
    def resolve_author_name(obj) -> str | None:
        return (obj.author.name or obj.author.email) if obj.author else None


class RenegotiateIn(Schema):
    total: Decimal = Field(gt=0, max_digits=14, decimal_places=2)  # whole renegotiated amount, down payment included
    count: int = Field(ge=1, le=120)
    first_due: dt.date
    down_payment: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)
    down_payment_date: dt.date | None = None
    close_contract: bool = False  # cancellation settled by agreement: the sale becomes canceled


class FlexInstallmentIn(Schema):
    transaction_id: int
    due: dt.date


class FlexIn(Schema):
    due: dt.date | None = None  # legacy: one deadline for all selected installments
    transaction_ids: list[int] | None = None  # default: every late installment of the card
    installments: list[FlexInstallmentIn] | None = None

    @model_validator(mode='after')
    def check_due(self):
        if self.installments is not None:
            if not self.installments or self.due is not None or self.transaction_ids is not None:
                raise ValueError('Informe as parcelas com suas datas, ou uma única data para todas')
            ids = [item.transaction_id for item in self.installments]
            if len(ids) != len(set(ids)):
                raise ValueError('Parcela repetida')
        elif self.due is None:
            raise ValueError('Informe a nova data')
        return self


class TimelineItemOut(Schema):
    at: dt.datetime
    kind: Literal['activity', 'scheduled', 'interaction', 'call', 'legal']
    title: str
    text: str = ''
    user_name: str | None = None
    company_name: str | None = None
    activity_kind: ActivityKind | None = None
    interaction_kind: InteractionKind | None = None
    promise_date: dt.date | None = None
    promise_amount: Decimal | None = None
    answered: bool | None = None
    duration: int | None = None
    record_url: str | None = None


class LogItemOut(Schema):
    at: dt.datetime
    user_name: str | None
    source: str | None  # system changes (e.g. api4com, asaas) have no user
    text: str
