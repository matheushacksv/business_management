import datetime as dt
from decimal import Decimal
from typing import Literal

from ninja import ModelSchema, Schema
from pydantic import Field, model_validator

from apps.finance.models import ContactKind, Invoice, InvoiceKind


class CreateInvoice(Schema):
    transaction_id: int
    kind: InvoiceKind = InvoiceKind.SERVICE
    done: bool = False
    number: str = ''
    issue_date: dt.date | None = None
    notes: str = ''


class PatchInvoice(Schema):
    kind: InvoiceKind | None = None
    done: bool | None = None
    file_waived: bool | None = None
    number: str | None = None
    issue_date: dt.date | None = None  # null clears it
    notes: str | None = None

    @model_validator(mode='after')
    def reject_null_on_required(self):
        for field in ('kind', 'done', 'file_waived', 'number', 'notes'):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f'{field} cannot be null')
        return self


class InvoiceOut(ModelSchema):
    transaction_id: int
    transaction_status: Literal['planned', 'realized'] = Field(alias='transaction.status')
    direction: Literal['receive', 'issue']

    class Meta:
        model = Invoice
        fields = ['id', 'kind', 'done', 'file_waived', 'number', 'issue_date', 'notes', 'error', 'created_at', 'updated_at']


class PendingInvoiceOut(InvoiceOut):
    pending_reason: Literal['missing_invoice', 'missing_attachment', 'done']
    has_attachment: bool
    transaction_date: dt.date = Field(alias='transaction.date')
    transaction_amount: Decimal = Field(alias='transaction.amount')
    transaction_reference: str = Field(alias='transaction.reference')
    sale_part: Literal['deposit', 'down_payment', 'installment', ''] = Field(alias='transaction.sale_part')
    company_id: int = Field(alias='transaction.company_id')
    company_name: str = Field(alias='transaction.company.name')
    contact_id: int | None = Field(alias='transaction.contact_id')
    sale_id: int | None = Field(alias='transaction.sale_id')
    contact_name: str | None = None
    needs_customer_fix: bool

    @staticmethod
    def resolve_contact_name(obj: Invoice) -> str | None:
        contact = obj.transaction.contact
        return contact.name if contact else None

    @staticmethod
    def resolve_needs_customer_fix(obj: Invoice) -> bool:
        contact = obj.transaction.contact
        return bool(
            obj.direction == 'issue' and obj.kind == InvoiceKind.PRODUCT and not obj.done and obj.error
            and contact and contact.kind == ContactKind.CUSTOMER and len(contact.document) == 14
            and not contact.state_registration and not contact.no_state_registration
        )


class PendingInvoiceFilters(Schema):
    company_id: list[int] | None = None
    date_from: dt.date | None = None
    date_to: dt.date | None = None
    direction: Literal['receive', 'issue'] | None = None
    kind: InvoiceKind | None = None
    reason: Literal['pending', 'all', 'issued', 'missing_invoice', 'missing_attachment', 'done', 'error'] | None = None
    contact_id: int | None = None
    transaction_status: Literal['realized', 'planned', 'all'] | None = None


class ShareInvoices(PendingInvoiceFilters):
    ids: list[int] | None = Field(None, min_length=1, max_length=1000)  # else every NF matching the filters


class BulkInvoices(PendingInvoiceFilters):
    ids: list[int] | None = Field(None, min_length=1, max_length=5000)  # else every NF matching the filters
    action: Literal['done', 'kind', 'delete', 'waive_file', 'unwaive_file']
    target_kind: InvoiceKind | None = None  # kind action; `kind` alone is also accepted when it is not a filter
    issue_date: dt.date | None = None
    use_transaction_date: bool = False

    @model_validator(mode='after')
    def check_action(self):
        if self.action == 'done' and not self.issue_date and not self.use_transaction_date:
            raise ValueError('done requires issue_date or use_transaction_date')
        if self.action == 'kind' and self.target_kind is None and self.kind is None:
            raise ValueError('kind action requires target_kind')
        return self


class BulkInvoicesOut(Schema):
    affected: int
    skipped: int


class IssueInvoices(Schema):
    ids: list[int] = Field(min_length=1, max_length=50)


class IssueResult(Schema):
    invoice_id: int
    ok: bool
    message: str


class InvoiceShareOut(Schema):
    token: str
    password: str
    expires_at: dt.datetime


class SharePassword(Schema):
    password: str = Field(min_length=1, max_length=64)


class PublicInvoiceOut(Schema):
    """What the accountant sees: no notes, ids of other records or integration data."""
    kind: InvoiceKind
    direction: Literal['receive', 'issue']
    number: str
    issue_date: dt.date | None
    transaction_date: dt.date = Field(alias='transaction.date')
    transaction_amount: Decimal = Field(alias='transaction.amount')
    company_name: str = Field(alias='transaction.company.name')
    contact_name: str | None = None
    files: list[str]

    @staticmethod
    def resolve_contact_name(obj: Invoice) -> str | None:
        return obj.transaction.contact.name if obj.transaction.contact else None

    @staticmethod
    def resolve_files(obj: Invoice) -> list[str]:
        return [a.name for a in obj.attachments.all()]
