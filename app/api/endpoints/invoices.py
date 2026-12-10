from django.http import HttpResponse
from ninja import Query, Router
from ninja.pagination import PageNumberPagination, paginate

from api.schemas.invoices_dto import (
    BulkInvoices,
    BulkInvoicesOut,
    CreateInvoice,
    InvoiceOut,
    InvoiceShareOut,
    IssueInvoices,
    IssueResult,
    PatchInvoice,
    PendingInvoiceFilters,
    PendingInvoiceOut,
    PublicInvoiceOut,
    ShareInvoices,
    SharePassword,
)
from apps.finance import services
from apps.integrations.invoices import issue_invoices_service
from apps.users.permissions import CHANGE, VIEW, require_permission

# An invoice is part of its transaction: same permission module
router = Router(tags=['Invoices'])


@router.post('/invoice', response={201: InvoiceOut})
@require_permission('transactions', CHANGE)
def create_invoice_endpoint(request, data: CreateInvoice):
    return 201, services.create_invoice_service(user=request.user, **data.dict())


@router.get('/invoice', response=list[InvoiceOut])
@require_permission('transactions', VIEW)
def list_invoices_endpoint(request, transaction_id: int):
    return services.list_invoices_service(user=request.user, transaction_id=transaction_id)


@router.get('/invoice/pending', response=list[PendingInvoiceOut])
@paginate(PageNumberPagination, page_size=50)
@require_permission('transactions', VIEW)
def pending_invoices_endpoint(request, filters: Query[PendingInvoiceFilters]):
    return services.pending_invoices_service(user=request.user, **filters.dict())


@router.post('/invoice/bulk', response=BulkInvoicesOut)
@require_permission('transactions', CHANGE)
def bulk_invoices_endpoint(request, data: BulkInvoices):
    fields = data.dict()
    action, ids = fields.pop('action'), fields.pop('ids')
    target_kind = fields.pop('target_kind')
    if action == 'kind' and target_kind is None:
        # With no separate target_kind, `kind` is the action value rather than a pending-list filter.
        target_kind = fields.pop('kind')
    return services.bulk_invoices_service(
        user=request.user, action=action, ids=ids, target_kind=target_kind, **fields
    )


@router.post('/invoice/share', response=InvoiceShareOut)
@require_permission('transactions', CHANGE)
def share_invoices_endpoint(request, data: ShareInvoices):
    filters = data.dict(exclude={'ids'})
    ids = data.ids or list(services.pending_invoices_service(user=request.user, **filters).values_list('pk', flat=True))
    share, password = services.share_invoices_service(user=request.user, ids=ids)
    return {'token': share.token, 'password': password, 'expires_at': share.expires_at}


@router.post('/invoice/issue', response=list[IssueResult])
@require_permission('transactions', CHANGE)
def issue_invoices_endpoint(request, data: IssueInvoices):
    """Revenue NFs via Bling (product) / Asaas (service), each on its own; also issues again one that failed."""
    return issue_invoices_service(user=request.user, invoice_ids=data.ids, source='invoice_issue')


@router.post('/public/invoices/{token}', auth=None, response=list[PublicInvoiceOut])
def public_invoices_endpoint(request, token: str, data: SharePassword):
    return services.public_invoices_service(token=token, password=data.password)


@router.post('/public/invoices/{token}/zip', auth=None)
def public_invoices_zip_endpoint(request, token: str, data: SharePassword):
    content = services.invoices_zip(services.public_invoices_service(token=token, password=data.password))
    response = HttpResponse(content, content_type='application/zip')
    response['Content-Disposition'] = 'attachment; filename="notas-fiscais.zip"'
    return response


@router.get('/invoice/{invoice_id}', response=InvoiceOut)
@require_permission('transactions', VIEW)
def get_invoice_endpoint(request, invoice_id: int):
    return services.get_invoice_service(user=request.user, invoice_id=invoice_id)


@router.patch('/invoice/{invoice_id}', response=InvoiceOut)
@require_permission('transactions', CHANGE)
def update_invoice_endpoint(request, invoice_id: int, data: PatchInvoice):
    return services.update_invoice_service(
        user=request.user, invoice_id=invoice_id, **data.dict(exclude_unset=True)
    )


@router.delete('/invoice/{invoice_id}', response={204: None})
@require_permission('transactions', CHANGE)
def delete_invoice_endpoint(request, invoice_id: int):
    services.delete_invoice_service(user=request.user, invoice_id=invoice_id)
    return 204, None
