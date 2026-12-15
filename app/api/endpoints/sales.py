from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.utils import timezone
from django.utils.text import slugify
from ninja import File, Form, Query, Router
from ninja.files import UploadedFile
from ninja.pagination import PageNumberPagination, paginate
from ninja.throttling import AnonRateThrottle

from api.schemas.sales_dto import (
    AdjustmentOut,
    CreateAdjustment,
    PayAdjustments,
    CommissionFilters,
    ContractIn,
    ContractOut,
    ContractSignatureIn,
    ContractSignatureOut,
    ContractFormIn,
    ContractFormOut,
    CnpjIn,
    CnpjOut,
    CepOut,
    FormErrorsOut,
    PublicFormOut,
    ContractSignedIn,
    ContractFilters,
    ContractListOut,
    ContractTemplateCreate,
    ContractTemplateListOut,
    ContractTemplateOut,
    ContractTemplatePatch,
    PartnerIn,
    PartnerOut,
    PartnerPatch,
    CommissionOut,
    CreateCommission,
    CreateStandaloneCommission,
    PatchCommission,
    PayCommissions,
    PaySalary,
    ShareStatement,
    SignatureOut,
    SignedFileOut,
    StatementPassword,
    StatementShareOut,
    StatementOut,
    StatementParams,
    AddOnCreate,
    AddOnOut,
    AddOnPatch,
    CreateSale,
    GenerateReceivables,
    RedoReceivablesOut,
    LinkReceivables,
    NamedCreate,
    PatchSale,
    PlanCreate,
    PlanOut,
    PlanPatch,
    ProductOut,
    ProductPatch,
    SaleFilters,
    SaleOut,
    SaleSuggestionOut,
    SalespersonCreate,
    SalespersonOut,
    SalespersonPatch,
    SalesReportOut,
    SalesReportParams,
    SalesConfigIO,
    MonthTaxOut,
    MonthTaxParams,
    SetMonthTax,
)
from api.schemas.invoices_dto import PendingInvoiceOut
from api.schemas.transactions_dto import TransactionOut
from apps.finance import services as finance_services
from apps.finance.exporter import XLSX_CONTENT_TYPE
from apps.integrations import lookups
from apps.sales import contract, contract_form, selectors, services
from apps.sales.models import SalesConfig
from apps.sales.exporter import commissions_xlsx, sales_report_xlsx
from apps.sales.statement_pdf import statement_pdf
from apps.users.permissions import CHANGE, CREATE, DELETE, VIEW, check_permission, require_permission

router = Router(tags=['Sales'])


# Products

@router.get('/product', response=list[ProductOut])
@require_permission('sales', VIEW)
def list_products_endpoint(request, active: bool | None = None):
    return services.list_products_service(active=active)


@router.post('/product', response={201: ProductOut})
@require_permission('sales', CREATE)
def create_product_endpoint(request, data: NamedCreate):
    return 201, services.create_product_service(name=data.name)


@router.patch('/product/{product_id}', response=ProductOut)
@require_permission('sales', CHANGE)
def update_product_endpoint(request, product_id: int, data: ProductPatch):
    return services.update_product_service(product_id=product_id, **data.dict(exclude_unset=True, exclude_none=True))


@router.delete('/product/{product_id}', response={204: None})
@require_permission('sales', DELETE)
def delete_product_endpoint(request, product_id: int):
    services.delete_product_service(product_id=product_id)
    return 204, None


# Plans (Pipedrive "plano"): the product NF-e items

@router.get('/plan', response=list[PlanOut])
@require_permission('sales', VIEW)
def list_plans_endpoint(request, active: bool | None = None):
    return services.list_plans_service(active=active)


@router.post('/plan', response={201: PlanOut})
@require_permission('sales', CREATE)
def create_plan_endpoint(request, data: PlanCreate):
    return 201, services.create_plan_service(**data.dict())


@router.patch('/plan/{plan_id}', response=PlanOut)
@require_permission('sales', CHANGE)
def update_plan_endpoint(request, plan_id: int, data: PlanPatch):
    return services.update_plan_service(plan_id=plan_id, **data.dict(exclude_unset=True, exclude_none=True))


@router.delete('/plan/{plan_id}', response={204: None})
@require_permission('sales', DELETE)
def delete_plan_endpoint(request, plan_id: int):
    services.delete_plan_service(plan_id=plan_id)
    return 204, None


# Add-ons ("adicionais"): extra deliveries sold with a plan

@router.get('/add-on', response=list[AddOnOut])
@require_permission('sales', VIEW)
def list_add_ons_endpoint(request, active: bool | None = None):
    return services.list_add_ons_service(active=active)


@router.post('/add-on', response={201: AddOnOut})
@require_permission('sales', CREATE)
def create_add_on_endpoint(request, data: AddOnCreate):
    return 201, services.create_add_on_service(**data.dict())


@router.patch('/add-on/{add_on_id}', response=AddOnOut)
@require_permission('sales', CHANGE)
def update_add_on_endpoint(request, add_on_id: int, data: AddOnPatch):
    return services.update_add_on_service(add_on_id=add_on_id, **data.dict(exclude_unset=True, exclude_none=True))


@router.delete('/add-on/{add_on_id}', response={204: None})
@require_permission('sales', DELETE)
def delete_add_on_endpoint(request, add_on_id: int):
    services.delete_add_on_service(add_on_id=add_on_id)
    return 204, None


# Salespeople

@router.get('/salesperson', response=list[SalespersonOut])
@require_permission('sales', VIEW)
def list_salespeople_endpoint(request, active: bool | None = None):
    return services.list_salespeople_service(active=active)


@router.post('/salesperson', response={201: SalespersonOut})
@require_permission('sales', CREATE)
def create_salesperson_endpoint(request, data: SalespersonCreate):
    return 201, services.create_salesperson_service(**data.dict())


@router.patch('/salesperson/{salesperson_id}', response=SalespersonOut)
@require_permission('sales', CHANGE)
def update_salesperson_endpoint(request, salesperson_id: int, data: SalespersonPatch):
    fields = data.dict(exclude_unset=True)
    for field in ('name', 'email', 'active', 'monthly_salary', 'earns_commission'):  # only user_id may be nulled (unlink login)
        if fields.get(field, ...) is None:
            fields.pop(field)
    return services.update_salesperson_service(salesperson_id=salesperson_id, **fields)


@router.delete('/salesperson/{salesperson_id}', response={204: None})
@require_permission('sales', DELETE)
def delete_salesperson_endpoint(request, salesperson_id: int):
    services.delete_salesperson_service(salesperson_id=salesperson_id)
    return 204, None


# Sales

@router.post('/sale', response={201: SaleOut})
@require_permission('sales', CREATE)
def create_sale_endpoint(request, data: CreateSale):
    warnings: list[str] = []
    sale = services.create_sale_service(user=request.user, warnings=warnings, **data.dict())
    sale.warnings = warnings  # type:ignore
    return 201, sale


@router.get('/sale', response=list[SaleOut])
@paginate(PageNumberPagination, page_size=50)
@require_permission('sales', VIEW)
def list_sales_endpoint(request, filters: Query[SaleFilters]):
    return services.list_sales_service(user=request.user, **filters.dict())


@router.get('/sale/suggestions', response=list[SaleSuggestionOut])
@require_permission('sales', VIEW)
def list_sale_suggestions_endpoint(
    request, contact_id: int | None = None, company_id: int | None = None, search: str | None = None,
):
    return services.list_sale_suggestions_service(
        user=request.user, contact_id=contact_id, company_id=company_id, search=search,
    )


@router.get('/sale/{sale_id}', response=SaleOut)
@require_permission('sales', VIEW)
def get_sale_endpoint(request, sale_id: int):
    services.refresh_contract_signature_service(user=request.user, sale_id=sale_id)
    return services.get_sale_service(user=request.user, sale_id=sale_id)


@router.patch('/sale/{sale_id}', response=SaleOut)
@require_permission('sales', CHANGE)
def update_sale_endpoint(request, sale_id: int, data: PatchSale):
    return services.update_sale_service(user=request.user, sale_id=sale_id, **data.dict(exclude_unset=True))


@router.delete('/sale/{sale_id}', response={204: None})
@require_permission('sales', DELETE)
def delete_sale_endpoint(request, sale_id: int):
    services.delete_sale_service(user=request.user, sale_id=sale_id)
    return 204, None


@router.post('/sale/{sale_id}/contract/signature', response=ContractSignatureOut)
@require_permission('sales', CHANGE)
def send_contract_signature_endpoint(request, sale_id: int, data: ContractSignatureIn):
    return services.request_contract_signature_service(user=request.user, sale_id=sale_id, **data.dict())


@router.post('/sale/{sale_id}/contract/signature/refresh', response=SignatureOut | None)
@require_permission('sales', CHANGE)
def refresh_contract_signature_endpoint(request, sale_id: int):
    return services.refresh_contract_signature_service(user=request.user, sale_id=sale_id, force=True)


@router.post('/sale/{sale_id}/contract/signature/revoke', response=SignatureOut)
@require_permission('sales', CHANGE)
def revoke_contract_signature_endpoint(request, sale_id: int):
    return services.revoke_contract_signature_service(user=request.user, sale_id=sale_id)


@router.get('/sale/{sale_id}/contract/signature/file', response=SignedFileOut)
@require_permission('sales', VIEW)
def contract_signature_file_endpoint(request, sale_id: int):
    return {'url': services.contract_signed_file_service(user=request.user, sale_id=sale_id)}


def _form_out(form) -> dict | None:
    if form is None:
        return None
    return {'token': form.token, 'sent_at': form.sent_at, 'submitted_at': form.submitted_at, 'due_day': form.due_day, 'closed': not contract_form.is_open(form)}


@router.get('/sale/{sale_id}/contract/form', response=ContractFormOut | None)
@require_permission('sales', VIEW)
def get_contract_form_endpoint(request, sale_id: int):
    return _form_out(contract_form.get_contract_form_service(user=request.user, sale_id=sale_id))


@router.post('/sale/{sale_id}/contract/form', response=ContractFormOut)
@require_permission('sales', CHANGE)
def create_contract_form_endpoint(request, sale_id: int):
    return _form_out(contract_form.get_contract_form_service(user=request.user, sale_id=sale_id, create=True))


@router.post('/sale/{sale_id}/contract/form/send', response=ContractFormOut)
@require_permission('sales', CHANGE)
def send_contract_form_endpoint(request, sale_id: int):
    return _form_out(contract_form.send_contract_form_service(
        user=request.user, sale_id=sale_id, base_url=request.build_absolute_uri('/')))


# Public customer form: no session, the token is the access; throttled per IP
PUBLIC = {'auth': None, 'throttle': [AnonRateThrottle('60/m')]}


@router.get('/public/contract-form/{token}', response=PublicFormOut, **PUBLIC)
def public_contract_form_endpoint(request, token: str):
    return contract_form.public_form_service(token=token)


@router.post('/public/contract-form/{token}/cnpj', response={200: CnpjOut, 422: FormErrorsOut}, **PUBLIC)
def public_contract_form_cnpj_endpoint(request, token: str, data: CnpjIn):
    try:
        return contract_form.check_cnpj_service(token=token, document=data.document)
    except ValidationError as e:
        return 422, {'errors': {k: v[0] for k, v in e.message_dict.items()}}


@router.get('/public/contract-form/{token}/cep/{cep}', response=CepOut, **PUBLIC)
def public_contract_form_cep_endpoint(request, token: str, cep: str):
    contract_form.form_by_token(token)
    if not (len(cep) == 8 and cep.isdigit()):
        raise ValidationError('CEP inválido')
    return lookups.lookup_cep(cep)


@router.post('/public/contract-form/{token}', response={204: None, 422: FormErrorsOut}, **PUBLIC)
def submit_public_contract_form_endpoint(request, token: str, data: ContractFormIn):
    values = data.dict()
    values['address_state'] = values['address_state'].upper()
    try:
        contract_form.submit_contract_form_service(token=token, data=values, base_url=request.build_absolute_uri('/'))
    except ValidationError as e:
        if not hasattr(e, 'error_dict'):
            raise
        return 422, {'errors': {k: v[0] for k, v in e.message_dict.items()}}
    return 204, None


@router.get('/sale/{sale_id}/contract', response=ContractOut | None)
@require_permission('sales', VIEW)
def get_contract_endpoint(request, sale_id: int):
    return contract.get_contract_service(user=request.user, sale_id=sale_id)


@router.post('/sale/{sale_id}/contract/generate', response=ContractOut)
@require_permission('sales', CHANGE)
def generate_contract_endpoint(request, sale_id: int, template_id: int | None = None):
    return contract.generate_contract_service(user=request.user, sale_id=sale_id, template_id=template_id)


@router.put('/sale/{sale_id}/contract', response=ContractOut)
@require_permission('sales', CHANGE)
def update_contract_endpoint(request, sale_id: int, data: ContractIn):
    return contract.update_contract_service(user=request.user, sale_id=sale_id, html=data.html)


@router.get('/sale/{sale_id}/contract/pdf')
@require_permission('sales', VIEW)
def contract_pdf_endpoint(request, sale_id: int):
    draft = contract.get_contract_service(user=request.user, sale_id=sale_id)
    if draft is None:
        raise ValidationError('Gere o contrato primeiro')
    response = HttpResponse(contract.contract_pdf(draft), content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="contrato-{sale_id}.pdf"'
    return response


@router.get('/sale/{sale_id}/partners', response=list[PartnerOut])
@require_permission('sales', VIEW)
def list_partners_endpoint(request, sale_id: int):
    return contract.list_partners_service(user=request.user, sale_id=sale_id)


@router.post('/sale/{sale_id}/partners', response={201: PartnerOut})
@require_permission('sales', CHANGE)
def create_partner_endpoint(request, sale_id: int, data: PartnerIn):
    return 201, contract.create_partner_service(user=request.user, sale_id=sale_id, **data.dict())


@router.patch('/sale/{sale_id}/partners/{partner_id}', response=PartnerOut)
@require_permission('sales', CHANGE)
def update_partner_endpoint(request, sale_id: int, partner_id: int, data: PartnerPatch):
    fields = {k: v for k, v in data.dict(exclude_unset=True).items() if v is not None}
    return contract.update_partner_service(user=request.user, sale_id=sale_id, partner_id=partner_id, **fields)


@router.delete('/sale/{sale_id}/partners/{partner_id}', response={204: None})
@require_permission('sales', CHANGE)
def delete_partner_endpoint(request, sale_id: int, partner_id: int):
    contract.delete_partner_service(user=request.user, sale_id=sale_id, partner_id=partner_id)
    return 204, None


@router.get('/contract', response=list[ContractListOut])
@paginate(PageNumberPagination, page_size=50)
@require_permission('sales', VIEW)
def list_contracts_endpoint(request, filters: Query[ContractFilters]):
    return contract.list_contracts_service(user=request.user, **filters.dict())


@router.get('/contract-key', response=list[str])
@require_permission('sales', VIEW)
def list_contract_keys_endpoint(request):
    return contract.KEYS


@router.get('/contract-template', response=list[ContractTemplateListOut])
@require_permission('sales', VIEW)
def list_contract_templates_endpoint(request):
    return contract.list_templates_service(user=request.user)


@router.post('/contract-template', response={201: ContractTemplateOut})
@require_permission('sales', CREATE)
def create_contract_template_endpoint(request, data: ContractTemplateCreate):
    return 201, contract.create_template_service(user=request.user, **data.dict())


@router.post('/contract-template/import', response={201: ContractTemplateOut})
@require_permission('sales', CREATE)
def import_contract_template_endpoint(request, company_id: Form[int], file: File[UploadedFile]):
    return 201, contract.import_docx_service(user=request.user, company_id=company_id, file=file)


@router.get('/contract-template/{template_id}', response=ContractTemplateOut)
@require_permission('sales', VIEW)
def get_contract_template_endpoint(request, template_id: int):
    return contract.list_templates_service(user=request.user).get(pk=template_id)


@router.patch('/contract-template/{template_id}', response=ContractTemplateOut)
@require_permission('sales', CHANGE)
def update_contract_template_endpoint(request, template_id: int, data: ContractTemplatePatch):
    return contract.update_template_service(user=request.user, template_id=template_id, **data.dict(exclude_unset=True))


@router.post('/contract-template/{template_id}/duplicate', response={201: ContractTemplateOut})
@require_permission('sales', CREATE)
def duplicate_contract_template_endpoint(request, template_id: int):
    return 201, contract.duplicate_template_service(user=request.user, template_id=template_id)


@router.delete('/contract-template/{template_id}', response={204: None})
@require_permission('sales', DELETE)
def delete_contract_template_endpoint(request, template_id: int):
    contract.delete_template_service(user=request.user, template_id=template_id)
    return 204, None


@router.put('/sale/{sale_id}/contract/signed', response=SaleOut)
@require_permission('sales', CHANGE)
def set_contract_signed_endpoint(request, sale_id: int, data: ContractSignedIn):
    return services.set_contract_signed_service(user=request.user, sale_id=sale_id, **data.dict())


@router.get('/sale/{sale_id}/invoices', response=list[PendingInvoiceOut])
@require_permission('transactions', VIEW)
def list_sale_invoices_endpoint(request, sale_id: int):
    return finance_services.sale_invoices_service(user=request.user, sale_id=sale_id)


@router.get('/sale/{sale_id}/receivables', response=list[TransactionOut])
@require_permission('sales', VIEW)
def list_receivables_endpoint(request, sale_id: int):
    check_permission(request.user, 'transactions', VIEW)
    sale = services.get_sale_service(user=request.user, sale_id=sale_id)
    return sale.receivables.select_related('company', 'subgroup', 'account', 'contact', 'sale__plan').order_by('date', 'id')


@router.post('/sale/{sale_id}/receivables', response={201: list[TransactionOut]})
@require_permission('sales', CHANGE)
def generate_receivables_endpoint(request, sale_id: int, data: GenerateReceivables):
    check_permission(request.user, 'transactions', CREATE)  # creates transactions too
    return 201, services.generate_receivables_service(user=request.user, sale_id=sale_id, **data.dict())


@router.post('/sale/{sale_id}/receivables/redo', response=RedoReceivablesOut)
@require_permission('sales', CHANGE)
def redo_receivables_endpoint(request, sale_id: int, data: GenerateReceivables):
    check_permission(request.user, 'transactions', CREATE)
    check_permission(request.user, 'transactions', DELETE)
    return services.redo_receivables_service(user=request.user, sale_id=sale_id, **data.dict())


@router.get('/sale/{sale_id}/receivables/candidates', response=list[TransactionOut])
@require_permission('sales', VIEW)
def list_receivable_candidates_endpoint(request, sale_id: int):
    check_permission(request.user, 'transactions', VIEW)
    return services.unlinked_receivables_service(user=request.user, sale_id=sale_id)


@router.post('/sale/{sale_id}/receivables/link', response=list[TransactionOut])
@require_permission('sales', CHANGE)
def link_receivables_endpoint(request, sale_id: int, data: LinkReceivables):
    check_permission(request.user, 'transactions', CHANGE)  # links existing transactions
    return services.link_receivables_service(user=request.user, sale_id=sale_id, **data.dict())


# Commissions

@router.get('/sale/{sale_id}/commissions', response=list[CommissionOut])
@require_permission('sales', VIEW)
def list_sale_commissions_endpoint(request, sale_id: int):
    return services.list_sale_commissions_service(user=request.user, sale_id=sale_id)


@router.post('/sale/{sale_id}/commissions', response={201: CommissionOut})
@require_permission('sales', CHANGE)
def create_commission_endpoint(request, sale_id: int, data: CreateCommission):
    return 201, services.create_commission_service(user=request.user, sale_id=sale_id, **data.dict())


@router.post('/commission', response={201: CommissionOut})
@require_permission('sales', CHANGE)
def create_standalone_commission_endpoint(request, data: CreateStandaloneCommission):
    return 201, services.create_standalone_commission_service(user=request.user, **data.dict())


@router.get('/commission', response=list[CommissionOut])
@require_permission('sales', VIEW)
def list_commissions_endpoint(request, filters: Query[CommissionFilters]):
    return services.list_commissions_service(user=request.user, **filters.dict())


@router.get('/commission/export')
@require_permission('sales', VIEW)
def export_commissions_endpoint(request, filters: Query[CommissionFilters]):
    response = HttpResponse(
        commissions_xlsx(services.list_commissions_service(user=request.user, **filters.dict())),
        content_type=XLSX_CONTENT_TYPE,
    )
    response['Content-Disposition'] = f'attachment; filename="comissoes-{timezone.localdate():%Y-%m-%d}.xlsx"'
    return response


@router.post('/commission/pay', response=list[TransactionOut])
@require_permission('sales', CHANGE)
def pay_commissions_endpoint(request, data: PayCommissions):
    check_permission(request.user, 'transactions', CREATE)  # creates the outflows
    return services.pay_commissions_service(user=request.user, **data.dict())


@router.get('/commission/statement', response=StatementOut)
@require_permission('sales', VIEW)
def commission_statement_endpoint(request, params: Query[StatementParams]):
    return services.salary_statement_service(user=request.user, **params.dict())


@router.get('/commission/statement/pdf')
@require_permission('sales', VIEW)
def commission_statement_pdf_endpoint(request, params: Query[StatementParams]):
    statement = services.salary_statement_service(user=request.user, **params.dict())
    response = HttpResponse(statement_pdf(statement), content_type='application/pdf')
    response['Content-Disposition'] = (
        f'inline; filename="demonstrativo-{slugify(statement["salesperson"].name)}-{statement["month"]:%Y-%m}.pdf"')
    return response


@router.post('/commission/statement/share', response=StatementShareOut)
@require_permission('sales', CHANGE)
def share_statement_endpoint(request, data: ShareStatement):
    share, password = services.share_statement_service(user=request.user, **data.dict())
    return {'token': share.token, 'password': password, 'expires_at': share.expires_at}


@router.post('/commission/statement/signature', response=SignatureOut)
@require_permission('sales', CHANGE)
def send_statement_signature_endpoint(request, data: ShareStatement):
    return services.send_statement_signature_service(user=request.user, **data.dict())


@router.post('/commission/statement/signature/revoke', response=SignatureOut)
@require_permission('sales', CHANGE)
def revoke_statement_signature_endpoint(request, data: ShareStatement):
    return services.revoke_statement_signature_service(user=request.user, **data.dict())


@router.get('/commission/statement/signature/file', response=SignedFileOut)
@require_permission('sales', VIEW)
def statement_signature_file_endpoint(request, params: Query[StatementParams]):
    return {'url': services.statement_signed_file_service(user=request.user, **params.dict())}


@router.post('/public/statement/{token}', auth=None, response=StatementOut)
def public_statement_endpoint(request, token: str, data: StatementPassword):
    return services.public_statement_service(token=token, password=data.password)


@router.post('/adjustment', response={201: AdjustmentOut})
@require_permission('sales', CHANGE)
def create_adjustment_endpoint(request, data: CreateAdjustment):
    return 201, services.create_adjustment_service(user=request.user, **data.dict())


@router.post('/adjustment/pay', response=list[TransactionOut])
@require_permission('sales', CHANGE)
def pay_adjustments_endpoint(request, data: PayAdjustments):
    check_permission(request.user, 'transactions', CREATE)  # creates the outflow/reversal
    return services.pay_adjustments_service(user=request.user, **data.dict())


@router.delete('/adjustment/{adjustment_id}', response={204: None})
@require_permission('sales', CHANGE)
def delete_adjustment_endpoint(request, adjustment_id: int):
    services.delete_adjustment_service(user=request.user, adjustment_id=adjustment_id)
    return 204, None


@router.post('/salary/pay', response=TransactionOut)
@require_permission('sales', CHANGE)
def pay_salary_endpoint(request, data: PaySalary):
    check_permission(request.user, 'transactions', CREATE)  # creates the outflow
    return services.pay_salary_service(user=request.user, **data.dict())


@router.get('/commission/tax', response=list[MonthTaxOut])
@require_permission('sales', VIEW)
def list_month_taxes_endpoint(request, params: Query[MonthTaxParams]):
    return services.list_month_taxes_service(user=request.user, month=params.month)


@router.put('/commission/tax', response={204: None})
@require_permission('sales', CHANGE)
def set_month_tax_endpoint(request, data: SetMonthTax):
    services.set_month_tax_service(user=request.user, **data.dict())
    return 204, None


@router.get('/commission/config', response=SalesConfigIO)
@require_permission('sales', VIEW)
def get_sales_config_endpoint(request):
    return SalesConfig.get()


@router.put('/commission/config', response=SalesConfigIO)
@require_permission('sales', CHANGE)
def update_sales_config_endpoint(request, data: SalesConfigIO):
    config = SalesConfig.get()
    for field, value in data.dict(exclude_unset=True).items():  # empty value = role without commission
        setattr(config, field, value)
    config.save()
    return config


@router.patch('/commission/{commission_id}', response=CommissionOut)
@require_permission('sales', CHANGE)
def update_commission_endpoint(request, commission_id: int, data: PatchCommission):
    return services.update_commission_service(
        user=request.user, commission_id=commission_id, **data.dict(exclude_unset=True)
    )


@router.delete('/commission/{commission_id}', response={204: None})
@require_permission('sales', CHANGE)
def delete_commission_endpoint(request, commission_id: int):
    services.delete_commission_service(user=request.user, commission_id=commission_id)
    return 204, None


# Report

@router.get('/reports/sales', response=SalesReportOut)
@require_permission('reports', VIEW)
def sales_report_endpoint(request, params: Query[SalesReportParams], filters: Query[SaleFilters]):
    check_permission(request.user, 'sales', VIEW)
    return selectors.sales_report_selector(user=request.user, **params.dict(), **filters.dict())


@router.get('/reports/sales/export')
@require_permission('reports', VIEW)
def export_sales_report_endpoint(request, params: Query[SalesReportParams], filters: Query[SaleFilters]):
    check_permission(request.user, 'sales', VIEW)
    report = selectors.sales_report_selector(user=request.user, **params.dict(), **filters.dict())
    response = HttpResponse(sales_report_xlsx(report), content_type=XLSX_CONTENT_TYPE)
    response['Content-Disposition'] = f'attachment; filename="vendas-recebido-{params.start:%Y-%m}-{params.end:%Y-%m}.xlsx"'
    return response
