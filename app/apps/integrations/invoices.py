"""Issuing on demand (e.g. the assistant) the NFs a revenue requires: product NF-e via Bling, service NFS-e via Asaas
(linked to the receivable's charge when it has one, else standalone for the customer)."""

import time

import pghistory
from django.core.exceptions import ValidationError

from apps.companies.services import list_companies_service
from apps.finance.models import Invoice, InvoiceKind, TransactionStatus, TransactionType
from apps.finance.services import INVOICE_ISSUE_REQUIRES_REALIZED
from apps.integrations import asaas, bling
from apps.integrations.models import BlingConfig
from apps.users.models import User

MAX = 50
BUDGET = 80  # seconds; the request dies at gunicorn's 120 s


def problem(invoice: Invoice) -> str:
    """Why this NF can't be issued now ('' when it can); only the system's data, no API call."""
    tx = invoice.transaction
    if tx.type != TransactionType.INFLOW:
        return 'NF a receber do fornecedor, não a emitir'
    if invoice.done:
        return 'NF já emitida'
    if tx.status != TransactionStatus.REALIZED:
        return INVOICE_ISSUE_REQUIRES_REALIZED
    if invoice.asaas_id or (invoice.bling_id and not invoice.error):  # a rejected Bling NF-e keeps its id and is sent again
        return 'NF já enviada para emissão'
    try:
        if invoice.kind == InvoiceKind.PRODUCT:
            config = BlingConfig.objects.filter(company_id=tx.company_id).exclude(refresh_token='').first()  # type:ignore
            if config is None:
                raise ValidationError('Empresa sem integração com o Bling autorizada')
            bling.check_product(config, invoice)
        else:
            asaas.check_service_name(asaas._config(tx.company_id))  # type:ignore
            asaas._customer_body(tx.contact)
    except ValidationError as e:
        return '; '.join(e.messages)
    return ''


def issuable(user: User, invoice_ids: list[int]) -> list[tuple[int, Invoice | None, str]]:
    """Each id (once, in order) with its NF (None if missing or of a company without access) and its problem()."""
    found = Invoice.objects.filter(pk__in=invoice_ids, transaction__company__in=list_companies_service(user=user)) \
        .select_related('transaction__contact', 'transaction__series', 'transaction__sale__product', 'transaction__sale__plan')
    found = {i.pk: i for i in found}
    return [(pk, found.get(pk), problem(found[pk]) if pk in found else 'NF não encontrada (ou de uma empresa sem acesso)')
            for pk in dict.fromkeys(invoice_ids)]


def _issue(invoice: Invoice) -> str:
    """'' when sent (or authorized); else why not. Bling answers right away; Asaas confirms by webhook."""
    tx = invoice.transaction
    if invoice.kind == InvoiceKind.PRODUCT:
        return bling.issue_service(invoice_id=invoice.pk).error
    config = asaas._config(tx.company_id)  # type:ignore
    payment = asaas.request(config, 'GET', f'/payments/{tx.asaas_id}') if tx.asaas_id else None
    asaas.request_nfse(config, tx, payment)
    return ''


def issue_invoices_service(*, user: User, invoice_ids: list[int], source: str) -> list[dict]:
    """Issues each NF on its own: one failing keeps the others. [{invoice_id, ok, message}] in the given order.
    No transaction around each one: what Bling/Asaas already hold (ids, refreshed tokens) must stay saved."""
    if len(invoice_ids) > MAX:
        raise ValidationError(f'No máximo {MAX} notas por vez')
    deadline, results = time.monotonic() + BUDGET, []
    for pk, invoice, reason in issuable(user, invoice_ids):
        if not reason and time.monotonic() > deadline:  # ponytail: time budget, a background queue if 50 ever is too slow
            reason = 'não enviada: tempo esgotado, peça de novo'
        if not reason:
            with pghistory.context(user=user.pk, source=source):
                try:
                    reason = _issue(invoice)  # type:ignore
                except ValidationError as e:
                    reason = '; '.join(e.messages)
                except (KeyError, TypeError) as e:  # odd API answer: this NF fails, the others go on
                    reason = f'resposta inesperada: {e}'
                if reason:  # on the NF until it goes through (cleared by request_nfse / bling.sync_service)
                    Invoice.objects.filter(pk=pk).update(error=reason[:1000])
        results.append({'invoice_id': pk, 'ok': not reason, 'message': reason or 'enviada para emissão'})
    return results
