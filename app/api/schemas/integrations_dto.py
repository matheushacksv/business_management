import datetime as dt
from decimal import Decimal

from typing import Literal

from ninja import Schema
from pydantic import Field

from apps.integrations.models import EventStatus


class PipedriveConfigOut(Schema):
    username: str
    user_email: str | None = None
    subgroup_id: int | None
    company_domain: str
    has_api_token: bool

    @staticmethod
    def resolve_user_email(obj) -> str | None:
        return obj.user.email if obj.user else None

    @staticmethod
    def resolve_has_api_token(obj) -> bool:
        return bool(obj.api_token)


class PipedriveConfigIn(Schema):
    subgroup_id: int | None = None
    company_domain: str | None = Field(None, max_length=100)
    api_token: str | None = Field(None, max_length=200)


class KiwifyConfigOut(Schema):
    has_token: bool
    webhook_url: str
    user_id: int | None
    user_email: str | None
    company_id: int | None
    company_name: str | None
    account_id: int | None
    account_name: str | None
    revenue_subgroup_id: int | None
    revenue_subgroup_name: str | None
    fee_subgroup_id: int | None
    fee_subgroup_name: str | None
    fee_contact_id: int | None
    fee_contact_name: str | None
    product_id: int | None
    product_name: str | None
    plan_id: int | None
    plan_name: str | None


class KiwifyConfigIn(Schema):
    token: str | None = Field(None, max_length=200)  # write-only; empty keeps the current one
    user_id: int | None = None
    company_id: int | None = None
    account_id: int | None = None
    revenue_subgroup_id: int | None = None
    fee_subgroup_id: int | None = None
    fee_contact_id: int | None = None
    product_id: int | None = None
    plan_id: int | None = None


class AsaasConfigOut(Schema):
    company_id: int
    company_name: str
    has_key: bool
    sandbox: bool
    webhook_token: str
    account_id: int | None
    fine_percent: Decimal
    interest_percent: Decimal
    invoice_percent: Decimal
    service_id: str
    service_name: str
    iss_rate: Decimal
    description_template: str


class AsaasConfigIn(Schema):
    api_key: str | None = None  # write-only; empty keeps the current one
    sandbox: bool
    account_id: int | None
    fine_percent: Decimal = Field(ge=0, le=100)
    interest_percent: Decimal = Field(ge=0, le=100)
    invoice_percent: Decimal = Field(gt=0, le=100)
    service_id: str
    service_name: str
    iss_rate: Decimal = Field(ge=0, le=100)
    description_template: str


class ZapSignConfigOut(Schema):
    has_token: bool
    sandbox: bool
    require_selfie: bool
    send_email: bool
    email_code: bool
    webhook_url: str


class ZapSignConfigIn(Schema):
    api_token: str | None = None  # write-only; empty keeps the current one
    sandbox: bool
    require_selfie: bool
    send_email: bool
    email_code: bool


class WhatsAppConfigOut(Schema):
    has_key: bool
    base_url: str
    form_session: str
    signature_session: str
    group_session: str
    review_group: str
    auto_form: bool
    auto_signature: bool
    form_message: str
    review_message: str
    signature_message: str


class WhatsAppConfigIn(Schema):
    api_key: str | None = None  # write-only; empty keeps the current one
    base_url: str = Field(min_length=1, max_length=200)
    form_session: str = Field('', max_length=100)
    signature_session: str = Field('', max_length=100)
    group_session: str = Field('', max_length=100)
    review_group: str = Field('', max_length=100)
    auto_form: bool
    auto_signature: bool
    form_message: str = Field(min_length=1)
    review_message: str = Field(min_length=1)
    signature_message: str = Field(min_length=1)


class WhatsAppTestIn(Schema):
    session: Literal['form', 'signature', 'group']
    phone: str = Field(min_length=8, max_length=20)


class ChargesOut(Schema):
    created: int


class CredentialsOut(Schema):
    username: str
    password: str


class EventOut(Schema):
    id: int
    source: str
    key: str
    status: EventStatus
    message: str
    sale_id: int | None
    payload: dict
    received_at: dt.datetime
    processed_at: dt.datetime | None


class EventIn(Schema):
    payload: dict


class WebhookResult(Schema):
    status: EventStatus
    message: str
    sale_id: int | None


class PhoneLineOut(Schema):
    user_id: int
    name: str
    email: str  # API4COM login
    extension: str
    valid: bool
    updated_at: dt.datetime


class PhoneLineIn(Schema):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


class CallOut(Schema):
    id: int
    activity_id: int | None
    activity_title: str | None = None
    user_name: str | None = None
    called: str
    created_at: dt.datetime
    answered_at: dt.datetime | None
    ended_at: dt.datetime | None
    duration: int | None
    record_url: str

    @staticmethod
    def resolve_activity_title(obj) -> str | None:
        return obj.activity.title if obj.activity else None

    @staticmethod
    def resolve_user_name(obj) -> str | None:
        return (obj.user.name or obj.user.email) if obj.user else None


class BlingConfigOut(Schema):
    company_id: int
    company_name: str
    client_id: str
    has_secret: bool
    connected: bool
    nature_id: int | None
    nature_name: str
    nature_no_ie_id: int | None
    nature_no_ie_name: str
    percent: Decimal


class BlingConfigIn(Schema):
    client_id: str = Field(max_length=100)
    client_secret: str | None = Field(None, max_length=200)  # empty = keep
    nature_id: int | None = None
    nature_name: str = Field('', max_length=200)
    nature_no_ie_id: int | None = None
    nature_no_ie_name: str = Field('', max_length=200)
    percent: Decimal = Field(50, gt=0, le=100, max_digits=5, decimal_places=2)


class BlingNatureOut(Schema):
    id: int
    name: str


class UrlOut(Schema):
    url: str


class ReconcileParams(Schema):
    date_from: dt.date
    date_to: dt.date


class ReconcileTransactionOut(Schema):
    id: int
    date: dt.date
    amount: Decimal
    reference: str
    contact_name: str | None


class ReconcileRowOut(Schema):
    payment_id: str
    customer_name: str
    value: Decimal
    due_date: dt.date
    paid_on: dt.date
    description: str
    invoice_url: str
    transaction: ReconcileTransactionOut | None  # the installment it settles; None = nothing found (reason says why)
    reason: str
    customer_id: str  # Asaas customer: map it to a system customer when not found


class MapCustomerIn(Schema):
    asaas_customer_id: str = Field(min_length=1, max_length=40)
    contact_id: int


class ReconcileItem(Schema):
    payment_id: str = Field(min_length=1, max_length=40)
    transaction_id: int


class ReconcileApplyIn(Schema):
    items: list[ReconcileItem] = Field(min_length=1, max_length=500)


class ReconcileApplyOut(Schema):
    settled: int


class MetaAdsConfigOut(Schema):
    has_token: bool
    ad_account_id: str
    company_id: int | None
    company_name: str | None
    account_id: int | None
    account_name: str | None
    subgroup_id: int | None
    subgroup_name: str | None
    contact_id: int | None
    contact_name: str | None
    tax_rate: Decimal
    start_date: dt.date | None
    last_sync_at: dt.datetime | None
    last_error: str


class MetaAdsConfigIn(Schema):
    access_token: str | None = None  # write-only; empty keeps the current one
    ad_account_id: str = ''
    company_id: int | None = None
    account_id: int | None = None
    subgroup_id: int | None = None
    contact_id: int | None = None
    tax_rate: Decimal
    start_date: dt.date | None = None
