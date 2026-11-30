"""Asaas reconciliation: charges paid on Asaas whose installment is still "Previsto" in the system
(charge made outside the system, webhook lost, paid before the integration...).

Preview first (nothing written): each paid charge gets its installment, found by
  1. the charge id already on an installment,
  2. the externalReference "tx-<id>" the system puts on its charges,
  3. the customer's CPF/CNPJ: their planned installment with the same amount, closest due date; else the closest
     one with a smaller amount (paid with fine/interest) within MAX_DAYS of the due date.
Then the person confirms the lines; each one is settled on the payment date with the amount paid and linked to the
charge. No NF is issued here (old payments may already have theirs).
"""

import datetime as dt
import re
from decimal import Decimal

import pghistory
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.companies.services import list_companies_service
from apps.finance.models import Contact, Transaction, TransactionStatus, TransactionType
from apps.integrations.asaas import _config, request
from apps.users.models import User

PAID = ('RECEIVED', 'CONFIRMED', 'RECEIVED_IN_CASH')
MAX_DAYS = 45  # a different amount only matches an installment due this close to the charge's due date
PAGE = 100


def _paid_charges(config, date_from: dt.date, date_to: dt.date) -> list[dict]:
    out = []
    for status in PAID:  # the API filters one status at a time
        offset = 0
        while True:
            page = request(config, 'GET', '/payments', status=status, limit=PAGE, offset=offset,
                           **{'paymentDate[ge]': date_from.isoformat(), 'paymentDate[le]': date_to.isoformat()})
            out += [p for p in page.get('data', []) if not p.get('deleted')]
            if not page.get('hasMore'):
                break
            offset += PAGE
    return out


def _paid_on(p: dict) -> dt.date:
    return dt.date.fromisoformat(p.get('clientPaymentDate') or p.get('paymentDate'))


def _tx_out(tx: Transaction | None) -> dict | None:
    return tx and {'id': tx.pk, 'date': tx.date, 'amount': tx.amount, 'reference': tx.reference,
                   'contact_name': tx.contact.name if tx.contact else None}


def reconcile_preview_service(*, user: User, company_id: int, date_from: dt.date, date_to: dt.date) -> list[dict]:
    company = list_companies_service(user=user).get(pk=company_id)
    config = _config(company.pk)
    planned = Transaction.objects.filter(company=company, type=TransactionType.INFLOW, status=TransactionStatus.PLANNED) \
        .select_related('contact')
    customers: dict[str, dict] = {}
    used: set[int] = set()
    rows = []
    for p in sorted(_paid_charges(config, date_from, date_to), key=lambda x: x.get('paymentDate') or ''):
        value, due = Decimal(str(p['value'])), dt.date.fromisoformat(p['dueDate'])
        linked = Transaction.objects.filter(asaas_id=p['id']).select_related('contact').first()
        if linked and linked.status == TransactionStatus.REALIZED:
            continue  # already settled: nothing to do
        if p['customer'] not in customers:
            customers[p['customer']] = request(config, 'GET', f'/customers/{p["customer"]}')
        customer = customers[p['customer']]
        tx, reason = linked, 'Cobrança ligada a esta parcela'
        ref = str(p.get('externalReference') or '')
        if tx is None and ref.startswith('tx-') and ref[3:].isdigit():
            tx, reason = planned.filter(pk=int(ref[3:])).first(), 'Cobrança criada pelo sistema'
        if tx is None:
            document = re.sub(r'\D', '', customer.get('cpfCnpj') or '')
            contact = Contact.objects.filter(document=document).first() if document else None
            if contact is None:
                reason = f'Cliente não encontrado no sistema ({customer.get("name")}, {document or "sem CPF/CNPJ"})'
            else:
                options = [t for t in planned.filter(contact=contact, asaas_id='') if t.pk not in used]
                same = sorted((t for t in options if t.amount == value), key=lambda t: abs((t.date - due).days))
                close = sorted((t for t in options if t.amount < value and abs((t.date - due).days) <= MAX_DAYS),
                               key=lambda t: abs((t.date - due).days))
                if same:
                    tx, reason = same[0], 'Mesmo cliente e valor'
                elif close:
                    tx, reason = close[0], 'Mesmo cliente, valor pago maior (multa/juros?)'
                else:
                    reason = 'Nenhuma parcela prevista do cliente com esse valor'
        if tx:
            used.add(tx.pk)
        rows.append({
            'payment_id': p['id'], 'customer_name': customer.get('name') or '', 'value': value, 'due_date': due,
            'paid_on': _paid_on(p), 'description': p.get('description') or '', 'invoice_url': p.get('invoiceUrl') or '',
            'transaction': _tx_out(tx), 'reason': reason,
        })
    return rows


def reconcile_apply_service(*, user: User, company_id: int, items: list[dict]) -> int:
    """items: [{payment_id, transaction_id}] the person confirmed. Each charge is read again from Asaas."""
    company = list_companies_service(user=user).get(pk=company_id)
    config = _config(company.pk)
    done = 0
    with transaction.atomic(), pghistory.context(user=user.pk, source='asaas_reconcile'):
        for item in items:
            p = request(config, 'GET', f'/payments/{item["payment_id"]}')
            if p.get('deleted') or p.get('status') not in PAID:
                raise ValidationError(f'Cobrança {item["payment_id"]} não está paga no Asaas')
            tx = Transaction.objects.select_for_update().get(
                pk=item['transaction_id'], company=company, type=TransactionType.INFLOW, status=TransactionStatus.PLANNED)
            if tx.asaas_id not in ('', p['id']) or Transaction.objects.filter(asaas_id=p['id']).exclude(pk=tx.pk).exists():
                raise ValidationError(f'Cobrança {p["id"]} já está ligada a outra parcela')
            tx.asaas_id, tx.asaas_url = p['id'], p.get('invoiceUrl') or tx.asaas_url
            tx.status, tx.date, tx.amount = TransactionStatus.REALIZED, _paid_on(p), Decimal(str(p['value']))
            tx.account_id = tx.account_id or config.account_id  # type:ignore
            tx.save(update_fields=['asaas_id', 'asaas_url', 'status', 'date', 'amount', 'account', 'updated_at'])
            done += 1
        from apps.dunning.services import sync_cards_service
        transaction.on_commit(sync_cards_service)  # paid: their collection cards close now
    return done
