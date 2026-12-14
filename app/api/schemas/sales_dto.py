import datetime as dt
from decimal import Decimal
from typing import Annotated, Literal

from ninja import ModelSchema, Schema
from pydantic import EmailStr, Field, model_validator

from api.schemas.transactions_dto import TransactionOut
from apps.finance.models import ContactPartner
from apps.sales.models import AdjustmentKind, CommissionDue, CommissionKind, AddOn, InvoiceMode, Plan, Product, Sale, Salesperson, SaleStatus, SignatureStatus


class NamedCreate(Schema):
    name: str = Field(min_length=1)


class ProductPatch(Schema):
    name: str | None = Field(None, min_length=1)
    active: bool | None = None


class PlanCreate(NamedCreate):
    requires_contract: bool = True
    nfe_skus: list[str] = []
    deliverables: str = ''
    handouts: str = ''


class PlanPatch(ProductPatch):
    requires_contract: bool | None = None
    nfe_skus: list[str] | None = None
    deliverables: str | None = None
    handouts: str | None = None


class SalespersonCreate(NamedCreate):
    email: EmailStr | Literal[''] = ''
    user_id: int | None = None
    monthly_salary: Decimal = Field(Decimal('0'), ge=0, max_digits=14, decimal_places=2)
    crm_amount: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=2)
    earns_commission: bool = True


class SalespersonPatch(ProductPatch):
    email: EmailStr | Literal[''] | None = None
    user_id: int | None = None
    monthly_salary: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=2)
    crm_amount: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=2)
    earns_commission: bool | None = None


class AddOnCreate(NamedCreate):
    deliverables: str = ''


class AddOnPatch(ProductPatch):
    deliverables: str | None = None


class ProductOut(ModelSchema):
    class Meta:
        model = Product
        fields = ['id', 'name', 'active']


class PlanOut(ModelSchema):
    class Meta:
        model = Plan
        fields = ['id', 'name', 'active', 'requires_contract', 'nfe_skus', 'deliverables', 'handouts']


class AddOnOut(ModelSchema):
    class Meta:
        model = AddOn
        fields = ['id', 'name', 'active', 'deliverables']


class SalespersonOut(ModelSchema):
    user_id: int | None

    class Meta:
        model = Salesperson
        fields = ['id', 'name', 'email', 'active', 'monthly_salary', 'crm_amount', 'earns_commission']


class GenerateReceivables(Schema):
    subgroup_id: int
    first_date: dt.date
    installments: int = Field(ge=1, le=120)
    down_payment: Decimal = Field(Decimal('0'), ge=0, max_digits=14, decimal_places=2)
    down_payment_date: dt.date | None = None
    account_id: int | None = None


class RedoReceivablesOut(Schema):
    receivables: list[TransactionOut]
    warnings: list[str]


class LinkReceivables(Schema):
    transaction_ids: list[int] = Field(min_length=1)  # already imported inflows


class SaleSuggestionOut(Schema):
    id: int
    date: dt.date
    amount: Decimal
    contact_name: str | None = Field(None, alias='contact.name')
    plan_name: str | None = Field(None, alias='plan.name')
    company_name: str = Field(alias='company.name')
    same_contact: bool


class CreateSale(Schema):
    company_id: int
    date: dt.date
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    contact_id: int | None = None
    product_id: int | None = None
    plan_id: int | None = None
    salesperson_id: int | None = None
    delivery_responsible_id: int | None = None
    scheduler_id: int | None = None
    payment_method: str = ''
    payment_terms: str = ''
    installments_count: int | None = Field(None, ge=1)
    invoice_mode: InvoiceMode = InvoiceMode.SPLIT
    status: SaleStatus = SaleStatus.ACTIVE
    notes: str = ''
    contract_extras: str = ''
    add_on_ids: list[int] = []
    receivables: GenerateReceivables | None = None  # scheduled together with the sale


class PatchSale(Schema):
    date: dt.date | None = None
    amount: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)
    contact_id: int | None = None
    product_id: int | None = None
    plan_id: int | None = None
    salesperson_id: int | None = None
    delivery_responsible_id: int | None = None
    scheduler_id: int | None = None
    payment_method: str | None = None
    payment_terms: str | None = None
    installments_count: int | None = Field(None, ge=1)
    invoice_mode: InvoiceMode | None = None
    status: SaleStatus | None = None
    notes: str | None = None
    contract_extras: str | None = None
    add_on_ids: list[int] | None = None

    @model_validator(mode='after')
    def reject_null_on_required(self):
        for field in ('date', 'amount', 'payment_method', 'payment_terms', 'invoice_mode', 'status', 'notes'):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f'{field} cannot be null')
        return self


class SignatureOut(Schema):
    status: SignatureStatus
    sign_url: str
    signed_at: dt.datetime | None
    created_at: dt.datetime


class ContractSignatureOut(SignatureOut):
    warnings: list[str] = []  # signing links not sent by WhatsApp


class ContractFormOut(Schema):
    token: str
    due_day: int | None = None
    sent_at: dt.datetime | None
    submitted_at: dt.datetime | None
    closed: bool


# Public customer form: every field bounded, digits only for documents and phones, no markup
Text = Annotated[str, Field(max_length=300, pattern=r'^[^<>]*$')]
Email = Annotated[str, Field(max_length=100, pattern=r'^[^<>\s]*$')]  # format checked by the service, per field
Digits = Annotated[str, Field(max_length=14, pattern=r'^\d*$')]


class FormPartnerIn(Schema):
    name: Annotated[str, Field(max_length=160, pattern=r'^[^<>]*$')]
    cpf: Annotated[str, Field(max_length=11, pattern=r'^\d*$')]
    nationality: Annotated[str, Field(max_length=60, pattern=r'^[^<>]*$')]
    marital_status: Annotated[str, Field(max_length=30)]
    address: Text
    email: Email
    phone: Annotated[str, Field(max_length=13, pattern=r'^\d*$')]


class ContractFormIn(Schema):
    kind: Literal['company', 'person']
    name: Annotated[str, Field(max_length=160, pattern=r'^[^<>]*$')]
    document: Digits
    email: Email
    phone: Annotated[str, Field(max_length=13, pattern=r'^\d*$')]
    postal_code: Annotated[str, Field(max_length=8, pattern=r'^\d*$')]
    address_street: Annotated[str, Field(max_length=120, pattern=r'^[^<>]*$')]
    address_number: Annotated[str, Field(max_length=20, pattern=r'^[^<>]*$')]
    address_complement: Annotated[str, Field(max_length=60, pattern=r'^[^<>]*$')] = ''
    address_district: Annotated[str, Field(max_length=60, pattern=r'^[^<>]*$')]
    address_city: Annotated[str, Field(max_length=80, pattern=r'^[^<>]*$')]
    address_state: Annotated[str, Field(max_length=2, pattern=r'^[A-Za-z]*$')]
    state_registration: Annotated[str, Field(max_length=30, pattern=r'^[^<>]*$')] = ''
    no_state_registration: bool = False
    partners: list[FormPartnerIn] = Field([], max_length=10)
    due_day: int | str | None = None  # checked by the service (only sales with installments ask for it)


class FormPartnerOut(Schema):
    name: str
    cpf: str
    nationality: str
    marital_status: str
    address: str
    email: str
    phone: str


class PublicFormOut(Schema):
    closed: bool
    company_name: str
    plan_name: str
    submitted: bool = False
    due_days: list[int] = []
    asks_due_day: bool = False
    kind: Literal['company', 'person'] = 'company'
    name: str = ''
    document: str = ''
    email: str = ''
    phone: str = ''
    postal_code: str = ''
    address_street: str = ''
    address_number: str = ''
    address_complement: str = ''
    address_district: str = ''
    address_city: str = ''
    address_state: str = ''
    state_registration: str = ''
    no_state_registration: bool = False
    partners: list[FormPartnerOut] = []


class CnpjIn(Schema):
    document: Annotated[str, Field(max_length=14, pattern=r'^\d*$')]


class CnpjAddressOut(Schema):
    postal_code: str
    street: str
    number: str
    complement: str
    district: str
    city: str
    state: str


class CnpjOut(Schema):
    checked: bool
    name: str
    address: CnpjAddressOut | None


class CepOut(Schema):
    street: str
    district: str
    city: str
    state: str


class FormErrorsOut(Schema):
    errors: dict[str, str]


class SaleOut(ModelSchema):
    company_id: int
    contact_id: int | None
    contact_name: str | None = Field(None, alias='contact.name')
    product_id: int | None
    product_name: str | None = Field(None, alias='product.name')
    plan_id: int | None
    plan_name: str | None = Field(None, alias='plan.name')
    plan_requires_contract: bool
    salesperson_id: int | None
    salesperson_name: str | None = Field(None, alias='salesperson.name')
    delivery_responsible_id: int | None
    scheduler_id: int | None
    effective_scheduler_id: int | None = None
    effective_scheduler_name: str | None = None
    received_amount: Decimal   # realized receivables
    scheduled_amount: Decimal  # planned receivables
    pending_amount: Decimal    # sale amount - received
    is_traffic: bool           # came from a Meta ad click
    contract_signature: SignatureOut | None  # ZapSign document of the contract
    add_on_ids: list[int]
    add_on_names: list[str]
    warnings: list[str] = []  # only when created: charges not generated on Asaas

    class Meta:
        model = Sale
        fields = ['id', 'date', 'amount', 'payment_method', 'payment_terms', 'installments_count', 'invoice_mode',
                  'status', 'notes', 'contract_extras', 'contract_signed_at', 'kiwify_order_id', 'created_at', 'updated_at']

    @staticmethod
    def resolve_plan_requires_contract(obj: Sale) -> bool:
        return obj.plan.requires_contract if obj.plan_id else True

    @staticmethod
    def resolve_contract_signature(obj: Sale):
        return getattr(obj, 'contract_signature', None)

    @staticmethod
    def resolve_add_on_ids(obj: Sale) -> list[int]:
        return [a.pk for a in obj.add_ons.all()]

    @staticmethod
    def resolve_add_on_names(obj: Sale) -> list[str]:
        return [a.name for a in obj.add_ons.all()]

    @staticmethod
    def resolve_pending_amount(obj: Sale) -> Decimal:
        return obj.amount - obj.received_amount  # type:ignore

    @staticmethod
    def resolve_is_traffic(obj: Sale) -> bool:
        return bool(obj.fbclid or obj.ad_id)

    @staticmethod
    def _effective_scheduler(obj: Sale) -> Salesperson | None:
        if obj.scheduler_id:
            return obj.scheduler
        people = {commission.salesperson_id: commission.salesperson for commission in obj.scheduling_commissions}
        return next(iter(people.values())) if len(people) == 1 else None

    @staticmethod
    def resolve_effective_scheduler_id(obj: Sale) -> int | None:
        person = SaleOut._effective_scheduler(obj)
        return person.pk if person else None

    @staticmethod
    def resolve_effective_scheduler_name(obj: Sale) -> str | None:
        person = SaleOut._effective_scheduler(obj)
        return person.name if person else None



class SaleFilters(Schema):
    company_id: list[int] | None = None
    date_from: dt.date | None = None
    date_to: dt.date | None = None
    status: list[SaleStatus] | None = None
    product_id: list[int] | None = None
    salesperson_id: list[int] | None = None
    delivery_responsible_id: list[int] | None = None
    contact_id: list[int] | None = None
    search: str | None = None
    ordering: Literal['date', '-date', 'amount', '-amount', 'created_at', '-created_at'] | None = None


class SalesReportParams(Schema):
    start: dt.date
    end: dt.date


class SalesReportPeriod(Schema):
    period: dt.date
    sold: Decimal
    sales_count: int
    received: Decimal


class SalesReportContract(Schema):
    id: int
    date: dt.date
    amount: Decimal
    collected: Decimal  # realized receivables so far
    contact_name: str | None = Field(None, alias='contact.name')
    company_name: str = Field(alias='company.name')


class SalesReportOut(Schema):
    start: dt.date
    end: dt.date
    total_sold: Decimal
    total_received: Decimal
    total_collected: Decimal  # of the contracts sold in the period
    revenue_realized: Decimal
    revenue_planned: Decimal
    sales_count: int
    periods: list[SalesReportPeriod]
    contracts: list[SalesReportContract]


class CreateCommission(Schema):
    salesperson_id: int
    kind: CommissionKind
    percent: Decimal | None = Field(None, ge=0, le=100, max_digits=5, decimal_places=2)
    fixed_amount: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=2)
    description: str = ''


class CreateStandaloneCommission(Schema):
    """Commission on no sale: fixed value on a company, released and due on `date`."""
    salesperson_id: int
    company_id: int
    date: dt.date
    kind: CommissionKind
    fixed_amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    description: str = Field(min_length=1, max_length=120)


class PatchCommission(Schema):
    salesperson_id: int | None = None
    company_id: int | None = None
    date: dt.date | None = None
    kind: CommissionKind | None = None
    percent: Decimal | None = Field(None, ge=0, le=100, max_digits=5, decimal_places=2)
    fixed_amount: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=2)
    description: str | None = None

    @model_validator(mode='after')
    def reject_null_on_required(self):
        for field in ('salesperson_id', 'company_id', 'date', 'kind', 'description'):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f'{field} cannot be null')
        return self


class CommissionFilters(Schema):
    month: dt.date | None = None  # month the commission is due (sales of the previous month)
    salesperson_id: list[int] | None = None
    company_id: list[int] | None = None
    status: Literal['planned', 'pending', 'paid'] | None = None  # planned: customer hasn't paid yet (month ignored)


class PayCommissions(Schema):
    ids: list[int] = Field(min_length=1, max_length=1000)
    date: dt.date
    subgroup_id: int
    month: dt.date | None = None  # the statement's month


class CommissionOut(Schema):
    id: int
    sale_id: int | None  # None: commission on no sale
    sale_date: dt.date  # without a sale: the commission's own date
    sale_amount: Decimal | None
    contact_name: str | None  # without a sale: the description
    company_id: int
    company_name: str
    tax_rate: Decimal  # of the sale's month
    salesperson_id: int
    salesperson_name: str = Field(alias='salesperson.name')
    kind: CommissionKind
    percent: Decimal | None
    fixed_amount: Decimal | None
    description: str
    amount: Decimal
    payment_id: int | None
    paid_on: dt.date | None = Field(None, alias='payment.date')
    first_payment: dt.date | None = None  # customer's first payment: releases the commission

    @staticmethod
    def resolve_sale_date(obj) -> dt.date:
        return obj.ref_date

    @staticmethod
    def resolve_sale_amount(obj) -> Decimal | None:
        return obj.sale.amount if obj.sale_id else None

    @staticmethod
    def resolve_contact_name(obj) -> str | None:
        return obj.description if not obj.sale_id else obj.sale.contact.name if obj.sale.contact else None

    @staticmethod
    def resolve_company_id(obj) -> int:
        return obj.owner_id

    @staticmethod
    def resolve_company_name(obj) -> str:
        return obj.owner.name

    @staticmethod
    def resolve_amount(obj) -> Decimal:
        from apps.sales.services import commission_amount
        return commission_amount(obj)

    @staticmethod
    def resolve_tax_rate(obj) -> Decimal:
        from apps.sales.services import tax_rate_for
        return tax_rate_for(obj)


class CreateAdjustment(Schema):
    salesperson_id: int
    month: dt.date
    kind: AdjustmentKind | None = None
    description: str = Field(min_length=1, max_length=200)
    amount: Decimal = Field(max_digits=14, decimal_places=2)


class AdjustmentOut(Schema):
    id: int
    salesperson_id: int
    month: dt.date
    kind: AdjustmentKind
    description: str
    amount: Decimal
    payment_id: int | None
    paid_on: dt.date | None = Field(None, alias='payment.date')


class PayAdjustments(Schema):
    salesperson_id: int
    month: dt.date
    date: dt.date
    company_id: int
    subgroup_id: int


class StatementParams(Schema):
    salesperson_id: int
    month: dt.date


class SignedFileOut(Schema):
    url: str


class StatementOut(Schema):
    salesperson: SalespersonOut
    month: dt.date
    sales_month: dt.date
    salary: Decimal
    salary_payment_id: int | None
    salary_paid_on: dt.date | None
    adjustments: list[AdjustmentOut]
    commissions: list[CommissionOut]
    signature: SignatureOut | None


class PaySalary(Schema):
    salesperson_id: int
    month: dt.date
    date: dt.date
    company_id: int
    subgroup_id: int
    amount: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)


class ContractSignatureIn(Schema):
    attachment_id: int | None = None  # null = the generated contract


class ContractOut(Schema):
    html: str
    template_id: int | None
    generated_at: dt.datetime
    updated_at: dt.datetime
    edited: bool


class ContractIn(Schema):
    html: str


class ContractTemplateListOut(Schema):
    id: int
    name: str
    company_id: int
    company_name: str = Field(alias='company.name')
    is_default: bool
    updated_at: dt.datetime


class ContractTemplateOut(ContractTemplateListOut):
    html: str


class ContractTemplateCreate(Schema):
    name: str = Field(min_length=1, max_length=120)
    company_id: int
    html: str = ''
    is_default: bool = False


class ContractTemplatePatch(Schema):
    name: str | None = Field(None, min_length=1, max_length=120)
    html: str | None = None
    is_default: bool | None = None


class ContractFilters(Schema):
    company_id: list[int] | None = None
    status: list[Literal['draft', 'pending', 'signed', 'refused', 'revoked']] | None = None
    search: str | None = None


class ContractListOut(Schema):
    id: int
    sale_id: int
    sale_date: dt.date = Field(alias='sale.date')
    contact_name: str | None = Field(None, alias='sale.contact.name')
    company_id: int = Field(alias='sale.company_id')
    company_name: str = Field(alias='sale.company.name')
    template_name: str | None = Field(None, alias='template.name')
    status: Literal['draft', 'pending', 'signed', 'refused', 'revoked']
    generated_at: dt.datetime
    signed_at: dt.datetime | None = Field(None, alias='sale.contract_signature.signed_at')


class PartnerIn(Schema):
    name: str = Field(min_length=1, max_length=160)
    cpf: str
    nationality: str = Field('', max_length=60)
    marital_status: str = Field('', max_length=60)
    address: str = Field('', max_length=300)
    email: EmailStr | Literal[''] = ''
    phone: str = Field('', max_length=50)


class PartnerPatch(Schema):
    name: str | None = Field(None, min_length=1, max_length=160)
    cpf: str | None = None
    nationality: str | None = Field(None, max_length=60)
    marital_status: str | None = Field(None, max_length=60)
    address: str | None = Field(None, max_length=300)
    email: EmailStr | Literal[''] | None = None
    phone: str | None = Field(None, max_length=50)


class PartnerOut(ModelSchema):
    class Meta:
        model = ContactPartner
        fields = ['id', 'name', 'cpf', 'nationality', 'marital_status', 'address', 'email', 'phone']


class ContractSignedIn(Schema):
    signed_on: dt.date | None = None  # null = not signed


class ShareStatement(Schema):
    salesperson_id: int
    month: dt.date


class StatementShareOut(Schema):
    token: str
    password: str
    expires_at: dt.datetime


class StatementPassword(Schema):
    password: str = Field(min_length=1, max_length=64)


class SalesConfigIO(Schema):
    commission_due: CommissionDue
    seller_percent: Decimal | None = Field(None, ge=0, le=100, max_digits=5, decimal_places=2)
    advisor_percent: Decimal | None = Field(None, ge=0, le=100, max_digits=5, decimal_places=2)
    scheduling_amount: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=2)


class MonthTaxOut(Schema):
    company_id: int
    company_name: str
    default_rate: Decimal
    rate: Decimal | None  # None = default


class MonthTaxParams(Schema):
    month: dt.date


class SetMonthTax(Schema):
    company_id: int
    month: dt.date
    rate: Decimal | None = Field(None, ge=0, le=100, max_digits=5, decimal_places=2)
