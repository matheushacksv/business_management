import datetime as dt
from decimal import Decimal
from typing import Literal

from ninja import ModelSchema, Schema
from pydantic import Field, model_validator

from apps.finance.models import Group, InvoiceKind, SeriesKind, Transaction, TransactionStatus, TransactionType


class CreateTransaction(Schema):
    company_id: int
    subgroup_id: int
    date: dt.date
    competence: dt.date | None = None  # result month (DRE); default: the month of date
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    type: TransactionType
    status: TransactionStatus = TransactionStatus.PLANNED
    account_id: int | None = None
    contact_id: int | None = None
    reference: str = ''
    notes: str = ''
    invoice_kinds: list[InvoiceKind] = []  # one pending NF of each kind is created with it


class PatchTransaction(Schema):
    subgroup_id: int | None = None
    date: dt.date | None = None
    competence: dt.date | None = None
    amount: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)
    type: TransactionType | None = None
    status: TransactionStatus | None = None
    account_id: int | None = None
    contact_id: int | None = None
    reference: str | None = None
    notes: str | None = None
    sale_part: Literal['deposit', 'down_payment', 'installment'] | None = None  # sale receivables only

    # account_id/contact_id accept null (unlink); the rest can't be nulled
    @model_validator(mode='after')
    def reject_null_on_required(self):
        for field in ('subgroup_id', 'date', 'competence', 'amount', 'type', 'status', 'reference', 'notes', 'sale_part'):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f'{field} cannot be null')
        return self


class BulkIds(Schema):
    ids: list[int] = Field(min_length=1, max_length=1000)


class BulkUpdateTransactions(BulkIds):
    status: TransactionStatus | None = None
    subgroup_id: int | None = None
    contact_id: int | None = None  # null = unlink
    account_id: int | None = None  # null = unlink
    company_id: int | None = None
    sale_id: int | None = None  # null = unlink
    date: dt.date | None = None
    competence: dt.date | None = None
    shift_days: int | None = Field(None, ge=-3650, le=3650)

    @model_validator(mode='after')
    def check_changes(self):
        changes = self.model_fields_set - {'ids'}
        if not changes:
            raise ValueError('nothing to change')
        if {'date', 'shift_days'} <= changes:
            raise ValueError('use date or shift_days, not both')
        for field in ('status', 'subgroup_id', 'company_id', 'date', 'competence', 'shift_days'):
            if field in changes and getattr(self, field) is None:
                raise ValueError(f'{field} cannot be null')
        return self


class ReportFilters(Schema):
    # Shared by the transaction list and the reports.
    # list[...] fields are multi-select: ?subgroup_id=1&subgroup_id=2
    company_id: list[int] | None = None
    status: list[Literal['planned', 'realized', 'legal']] | None = None  # legal = "Jurídico" (planned, suspended)
    type: list[TransactionType] | None = None
    group: list[Group] | None = None
    subgroup_id: list[int] | None = None
    account_id: list[int] | None = None
    contact_id: list[int] | None = None
    amount_min: Decimal | None = None
    amount_max: Decimal | None = None
    search: str | None = None


class TransactionFilters(ReportFilters):
    date_from: dt.date | None = None
    date_to: dt.date | None = None
    competence_from: dt.date | None = None
    competence_to: dt.date | None = None
    ordering: Literal['date', '-date', 'competence', '-competence', 'amount', '-amount', 'created_at', '-created_at'] | None = None
    invoice: list[Literal['pending', 'done', 'missing_attachment', 'none']] | None = None  # NF situation
    no_sale: bool | None = None  # inflows without a sale, excluding transfer legs


class LinkTransactionsToSale(TransactionFilters):
    transaction_ids: list[int] | None = Field(None, min_length=1, max_length=5000)  # else all matching the filters
    sale_id: int | None  # null = unlink


class TransactionOut(ModelSchema):
    group: Group = Field(alias='subgroup.group')
    is_reversal: bool
    series_id: int | None
    series_index: int | None
    transfer_id: int | None
    collection_case_id: int | None  # planned + set = out of DRE / cash flow
    agreement_installment: bool
    sale_id: int | None
    sale_part: Literal['deposit', 'down_payment', 'installment', '']  # kind of sale receivable
    sale_label: str | None
    # Names for display (the list query select_related()s them: no extra queries)
    company_name: str = Field(alias='company.name')
    subgroup_name: str = Field(alias='subgroup.name')
    account_name: str | None = Field(None, alias='account.name')
    contact_name: str | None = Field(None, alias='contact.name')
    invoice_mode: str | None = Field(None, alias='sale.invoice_mode')  # NF model of the contract

    class Meta:
        model = Transaction
        fields = [
            'id', 'company', 'subgroup', 'account', 'contact', 'date', 'competence', 'amount',
            'type', 'status', 'reference', 'notes', 'asaas_id', 'flex_due', 'created_at', 'updated_at',
        ]

    @staticmethod
    def resolve_sale_label(obj: Transaction) -> str | None:
        if not obj.sale_id:
            return None
        plan = obj.sale.plan.name if obj.sale.plan_id else None
        return f'#{obj.sale_id}' + (f' · {plan}' if plan else '')


class InvoiceBriefOut(Schema):
    kind: InvoiceKind
    done: bool


class TransactionListOut(TransactionOut):
    invoices: list[InvoiceBriefOut]  # the list endpoint prefetch_related()s them

    @staticmethod
    def resolve_invoices(obj):
        return obj.invoices.all()


class CreateSeries(Schema):
    kind: SeriesKind
    count: int | None = Field(None, ge=1, le=120)  # installments only: recurring has no end
    first_date: dt.date
    company_id: int
    subgroup_id: int
    type: TransactionType
    amount: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)        # recurring
    total_amount: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)  # installments
    status: TransactionStatus = TransactionStatus.PLANNED
    account_id: int | None = None
    contact_id: int | None = None
    reference: str = ''
    notes: str = ''
    invoice_kinds: list[InvoiceKind] = []  # each occurrence gets one pending NF of each kind


class PatchSeries(Schema):
    amount: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)
    subgroup_id: int | None = None
    account_id: int | None = None
    contact_id: int | None = None
    reference: str | None = None
    notes: str | None = None

    @model_validator(mode='after')
    def reject_null_on_required(self):
        for field in ('amount', 'subgroup_id', 'reference', 'notes'):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f'{field} cannot be null')
        return self


class SeriesOut(Schema):
    id: int
    kind: SeriesKind
    frequency: str
    count: int
    total_amount: Decimal
    company_id: int
    created_by_id: int | None
    created_at: dt.datetime
    transactions: list[TransactionOut]


class SeriesChangeOut(Schema):
    affected: int


class BulkTransactionInvoices(TransactionFilters):
    ids: list[int] | None = Field(None, min_length=1, max_length=5000)  # else every transaction matching the filters
    kinds: list[InvoiceKind] = []
    already_done: bool = False
    apply_to_series: bool = False


class BulkTransactionInvoicesOut(Schema):
    affected: int
    skipped: int



# Transfers between companies

class CreateTransfer(Schema):
    from_company_id: int
    to_company_id: int
    date: dt.date
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    status: TransactionStatus = TransactionStatus.PLANNED
    from_account_id: int | None = None
    to_account_id: int | None = None
    notes: str = ''


class PatchTransfer(Schema):
    date: dt.date | None = None
    amount: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)
    status: TransactionStatus | None = None
    from_account_id: int | None = None
    to_account_id: int | None = None
    notes: str | None = None

    @model_validator(mode='after')
    def reject_null_on_required(self):
        for field in ('date', 'amount', 'status', 'notes'):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f'{field} cannot be null')
        return self


class TransferOut(Schema):
    id: int
    date: dt.date
    amount: Decimal
    status: TransactionStatus
    notes: str
    from_company_id: int
    from_company_name: str
    from_account_id: int | None
    to_company_id: int
    to_company_name: str
    to_account_id: int | None
    outflow_id: int
    inflow_id: int
    created_at: dt.datetime


# Import with column mapping (apps/finance/mapped_import.py)

class ImportColumn(Schema):
    index: int
    header: str
    samples: list[str]


class ImportInspectOut(Schema):
    sheets: list[str]  # .xlsx only
    sheet: str | None
    header_row: int  # 1-based, detected or the one asked
    columns: list[ImportColumn]
    total_rows: int


class ImportRowError(Schema):
    row: int
    field: str
    code: Literal['missing', 'invalid_date', 'invalid_amount', 'zero_amount', 'unknown', 'invalid_fixed']
    value: str


class ImportUnknownValue(Schema):
    value: str
    count: int


class ImportPreviewRow(Schema):
    row: int
    date: dt.date
    amount: Decimal
    type: TransactionType
    status: TransactionStatus
    subgroup_name: str
    company_name: str
    account_name: str | None
    contact_name: str | None
    reference: str
    notes: str
    duplicate: bool


class MappedImportOut(Schema):
    committed: bool
    header_row: int
    total_rows: int
    valid_count: int
    error_count: int
    duplicate_count: int
    to_create: int
    new_contacts: int
    errors: list[ImportRowError]  # first 200
    unknown: dict[str, list[ImportUnknownValue]]  # field -> values to map (value_maps)
    preview: list[ImportPreviewRow]  # first 50 valid rows
    created: int


# Bank statement import

StatementAction = Literal['create', 'settle', 'transfer', 'skip']


class StatementLineOut(Schema):
    index: int
    date: dt.date
    amount: Decimal
    type: TransactionType
    description: str
    party: str
    duplicate: bool
    action: StatementAction
    subgroup_id: int | None = None
    match_id: int | None = None
    match_label: str | None = None
    company_id: int | None = None  # transfer: the other company


class StatementCandidate(Schema):
    id: int
    label: str
    type: TransactionType
    amount: Decimal


class StatementAnalysisOut(Schema):
    account_id: int
    company_id: int
    company_name: str
    warnings: list[str]
    lines: list[StatementLineOut]
    candidates: list[StatementCandidate]  # planned transactions that can be settled


class StatementLineIn(Schema):
    date: dt.date
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    type: TransactionType
    description: str = Field(max_length=200)
    party: str = Field('', max_length=200)
    action: StatementAction
    subgroup_id: int | None = None
    match_id: int | None = None
    company_id: int | None = None


class StatementCommit(Schema):
    account_id: int
    lines: list[StatementLineIn] = Field(min_length=1)


class StatementResultOut(Schema):
    created: int
    settled: int
    transfers: int
    skipped: int


class SplitTransaction(Schema):
    """Partial payment: the installment becomes two; the rest keeps its Asaas charge."""
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)  # first part
    date: dt.date  # first part: due or paid on
    paid: bool = False  # first part already received
    rest_date: dt.date  # new due date of the rest
