"""Asaas reconciliation: charges paid on Asaas whose installment is still "Previsto" in the system
(charge made outside the system, webhook lost, paid before the integration...).

Preview first (nothing written): each paid charge gets its installment, found by
  1. the charge id already on an installment,
  2. the externalReference "tx-<id>" the system puts on its charges,
  3. the customer (CPF/CNPJ, else the name: many customers came from the spreadsheet without document): their
     planned installment with the same amount, closest due date; else the closest one with a smaller amount (paid
     with fine/interest) within MAX_DAYS of the due date. An installment already settled by hand with that amount
     around the payment date means "already in the system" (nothing to do).
Then the person confirms the lines; each one is settled on the payment date with the amount paid and linked to the
charge. No NF is issued here (old payments may already have theirs).
"""

import datetime as dt
import re
import unicodedata
from decimal import Decimal

import pghistory
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from apps.companies.services import list_companies_service
from apps.finance.models import LEGAL_SUSPENDED, Contact, Transaction, TransactionStatus, TransactionType
from apps.integrations.asaas import _config, issue_after_settle, request
from apps.integrations.models import AsaasConfig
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


# Words that don't tell companies apart: "Müller Estofados Ltda" = "Muller Estofados"
NOISE = {'LTDA', 'ME', 'EPP', 'EIRELI', 'SA', 'S', 'A', 'DE', 'DA', 'DO', 'DOS', 'DAS', 'E', 'SOCIEDADE', 'INDIVIDUAL',
         'ADVOCACIA', 'LIMITADA', 'CIA'}


def _words(name: str) -> frozenset[str]:
    plain = unicodedata.normalize('NFKD', name or '').encode('ascii', 'ignore').decode().upper()
    return frozenset(w for w in re.split(r'[^A-Z0-9]+', plain) if w and w not in NOISE)


def _contact_for(customer: dict, by_words: list[tuple[frozenset, Contact]]) -> tuple[Contact | None, str]:
    """By CPF/CNPJ, else by name (the same words, or all words of one inside the other, at least two)."""
    document = re.sub(r'\D', '', customer.get('cpfCnpj') or '')
    if document and (c := Contact.objects.filter(document=document).first()):
        return c, ''
    words = _words(customer.get('name') or '')
    exact = {c for w, c in by_words if w == words}
    near = exact or {c for w, c in by_words if min(len(w), len(words)) >= 2 and (w <= words or words <= w)}
    if len(near) == 1:
        return near.pop(), ''
    who = f'{customer.get("name")}, {document or "sem CPF/CNPJ"}'
    return None, f'Mais de um cliente parecido ({who})' if near else f'Cliente não encontrado no sistema ({who})'


def _tx_out(tx: Transaction | None) -> dict | None:
    return tx and {'id': tx.pk, 'date': tx.date, 'amount': tx.amount, 'reference': tx.reference,
                   'contact_name': tx.contact.name if tx.contact else None}


def reconcile_preview_service(*, user: User, company_id: int, date_from: dt.date, date_to: dt.date) -> list[dict]:
    company = list_companies_service(user=user).get(pk=company_id)
    config = _config(company.pk)
    inflows = Transaction.objects.filter(company=company, type=TransactionType.INFLOW).select_related('contact')
    planned = inflows.filter(status=TransactionStatus.PLANNED)
    by_words = [(_words(n), c) for c in Contact.objects.filter(transactions__company=company).distinct()
                for n in {c.name, c.company_name} if n]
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
            contact, reason = _contact_for(customer, by_words)
            if contact is not None:
                options = [t for t in planned.filter(contact=contact, asaas_id='') if t.pk not in used]
                same = sorted((t for t in options if t.amount == value), key=lambda t: abs((t.date - due).days))
                close = sorted((t for t in options if t.amount < value and abs((t.date - due).days) <= MAX_DAYS),
                               key=lambda t: abs((t.date - due).days))
                # settled by hand already? checked first: otherwise next month's installment of the same amount
                # would take this payment
                paid_on = _paid_on(p)
                settled = inflows.filter(contact=contact, status=TransactionStatus.REALIZED, asaas_id='').filter(
                    Q(amount=value) | Q(amount__lt=value, amount__gte=value * Decimal('0.8'))).filter(
                    date__range=(paid_on - dt.timedelta(days=10), paid_on + dt.timedelta(days=10))).exclude(pk__in=used).first()
                if settled:
                    used.add(settled.pk)
                    reason = f'Já baixada no sistema em {settled.date:%d/%m/%Y}'
                elif same:
                    tx, reason = same[0], 'Mesmo cliente e valor'
                elif close:
                    tx, reason = close[0], 'Mesmo cliente, valor pago maior (multa/juros?)'
                else:
                    reason = f'Nenhuma parcela prevista de {contact.name} com esse valor'
        if tx:
            used.add(tx.pk)
        rows.append({
            'payment_id': p['id'], 'customer_name': customer.get('name') or '', 'value': value, 'due_date': due,
            'paid_on': _paid_on(p), 'description': p.get('description') or '', 'invoice_url': p.get('invoiceUrl') or '',
            'transaction': _tx_out(tx), 'reason': reason, 'customer_id': p['customer'],
        })
    return rows


def _settle(tx: Transaction, p: dict, config) -> None:
    """Linked to the charge and settled on the payment date with the amount paid (fine/interest included)."""
    tx.asaas_id, tx.asaas_url = p['id'], p.get('invoiceUrl') or tx.asaas_url
    tx.status, tx.date, tx.amount = TransactionStatus.REALIZED, _paid_on(p), Decimal(str(p['value']))
    tx.flex_due = None
    tx.account_id = tx.account_id or config.account_id  # type:ignore
    tx.save(update_fields=['asaas_id', 'asaas_url', 'status', 'date', 'amount', 'account', 'flex_due', 'updated_at'])


def _issue(tx: Transaction, p: dict, user: User | None) -> None:
    with pghistory.context(source='asaas_reconcile', **({'user': user.pk} if user else {})):
        issue_after_settle(Transaction.objects.select_related('company', 'contact', 'series', 'sale__product', 'sale__plan')
                           .get(pk=tx.pk), p)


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
            _settle(tx, p, config)
            transaction.on_commit(lambda tx=tx, p=p: _issue(tx, p, user))  # after all are settled: Asaas/Bling calls stay out of the rollback
            contact = tx.contact
            if contact and not contact.document:  # found by name: keep the CPF/CNPJ for next time
                document = re.sub(r'\D', '', request(config, 'GET', f'/customers/{p["customer"]}').get('cpfCnpj') or '')
                if document and not Contact.objects.filter(document=document).exists():
                    Contact.objects.filter(pk=contact.pk).update(document=document)
            done += 1
        from apps.dunning.services import sync_cards_service
        transaction.on_commit(sync_cards_service)  # paid: their collection cards close now
    return done


# Asaas customer -> system customer, chosen by the person when the search can't tell

CUSTOMER_FIELDS = (('cpfCnpj', 'document'), ('email', 'email'), ('mobilePhone', 'phone'), ('phone', 'phone'),
                   ('postalCode', 'postal_code'), ('addressNumber', 'address_number'), ('complement', 'address_complement'),
                   ('province', 'address_district'), ('name', 'company_name'))


def map_customer_service(*, user: User, company_id: int, asaas_customer_id: str, contact_id: int) -> Contact:
    """Fills the blanks of the system customer with the Asaas data (CPF/CNPJ above all): from then on this
    customer's charges are found by document, here and in the next reconciliations. Filled fields are kept."""
    company = list_companies_service(user=user).get(pk=company_id)
    data = request(_config(company.pk), 'GET', f'/customers/{asaas_customer_id}')
    contact = Contact.objects.get(pk=contact_id)
    document = re.sub(r'\D', '', data.get('cpfCnpj') or '')
    if document and contact.document and contact.document != document:
        raise ValidationError(f'{contact.name} já tem outro CPF/CNPJ ({contact.document})')
    if document and (other := Contact.objects.filter(document=document).exclude(pk=contact.pk).first()):
        raise ValidationError(f'Esse CPF/CNPJ já está no cliente "{other.name}": vincule a ele ou mescle os cadastros')
    changed = []
    for source, field in CUSTOMER_FIELDS:
        value = re.sub(r'\D', '', data.get(source) or '') if field in ('document', 'phone', 'postal_code') \
            else (data.get(source) or '').strip()
        limit = Contact._meta.get_field(field).max_length
        if value and not getattr(contact, field) and field not in changed:
            setattr(contact, field, value[:limit])
            changed.append(field)
    if changed:
        with transaction.atomic(), pghistory.context(user=user.pk, source='asaas_reconcile'):
            contact.save(update_fields=[*changed, 'updated_at'])
    return contact


# Automatic: the Asaas webhook of a charge made outside the system

AUTO_DAYS = 15  # the installment must be due this close to the charge's due date


def auto_settle(p: dict) -> Transaction | None:
    """Settles the installment of a paid charge unknown to the system only when it can't be wrong: the customer
    found by CPF/CNPJ (in the Asaas account the charge belongs to), exactly one planned installment of theirs with
    the same amount due within AUTO_DAYS of the charge, and no installment settled by hand for this payment already.
    Anything else stays for the manual reconciliation. Its NFs are issued as for a charge made in the system."""
    for config in AsaasConfig.objects.exclude(api_key='').select_related('company'):
        try:  # the customer exists in one account only: that one is the company
            customer = request(config, 'GET', f'/customers/{p["customer"]}')
        except ValidationError:
            continue
        document = re.sub(r'\D', '', customer.get('cpfCnpj') or '')
        contact = Contact.objects.filter(document=document).first() if document else None
        if contact is None:
            return None
        value, due, paid_on = Decimal(str(p['value'])), dt.date.fromisoformat(p['dueDate']), _paid_on(p)
        mine = Transaction.objects.filter(company=config.company, contact=contact, type=TransactionType.INFLOW)
        if mine.filter(status=TransactionStatus.REALIZED, asaas_id='', amount=value,
                       date__range=(paid_on - dt.timedelta(days=10), paid_on + dt.timedelta(days=10))).exists():
            return None  # settled by hand already
        options = list(mine.filter(status=TransactionStatus.PLANNED, asaas_id='', amount=value,
                                   date__range=(due - dt.timedelta(days=AUTO_DAYS), due + dt.timedelta(days=AUTO_DAYS)))
                       .exclude(LEGAL_SUSPENDED))
        if len(options) != 1:
            return None
        with transaction.atomic(), pghistory.context(source='asaas_auto_reconcile'):
            _settle(options[0], p, config)
            from apps.dunning.services import sync_cards_service
            transaction.on_commit(sync_cards_service)
            transaction.on_commit(lambda: _issue(options[0], p, None))
        return options[0]
    return None
