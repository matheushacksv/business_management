import calendar
import datetime as dt
import re
import secrets
import unicodedata
from functools import reduce
from operator import or_
from decimal import ROUND_DOWN, Decimal, InvalidOperation

import pghistory
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.contrib.contenttypes.models import ContentType
from django.db.models import Case, CharField, Exists, F, Max, OuterRef, ProtectedError, Q, Value, When
from django.db.models.functions import Coalesce

from apps.companies.services import list_companies_service, normalize_cnpj
from apps.attachments.models import Attachment
from apps.finance.models import (
    CUSTOMER_REQUIRED, TRANSFER_SUBGROUP_NAME, Account, Contact, ContactKind, Group, Invoice, InvoiceKind, InvoiceShare, LEGAL_SUSPENDED, SalePart, SeriesKind, SubGroup, Transaction,
    TransactionSeries, TransactionStatus, TransactionType, Transfer,
)
from apps.sales.models import InvoiceMode
from apps.users.models import User

# Subgroups services


def _reject_transfer_group(*groups) -> None:
    # The TRANSFER group has one fixed subgroup, managed by the transfer services
    if Group.TRANSFER in groups:
        raise ValidationError('The transfer group is managed by the system')


def create_subgroup_service(name: str, group: Group) -> SubGroup:
    _reject_transfer_group(group)
    try:
        with transaction.atomic():
            return SubGroup.objects.create(name=name.strip(), group=group)
    except IntegrityError:
        raise ValidationError('Subgroup already exists in this group')


def list_subgroups_service(group: Group | None = None):
    qs = SubGroup.objects.all()
    return qs.filter(group=group) if group else qs


def get_subgroup_service(subgroup_id: int) -> SubGroup:
    return SubGroup.objects.get(pk=subgroup_id)


def update_subgroup_service(subgroup_id: int, **fields) -> SubGroup:
    try:
        subgroup = SubGroup.objects.get(pk=subgroup_id)
    except SubGroup.DoesNotExist:
        raise SubGroup.DoesNotExist
    _reject_transfer_group(subgroup.group, fields.get('group'))
    if 'name' in fields:
        subgroup.name = fields['name'].strip()
    if 'group' in fields:
        subgroup.group = fields['group']

    try:
        with transaction.atomic():
            subgroup.save(update_fields=list(fields))
    except IntegrityError:
        raise ValidationError('Subgroup with this name already exists')
    return subgroup


def delete_subgroup_service(subgroup_id: int):
    subgroup = SubGroup.objects.get(pk=subgroup_id)
    try:
        subgroup.delete()
    except ProtectedError:
        raise ValidationError('Subgroup is in use by transactions')


# Contacts services


def customer_missing(contact: Contact) -> list[str]:
    """Labels of the required customer fields still empty; suppliers have no such requirement."""
    if contact.kind != ContactKind.CUSTOMER:
        return []
    return [label for field, label in CUSTOMER_REQUIRED if not getattr(contact, field)]


def check_customer(contact: Contact) -> None:
    if missing := customer_missing(contact):
        raise ValidationError(f'Cliente sem {", ".join(missing)}')


def normalize_state_registration(value: str) -> str:
    return re.sub(r'[^A-Za-z0-9]', '', value).upper()


def create_contact_service(
    *,
    name: str,
    kind: str = ContactKind.SUPPLIER,
    company_name: str = '',
    document: str = '',
    state_registration: str = '',
    no_state_registration: bool = False,
    email: str = '',
    phone: str = '',
    notes: str = '',
    **address: str,  # postal_code, address_number, address_complement
) -> Contact:
    state_registration = normalize_state_registration(state_registration)
    contact = Contact(
        name=name.strip(),
        kind=kind,
        company_name=company_name.strip(),
        document=normalize_cnpj(document),
        state_registration='' if no_state_registration else state_registration,
        no_state_registration=no_state_registration,
        email=email.strip().lower(),
        phone=phone.strip(),
        notes=notes.strip(),
        **{k: re.sub(r'\D', '', v)[:8] if k == 'postal_code' else v.strip() for k, v in address.items()},
    )
    check_customer(contact)
    try:
        with transaction.atomic():
            contact.save()
            return contact
    except IntegrityError:
        raise ValidationError('Contact with this document already exists')


def list_contacts_service(*, search: str | None = None):
    qs = Contact.objects.all()
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(company_name__icontains=search)
            | Q(document__icontains=search)
        )
    return qs


def get_contact_service(*, contact_id: int) -> Contact:
    return Contact.objects.get(pk=contact_id)


def update_contact_service(*, contact_id: int, **fields) -> Contact:
    contact = Contact.objects.get(pk=contact_id)
    was_customer = contact.kind == ContactKind.CUSTOMER
    previously_filled = {field: bool(getattr(contact, field)) for field, _ in CUSTOMER_REQUIRED}
    if 'document' in fields:
        fields['document'] = normalize_cnpj(fields['document'])
    if 'state_registration' in fields:
        fields['state_registration'] = normalize_state_registration(fields['state_registration'])
    if fields.get('no_state_registration'):
        fields['state_registration'] = ''
    elif fields.get('state_registration'):
        fields['no_state_registration'] = False
    if 'email' in fields:
        fields['email'] = fields['email'].strip().lower()
    if 'postal_code' in fields:
        fields['postal_code'] = re.sub(r'\D', '', fields['postal_code'])[:8]
    for field, value in fields.items():
        setattr(contact, field, value.strip() if isinstance(value, str) else value)
    became_customer = not was_customer and contact.kind == ContactKind.CUSTOMER
    emptied_required = any(previously_filled[field] and not getattr(contact, field) for field, _ in CUSTOMER_REQUIRED)
    if contact.kind == ContactKind.CUSTOMER and (became_customer or emptied_required):
        check_customer(contact)
    try:
        with transaction.atomic():
            contact.save(update_fields=list(fields))
    except IntegrityError:
        raise ValidationError('Contact with this document already exists')
    return contact


def delete_contact_service(*, contact_id: int) -> None:
    contact = Contact.objects.get(pk=contact_id)
    try:
        contact.delete()
    except ProtectedError:
        raise ValidationError('Contact is in use by transactions')


MERGE_FILL_FIELDS = ('company_name', 'document', 'email', 'phone')
# Spreadsheet convention: "Fulano - Acordo Judicial" / "Fulano (Ação)" = money from the legal route
JUDICIAL_NAME_RE = re.compile(r'[-(|]\s*(acordo|acao)\b')  # after a separator: not "Ação Digital"


def is_judicial_name(name: str) -> bool:
    plain = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().casefold()
    return bool(JUDICIAL_NAME_RE.search(plain))


def _link_judicial(user: User | None, target: Contact, source_name: str, tx_ids: list[int]) -> None:
    """Inflows of a "- Acordo"/"(Ação)" duplicate keep their legal origin: they are linked to the
    customer's collection case (the open one of that company, else a new one at the agreement stage)."""
    from apps.legal.models import CaseComment, CollectionCase, LegalStage  # local: legal depends on finance

    by_company: dict[int, list[int]] = {}
    for pk, company_id in Transaction.objects.filter(pk__in=tx_ids).values_list('pk', 'company_id'):
        by_company.setdefault(company_id, []).append(pk)
    for company_id, ids in by_company.items():
        cases = CollectionCase.objects.filter(company_id=company_id, contact=target).order_by('-updated_at')
        case = cases.filter(closed_at__isnull=True).first() or cases.first()
        if case is None:
            case = CollectionCase.objects.create(
                company_id=company_id, contact=target, stage=LegalStage.objects.filter(requires_agreement=True).first() or LegalStage.objects.first(), created_by=user,
                agreement=f'Acordo importado da planilha (nome original: {source_name})',
            )
        Transaction.objects.filter(pk__in=ids).update(collection_case=case, agreement_installment=True)
        CaseComment.objects.create(case=case, author=user, is_log=True, text=(
            f'{len(ids)} lançamento(s) de "{source_name}" vinculado(s) a este caso ao mesclar os contatos.'))


def merge_contacts_service(*, user: User | None, target_id: int, source_ids: list[int]) -> Contact:
    """Fold duplicated contacts into `target`: every reference (transactions, sales, collection
    cases, attachments) moves to it, blank fields are filled from the sources, notes are
    appended, and the sources are deleted. Inflows of a judicial-named source ("- Acordo",
    "(Ação)") are also linked to the customer's collection case."""
    source_ids = [pk for pk in dict.fromkeys(source_ids) if pk != target_id]
    if not source_ids:
        raise ValidationError('Choose at least one other contact to merge')
    target = Contact.objects.get(pk=target_id)
    sources = list(Contact.objects.filter(pk__in=source_ids))
    if len(sources) != len(source_ids):
        raise ValidationError('Contact does not exist')

    contact_type = ContentType.objects.get_for_model(Contact)
    judicial = {
        source.name: list(Transaction.objects.filter(contact=source, type=TransactionType.INFLOW,
                                                     collection_case__isnull=True).values_list('pk', flat=True))
        for source in sources if is_judicial_name(source.name) and not is_judicial_name(target.name)
    }
    with transaction.atomic(), pghistory.context(user=user.pk if user else None, source='merge_contacts'):
        # Every model pointing to Contact (found dynamically: new relations are covered too)
        for relation in Contact._meta.related_objects:
            if relation.field.name == 'pgh_obj':
                continue  # history events keep pointing to the old id on purpose
            relation.related_model._base_manager.filter(**{f'{relation.field.name}__in': sources}).update(
                **{relation.field.name: target}
            )
        Attachment.objects.filter(content_type=contact_type, object_id__in=source_ids).update(object_id=target.pk)
        for source_name, tx_ids in judicial.items():
            if tx_ids:
                _link_judicial(user, target, source_name, tx_ids)

        changed = []
        for source in sources:
            for field in MERGE_FILL_FIELDS:
                if not getattr(target, field) and getattr(source, field):
                    setattr(target, field, getattr(source, field))
                    changed.append(field)
            if source.notes:
                target.notes = '\n\n'.join(filter(None, [target.notes, f'[{source.name}] {source.notes}']))
                changed.append('notes')
        Contact.objects.filter(pk__in=source_ids).delete()  # first: frees a moved unique document
        if changed:
            target.save(update_fields=[*dict.fromkeys(changed), 'updated_at'])
    return target


# Accounts services

def _accounts_for(user: User):
    return Account.objects.filter(company__in=list_companies_service(user=user))


def create_account_service(*, user: User, company_id: int, name: str) -> Account:
    company = list_companies_service(user=user).get(pk=company_id)
    try:
        with transaction.atomic():
            return Account.objects.create(company=company, name=name.strip())
    except IntegrityError:
        raise ValidationError('Account with this name already exists in this company')


def list_accounts_service(*, user: User, company_id: int | None = None):
    qs = _accounts_for(user).select_related('company')
    return qs.filter(company_id=company_id) if company_id else qs


def get_account_service(*, user: User, account_id: int) -> Account:
    return _accounts_for(user).get(pk=account_id)


def update_account_service(*, user: User, account_id: int, name: str) -> Account:
    account = get_account_service(user=user, account_id=account_id)
    account.name = name.strip()
    try:
        with transaction.atomic():
            account.save(update_fields=['name', 'updated_at'])
    except IntegrityError:
        raise ValidationError('Account with this name already exists in this company')
    return account


def delete_account_service(*, user: User, account_id: int) -> None:
    account = get_account_service(user=user, account_id=account_id)
    try:
        account.delete()
    except ProtectedError:
        raise ValidationError('Account is in use by transactions')


# Transactions services
# Access follows the company, like accounts. Writes run inside pghistory.context
# so every audit event records who made the change.

def _transactions_for(user: User):
    return Transaction.objects.filter(company__in=list_companies_service(user=user))


def _check_refs(*, company_id: int, subgroup_id=None, account_id=None, contact_id=None) -> None:
    # Body references that don't exist are a bad request (400), not a missing resource (404)
    if subgroup_id is not None:
        group = SubGroup.objects.filter(pk=subgroup_id).values_list('group', flat=True).first()
        if group is None:
            raise ValidationError('Subgroup does not exist')
        if group == Group.TRANSFER:
            raise ValidationError('Transfers between companies must be created as a transfer')
    if contact_id is not None and not Contact.objects.filter(pk=contact_id).exists():
        raise ValidationError('Contact does not exist')
    if account_id is not None and not Account.objects.filter(pk=account_id, company_id=company_id).exists():
        raise ValidationError('Account does not exist in this company')


def create_transaction_service(
    *, user: User, company_id: int, subgroup_id: int, date, amount, type: str,
    status: str = TransactionStatus.PLANNED, account_id: int | None = None,
    contact_id: int | None = None, reference: str = '', notes: str = '', invoice_kinds: list[str] | None = None,
    competence: dt.date | None = None,  # result month (DRE); default: the month of `date`
) -> Transaction:
    from apps.legal.services import agreement_case_for

    company = list_companies_service(user=user).get(pk=company_id)
    _check_refs(company_id=company.pk, subgroup_id=subgroup_id, account_id=account_id, contact_id=contact_id)
    case_id = agreement_case_for(company.pk, contact_id, type)
    try:
        with transaction.atomic(), pghistory.context(user=user.pk):
            tx = Transaction.objects.create(
                company=company, subgroup_id=subgroup_id, account_id=account_id,
                contact_id=contact_id, date=date, competence=competence, amount=amount, type=type, status=status,
                reference=reference.strip(), notes=notes.strip(),
                collection_case_id=case_id, agreement_installment=case_id is not None,
            )
            _require_invoices([tx], invoice_kinds)
            return tx
    except IntegrityError:
        raise ValidationError('Invalid transaction')


def _require_invoices(transactions, kinds) -> None:
    """One pending NF per kind on each new transaction (e.g. every installment of a plan)."""
    Invoice.objects.bulk_create(Invoice(transaction=t, kind=k) for t in transactions for k in dict.fromkeys(kinds or ()))


def parse_amount(text: str) -> Decimal | None:
    """'3.333,33', 'R$ 3333,33', '3333.33', '3333' -> Decimal; anything else -> None."""
    raw = text.replace('R$', '').replace(' ', '').strip()
    if not re.fullmatch(r'\d[\d.,]*', raw):
        return None
    if ',' in raw:  # pt-BR: dots are thousands
        raw = raw.replace('.', '').replace(',', '.')
    elif re.fullmatch(r'\d{1,3}(\.\d{3})+', raw):  # '3.333' = three thousand
        raw = raw.replace('.', '')
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


TRANSACTION_ORDERING = ('date', '-date', 'competence', '-competence', 'amount', '-amount', 'created_at', '-created_at')


# "Previsto" = money expected; "Jurídico" (legal) = planned but suspended in a lawsuit
STATUS_FILTERS = {
    TransactionStatus.REALIZED: Q(status=TransactionStatus.REALIZED),
    TransactionStatus.PLANNED: Q(status=TransactionStatus.PLANNED) & ~LEGAL_SUSPENDED,
    'legal': LEGAL_SUSPENDED,
}

# NF situation of the transaction (multi-select, any match): a pending NF, a done one, a done one
# without its file (same as the /invoices "missing_attachment"), or none required
_INVOICES = Invoice.objects.filter(transaction=OuterRef('pk'))
_INVOICE_FILE = Attachment.objects.filter(content_type__app_label='finance', content_type__model='invoice', object_id=OuterRef('pk'))
INVOICE_FILTERS = {
    'pending': Exists(_INVOICES.filter(done=False)),
    'done': Exists(_INVOICES.filter(done=True)),
    'missing_attachment': Exists(_INVOICES.filter(done=True, file_waived=False).exclude(Exists(_INVOICE_FILE))),
    'none': ~Exists(_INVOICES),
}


def list_transactions_service(
    *, user: User, company_id=None, date_from=None, date_to=None, competence_from=None, competence_to=None,
    status=None, type=None, group=None, subgroup_id=None, account_id=None, contact_id=None,
    amount_min=None, amount_max=None, search: str | None = None, ordering: str | None = None, invoice=None,
    no_sale: bool = False,
):
    _extend_recurring_daily()
    # Every filter is optional; list values become `__in` lookups (multi-select)
    filters = {
        'company_id': company_id, 'date__gte': date_from, 'date__lte': date_to,
        'competence__gte': competence_from, 'competence__lte': competence_to, 'type': type, 'subgroup__group': group, 'subgroup_id': subgroup_id,
        'account_id': account_id, 'contact_id': contact_id,
        'amount__gte': amount_min, 'amount__lte': amount_max,
    }
    lookups = {}
    for key, value in filters.items():
        if value is None or value == []:
            continue
        if isinstance(value, (list, tuple, set)):
            lookups[f'{key}__in'] = value
        else:
            lookups[key] = value

    qs = _transactions_for(user).filter(**lookups)
    if status:
        chosen = status if isinstance(status, (list, tuple, set)) else [status]
        qs = qs.filter(reduce(or_, (STATUS_FILTERS[s] for s in chosen)))
    if invoice:
        chosen = invoice if isinstance(invoice, (list, tuple, set)) else [invoice]
        qs = qs.filter(reduce(or_, (INVOICE_FILTERS[i] for i in chosen)))
    if no_sale:
        qs = qs.filter(type=TransactionType.INFLOW, sale__isnull=True, transfer__isnull=True)
    if search:
        qs = qs.filter(
            Q(reference__icontains=search)
            | Q(notes__icontains=search)
            | Q(subgroup__name__icontains=search)
            | Q(contact__name__icontains=search)
            | Q(contact__company_name__icontains=search)
            | (Q(amount=amount) if (amount := parse_amount(search)) is not None else Q(pk__in=[]))
        )
    if ordering:
        if ordering not in TRANSACTION_ORDERING:
            raise ValidationError(f'Invalid ordering: {ordering}')
        qs = qs.order_by(ordering, '-id')  # -id keeps pagination stable on ties
    return qs.select_related('company', 'subgroup', 'account', 'contact', 'sale__plan')


def get_transaction_service(*, user: User, transaction_id: int) -> Transaction:
    return _transactions_for(user).select_related('company', 'subgroup', 'account', 'contact', 'sale__plan').get(pk=transaction_id)


def update_transaction_service(*, user: User, transaction_id: int, **fields) -> Transaction:
    # ponytail: company is immutable; to move a transaction, delete and recreate it
    tx = get_transaction_service(user=user, transaction_id=transaction_id)
    _reject_transfer_leg(tx)
    _check_refs(
        company_id=tx.company_id,  # type:ignore
        subgroup_id=fields.get('subgroup_id'),
        account_id=fields.get('account_id'),
        contact_id=fields.get('contact_id'),
    )
    for field in ('reference', 'notes'):
        if field in fields:
            fields[field] = fields[field].strip()
    if fields.get('sale_part') is not None and not tx.sale_id:  # type:ignore
        raise ValidationError('Só recebimentos de uma venda têm tipo')
    was_planned = tx.status == TransactionStatus.PLANNED
    date_changed = 'date' in fields and fields['date'] != tx.date
    card = _flex_card(tx, fields.get('date'), fields)
    flex_due = fields.pop('date') if card else None
    if (date_changed and not card) or fields.get('status') == TransactionStatus.REALIZED:
        tx.flex_due = None
    for field, value in fields.items():
        setattr(tx, field, value)
    if was_planned and tx.asaas_id and {'date', 'amount'} & set(fields):
        from apps.integrations.asaas import sync_charge
        sync_charge(tx)
    if card:  # after sync_charge: the charge ends up due on the flexed date
        from apps.dunning.services import flex
        flex(user, card, [tx], flex_due)  # type:ignore
    if was_planned and tx.status == TransactionStatus.REALIZED:
        from apps.integrations.asaas import receive_in_cash
        receive_in_cash(tx)  # before saving: an Asaas failure keeps both sides as they were
    try:
        with transaction.atomic(), pghistory.context(user=user.pk):
            tx.save(update_fields=[*fields, 'flex_due', 'updated_at'])
    except IntegrityError:
        raise ValidationError('Invalid transaction')
    if was_planned and tx.status == TransactionStatus.REALIZED:
        from apps.dunning.services import sync_cards_service
        from apps.integrations import asaas
        with pghistory.context(user=user.pk):
            asaas.issue_on_realized([tx.pk])
        transaction.on_commit(sync_cards_service)  # paid: the dunning card closes now, not on the next board load
    return tx


def _flex_card(tx: Transaction, due: dt.date | None, fields: dict):
    """Late installment of an open dunning card pushed to today or later: it keeps its due date (the card stays
    open, cadence and all) and the date goes to its Asaas charge instead (dunning flex). Returns that card."""
    if (tx.status != TransactionStatus.PLANNED or due is None or due == tx.date or due < timezone.localdate()
            or fields.get('status', tx.status) != TransactionStatus.PLANNED or fields.get('contact_id', tx.contact_id) != tx.contact_id):  # type:ignore
        return None
    from apps.dunning.services import flex_card_of
    return flex_card_of(tx)


def split_transaction_service(*, user: User, transaction_id: int, amount: Decimal, date: dt.date, paid: bool,
                              rest_date: dt.date) -> list[Transaction]:
    """Partial payment: "3/10" becomes "3/10a" (this amount, maybe already paid) and "3/10b" (the rest, new due
    date). The rest keeps the installment's links and its Asaas charge (value / due date updated there)."""
    tx = get_transaction_service(user=user, transaction_id=transaction_id)
    _reject_transfer_leg(tx)
    if tx.status != TransactionStatus.PLANNED:
        raise ValidationError('Só parcelas previstas podem ser divididas')
    if not Decimal('0') < amount < tx.amount:
        raise ValidationError('O valor da 1ª parte precisa ser menor que o da parcela')
    ref = tx.reference
    part = Transaction(
        company_id=tx.company_id, subgroup_id=tx.subgroup_id, account_id=tx.account_id, contact_id=tx.contact_id,  # type:ignore
        sale_id=tx.sale_id, sale_part=tx.sale_part, collection_case_id=tx.collection_case_id, agreement_installment=tx.agreement_installment,  # type:ignore
        type=tx.type, status=TransactionStatus.PLANNED, date=date, competence=tx.competence, amount=amount,
        notes=tx.notes, reference=f'{ref}a' if ref else 'Pagamento parcial',
    )
    tx.amount, tx.date = tx.amount - amount, rest_date
    tx.keep_competence_baseline()  # both parts stay in the installment's competence
    tx.flex_due = None
    if ref:
        tx.reference = f'{ref}b'
    from apps.integrations.asaas import sync_charge
    sync_charge(tx)  # same charge, now for the rest
    with transaction.atomic(), pghistory.context(user=user.pk):
        tx.save(update_fields=['amount', 'date', 'reference', 'flex_due', 'updated_at'])
        part.save()
    if paid:
        update_transaction_service(user=user, transaction_id=part.pk, status=TransactionStatus.REALIZED)
    return [get_transaction_service(user=user, transaction_id=pk) for pk in (part.pk, tx.pk)]


def delete_transaction_service(*, user: User, transaction_id: int) -> None:
    tx = get_transaction_service(user=user, transaction_id=transaction_id)
    _reject_transfer_leg(tx)
    from apps.integrations.asaas import sync_charge
    sync_charge(tx, deleted=True)
    with transaction.atomic(), pghistory.context(user=user.pk):
        tx.delete()


# Bulk actions: one query to load, one to write; pghistory triggers still log every row.

def _bulk_targets(user: User, ids: list[int]) -> list[Transaction]:
    txs = list(_transactions_for(user).filter(pk__in=ids))
    if len(txs) != len(set(ids)):
        raise Transaction.DoesNotExist('One or more transactions do not exist')
    if any(t.transfer_id for t in txs):  # type:ignore
        raise ValidationError('Transfers must be changed one by one')
    for t in txs:
        _reject_transfer_leg(t)  # investment legs
    return txs


def _apply_sale_link(txs: list[Transaction], sale) -> None:
    """The single sale-link rule used by the transaction endpoint, sale drawer and bulk editor.

    `txs` and `sale` have already been restricted to the user's companies. A payer may differ from
    the sale's customer. Moving between sales resets the part; relinking the same sale preserves it.
    """
    for tx in txs:
        if tx.type != TransactionType.INFLOW:
            raise ValidationError(f'Lançamento #{tx.pk} não é uma entrada e não pode ser vinculado a uma venda')
        _reject_transfer_leg(tx)
        if sale is not None and tx.company_id != sale.company_id:  # type:ignore
            raise ValidationError(f'Lançamento #{tx.pk} é de outra empresa: escolha uma venda da mesma empresa')
        same_sale = sale is not None and tx.sale_id == sale.pk  # type:ignore
        previous_part = tx.sale_part
        tx.sale_id = sale.pk if sale is not None else None  # type:ignore
        tx.sale_part = previous_part if same_sale and previous_part else (
            SalePart.INSTALLMENT if sale is not None else ''
        )


def link_transactions_to_sale_service(*, user: User, transaction_ids: list[int], sale_id: int | None) -> int:
    """Link inflows to a sale, move them between sales, or unlink them when `sale_id` is None."""
    ids = list(dict.fromkeys(transaction_ids))
    if not ids:
        raise ValidationError('Escolha ao menos um lançamento')
    from apps.sales.models import Sale
    with transaction.atomic(), pghistory.context(user=user.pk):
        txs = list(_transactions_for(user).filter(pk__in=ids).select_for_update())
        if len(txs) != len(ids):
            raise Transaction.DoesNotExist('One or more transactions do not exist')
        sale = Sale.objects.filter(company__in=list_companies_service(user=user)).get(pk=sale_id) \
            if sale_id is not None else None
        _apply_sale_link(txs, sale)
        now = timezone.now()
        for tx in txs:
            tx.updated_at = now
        Transaction.objects.bulk_update(txs, ['sale_id', 'sale_part', 'updated_at'], batch_size=500)
    return len(txs)


def bulk_update_transactions_service(*, user: User, ids: list[int], shift_days: int | None = None, **fields) -> int:
    """Set the same status/subgroup/contact/company/sale/date on many transactions, or shift their dates."""
    txs = _bulk_targets(user, ids)
    _check_refs(company_id=0, subgroup_id=fields.get('subgroup_id'), contact_id=fields.get('contact_id'))
    if fields.get('account_id') is not None:  # accounts belong to the company
        account = _accounts_for(user).get(pk=fields['account_id'])
        if any(t.company_id != account.company_id for t in txs):  # type:ignore
            raise ValidationError(f'A forma de pagamento {account.name} é da empresa {account.company.name}: selecione só lançamentos dela')
    extra = set()
    company_id = fields.pop('company_id', None)
    if company_id is not None:
        company_id = list_companies_service(user=user).get(pk=company_id).pk
        moving = [t for t in txs if t.company_id != company_id]  # type:ignore
        if any(t.sale_id or t.collection_case_id or t.series_id for t in moving):  # type:ignore
            raise ValidationError('Transactions linked to a sale, collection case or series cannot change company')
        for t in moving:
            t.company_id, t.account_id = company_id, None  # accounts belong to the company
        extra = {'company_id', 'account_id'}
    sale_link = 'sale_id' in fields
    sale_id = fields.pop('sale_id', None)
    sale = None
    if sale_id is not None:
        from apps.sales.models import Sale
        sale = Sale.objects.filter(company__in=list_companies_service(user=user)).get(pk=sale_id)
    now = timezone.now()
    realized = [t.pk for t in txs if t.status == TransactionStatus.PLANNED] if fields.get('status') == TransactionStatus.REALIZED else []
    flexes: dict[tuple, list[Transaction]] = {}  # (card, due): late installments of open dunning cards keep their date
    if fields.get('date') or shift_days:
        for t in txs:
            due = fields.get('date') or t.date + dt.timedelta(days=shift_days or 0)
            card = _flex_card(t, due, fields)
            if card:
                flexes.setdefault((card, due), []).append(t)
    kept = {t.pk: t.date for group in flexes.values() for t in group}
    for t in txs:
        original_date = t.date
        for field, value in fields.items():
            setattr(t, field, value)
        if shift_days:
            t.date += dt.timedelta(days=shift_days)
        t.date = kept.get(t.pk, t.date)
        if t.pk in realized or (t.pk not in kept and t.date != original_date):
            t.flex_due = None
        t.updated_at = now
        t.apply_competence_rule()  # bulk_update skips save()
    if sale_link:
        _apply_sale_link(txs, sale)
    if flexes:
        from apps.dunning.services import flex
        for (card, due), group in flexes.items():
            flex(user, card, group, due)
    update_fields = [*dict.fromkeys([*fields, *extra, 'competence']), 'flex_due', 'updated_at',
                     *(['date'] if shift_days else []), *(['sale_id', 'sale_part'] if sale_link else [])]
    if realized:
        from apps.integrations.asaas import receive_in_cash
        for t in txs:  # ponytail: one Asaas call per charged installment; fine for the handful settled at once
            if t.pk in realized:
                receive_in_cash(t)
    with transaction.atomic(), pghistory.context(user=user.pk):
        Transaction.objects.bulk_update(txs, update_fields, batch_size=500)
    if realized:
        from apps.dunning.services import sync_cards_service
        from apps.integrations import asaas
        with pghistory.context(user=user.pk):
            asaas.issue_on_realized(realized)
        transaction.on_commit(sync_cards_service)  # paid: the dunning card closes now, not on the next board load
    return len(txs)



def bulk_delete_transactions_service(*, user: User, ids: list[int]) -> int:
    txs = _bulk_targets(user, ids)
    with transaction.atomic(), pghistory.context(user=user.pk):
        for t in txs:  # one by one: attachments (generic relation) go with each
            t.delete()
    return len(txs)


def bulk_transaction_invoices_service(
    *, user: User, kinds: list[str], already_done: bool = False, apply_to_series: bool = False,
    ids: list[int] | None = None, **filters,
) -> dict[str, int]:
    """Create/remove the required NF kinds on transactions chosen by id or by the list filters."""
    if ids is not None:
        txs = list(_transactions_for(user).filter(pk__in=ids).prefetch_related('invoices').select_related('series', 'sale'))
        if len(txs) != len(set(ids)):
            raise Transaction.DoesNotExist('One or more transactions do not exist')
    else:
        txs = list(list_transactions_service(user=user, **filters).prefetch_related('invoices').select_related('series', 'sale'))

    kinds = list(dict.fromkeys(kinds))
    to_create, to_delete = [], []
    series_updates: dict[int, TransactionSeries] = {}
    affected = 0
    with transaction.atomic(), pghistory.context(user=user.pk, source='transaction_bulk_invoices'):
        for tx in txs:
            invoices = list(tx.invoices.all())
            existing = {invoice.kind for invoice in invoices}
            missing = [kind for kind in kinds if kind not in existing and not (  # same rule as _save_invoice
                kind == InvoiceKind.SERVICE and tx.sale_id and tx.sale.invoice_mode == InvoiceMode.PRODUCT)]
            removable = [
                invoice.pk for invoice in invoices
                if invoice.kind not in kinds and not invoice.done and not invoice.asaas_id and not invoice.bling_id
            ]
            to_create.extend(
                Invoice(
                    transaction=tx, kind=kind, done=already_done,
                    issue_date=tx.date if already_done else None,
                )
                for kind in missing
            )
            to_delete.extend(removable)
            series_changed = False
            if apply_to_series and tx.series and not tx.series.ended:
                if tx.series.pk not in series_updates and tx.series.invoice_kinds != kinds:
                    tx.series.invoice_kinds = kinds.copy()
                    series_updates[tx.series.pk] = tx.series
                series_changed = tx.series.pk in series_updates
            if missing or removable or series_changed:
                affected += 1

        # ignore_conflicts gives get_or_create semantics if a concurrent request adds the same requirement.
        if to_create:
            Invoice.objects.bulk_create(to_create, ignore_conflicts=True, batch_size=500)
        if to_delete:
            Invoice.objects.filter(pk__in=to_delete).delete()
        if series_updates:
            TransactionSeries.objects.bulk_update(list(series_updates.values()), ['invoice_kinds'], batch_size=500)
    return {'affected': affected, 'skipped': len(txs) - affected}


def _reject_transfer_leg(tx: Transaction) -> None:
    if tx.transfer_id:  # type:ignore
        raise ValidationError('This transaction is part of a transfer: change the transfer instead')
    if getattr(tx, 'investment_movement', None) is not None:
        raise ValidationError('Lançamento de um investimento: altere pelo módulo Investimentos')


# Transfers between companies services
# A transfer is two transactions (outflow in the source, inflow in the destination) that
# always change together. Seeing or changing one requires access to BOTH companies.

def _transfer_subgroup() -> SubGroup:
    subgroup, _ = SubGroup.objects.get_or_create(group=Group.TRANSFER, name=TRANSFER_SUBGROUP_NAME)
    return subgroup


def transfer_legs(transfer: Transfer) -> tuple[Transaction, Transaction]:
    legs = {t.type: t for t in transfer.transactions.select_related('company', 'account')}  # type:ignore
    return legs[TransactionType.OUTFLOW], legs[TransactionType.INFLOW]


def create_transfer_service(
    *, user: User, from_company_id: int, to_company_id: int, date, amount,
    status: str = TransactionStatus.PLANNED, from_account_id: int | None = None,
    to_account_id: int | None = None, notes: str = '',
) -> Transfer:
    if from_company_id == to_company_id:
        raise ValidationError('Source and destination companies must be different')
    companies = list_companies_service(user=user)
    source = companies.get(pk=from_company_id)
    target = companies.get(pk=to_company_id)
    _check_refs(company_id=source.pk, account_id=from_account_id)
    _check_refs(company_id=target.pk, account_id=to_account_id)

    try:
        with transaction.atomic(), pghistory.context(user=user.pk):
            common = {'subgroup': _transfer_subgroup(), 'date': date, 'amount': amount,
                      'status': status, 'notes': notes.strip()}
            transfer = Transfer.objects.create(created_by=user)
            # ponytail: counterpart name frozen in the reference; renaming a company won't update it
            Transaction.objects.create(
                transfer=transfer, company=source, account_id=from_account_id,
                type=TransactionType.OUTFLOW, reference=f'Para {target.name}', **common,
            )
            Transaction.objects.create(
                transfer=transfer, company=target, account_id=to_account_id,
                type=TransactionType.INFLOW, reference=f'De {source.name}', **common,
            )
    except IntegrityError:
        raise ValidationError('Invalid transfer')
    return transfer


def get_transfer_service(*, user: User, transfer_id: int) -> Transfer:
    transfer = Transfer.objects.get(pk=transfer_id)
    if transfer.transactions.exclude(company__in=list_companies_service(user=user)).exists():  # type:ignore
        raise Transfer.DoesNotExist('Transfer matching query does not exist.')
    return transfer


def update_transfer_service(*, user: User, transfer_id: int, **fields) -> Transfer:
    # ponytail: companies are immutable, like on transactions; to change them delete and recreate
    transfer = get_transfer_service(user=user, transfer_id=transfer_id)
    outflow, inflow = transfer_legs(transfer)
    if 'from_account_id' in fields:
        _check_refs(company_id=outflow.company_id, account_id=fields['from_account_id'])  # type:ignore
    if 'to_account_id' in fields:
        _check_refs(company_id=inflow.company_id, account_id=fields['to_account_id'])  # type:ignore
    shared = {f: fields[f] for f in ('date', 'amount', 'status', 'notes') if f in fields}
    if 'notes' in shared:
        shared['notes'] = shared['notes'].strip()

    try:
        with transaction.atomic(), pghistory.context(user=user.pk):
            for leg, account_field in ((outflow, 'from_account_id'), (inflow, 'to_account_id')):
                changes = dict(shared)
                if account_field in fields:
                    changes['account_id'] = fields[account_field]
                if not changes:
                    continue
                for field, value in changes.items():
                    setattr(leg, field, value)
                leg.save(update_fields=[*changes, 'updated_at'])
    except IntegrityError:
        raise ValidationError('Invalid transfer')
    return transfer


def delete_transfer_service(*, user: User, transfer_id: int) -> None:
    transfer = get_transfer_service(user=user, transfer_id=transfer_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        transfer.delete()  # cascades to both legs


# Invoices (NF) services
# Access follows the transaction's company.

INVOICE_ISSUE_REQUIRES_REALIZED = (
    'NF de cliente só pode ser emitida quando o lançamento estiver Realizado. '
    'Realize o recebimento antes de emitir.'
)


def check_invoice_issue_realized(*, transaction_id: int) -> None:
    """Last local check before an integration call; never trusts a possibly stale transaction instance."""
    tx = Transaction.objects.only('type', 'status').get(pk=transaction_id)
    if tx.type != TransactionType.INFLOW:
        raise ValidationError('NF a receber do fornecedor, não a emitir')
    if tx.status != TransactionStatus.REALIZED:
        raise ValidationError(INVOICE_ISSUE_REQUIRES_REALIZED)


def _invoices_for(user: User):
    return Invoice.objects.filter(
        transaction__company__in=list_companies_service(user=user)
    ).select_related('transaction')


def _validate_invoice(invoice: Invoice) -> None:
    if not invoice.done:
        return
    if not invoice.issue_date:
        raise ValidationError('A received/issued invoice needs its issue date')
    if invoice.direction == 'issue' and not invoice.number:
        raise ValidationError('An issued invoice needs its number')


def _save_invoice(user: User, invoice: Invoice, update_fields=None) -> Invoice:
    if invoice.kind == InvoiceKind.SERVICE and invoice.transaction.sale_id \
            and invoice.transaction.sale.invoice_mode == InvoiceMode.PRODUCT:
        raise ValidationError('Venda com nota só de produto não emite NFS-e')
    _validate_invoice(invoice)
    try:
        with transaction.atomic(), pghistory.context(user=user.pk):
            invoice.save(update_fields=update_fields)
    except IntegrityError:
        raise ValidationError('This transaction already has an invoice of this kind')
    return invoice


def create_invoice_service(
    *, user: User, transaction_id: int, kind: str = InvoiceKind.SERVICE, done: bool = False,
    number: str = '', issue_date=None, notes: str = '',
) -> Invoice:
    tx = get_transaction_service(user=user, transaction_id=transaction_id)
    invoice = Invoice(
        transaction=tx, kind=kind, done=done, number=number.strip(),
        issue_date=issue_date, notes=notes.strip(),
    )
    return _save_invoice(user, invoice)


def list_invoices_service(*, user: User, transaction_id: int):
    tx = get_transaction_service(user=user, transaction_id=transaction_id)
    return _invoices_for(user).filter(transaction=tx)


def get_invoice_service(*, user: User, invoice_id: int) -> Invoice:
    return _invoices_for(user).get(pk=invoice_id)


def update_invoice_service(*, user: User, invoice_id: int, **fields) -> Invoice:
    invoice = get_invoice_service(user=user, invoice_id=invoice_id)
    for field in ('number', 'notes'):
        if field in fields:
            fields[field] = fields[field].strip()
    for field, value in fields.items():
        setattr(invoice, field, value)
    return _save_invoice(user, invoice, update_fields=[*fields, 'updated_at'])


def delete_invoice_service(*, user: User, invoice_id: int) -> None:
    invoice = get_invoice_service(user=user, invoice_id=invoice_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        invoice.delete()


INVOICE_PENDING_REASONS = ('missing_invoice', 'missing_attachment')


def _with_pending_invoice_details(qs):
    has_attachment = Attachment.objects.filter(
        content_type=ContentType.objects.get_for_model(Invoice), object_id=OuterRef('pk')
    )
    return qs.annotate(
        has_attachment=Exists(has_attachment),
        pending_reason=Case(
            When(done=False, then=Value('missing_invoice')),
            When(file_waived=True, then=Value('done')),
            When(has_attachment=False, then=Value('missing_attachment')),
            default=Value('done'),
            output_field=CharField(),
        ),
        ref_date=Coalesce('issue_date', 'transaction__date'),
    ).select_related('transaction__company', 'transaction__contact')


def sale_invoices_service(*, user: User, sale_id: int):
    """Every NF required by the receivables of a sale the user can see."""
    from apps.sales.services import get_sale_service
    sale = get_sale_service(user=user, sale_id=sale_id)
    return _with_pending_invoice_details(
        _invoices_for(user).filter(transaction__sale=sale)
    ).order_by('transaction__date', 'kind', 'id')


def pending_invoices_service(
    *, user: User, company_id=None, date_from=None, date_to=None,
    direction: str | None = None, kind: str | None = None, reason: str | None = None,
    contact_id: int | None = None, transaction_status: str | None = None,
):
    """NFs by situation. reason: None/'pending' = not received/issued yet or done without the file;
    'all'; 'issued' = done, with or without the file; 'error' = not done, the last issuing failed;
    or one situation (missing_invoice, missing_attachment, done).
    The period is the issue date of done NFs, else the transaction's."""
    qs = _with_pending_invoice_details(_invoices_for(user))
    filters = {
        'transaction__company_id__in': company_id, 'ref_date__gte': date_from, 'ref_date__lte': date_to, 'kind': kind,
        'pending_reason': None if reason in (None, 'pending', 'all', 'issued', 'error') else reason,
        'done': {'issued': True, 'error': False}.get(reason or ''),
        'error__gt': '' if reason == 'error' else None,
        'transaction__contact_id': contact_id,
        'transaction__type': {'receive': TransactionType.OUTFLOW, 'issue': TransactionType.INFLOW}.get(direction or ''),
        'transaction__status': transaction_status if transaction_status in TransactionStatus.values else None,
    }
    if reason in (None, 'pending'):
        qs = qs.exclude(pending_reason='done')  # oldest pending first (model ordering)
    else:
        qs = qs.order_by('-transaction__date', '-id')
    return qs.filter(**{k: v for k, v in filters.items() if v not in (None, [])})


def bulk_invoices_service(
    *, user: User, action: str, ids: list[int] | None = None, issue_date=None,
    use_transaction_date: bool = False, target_kind: str | None = None, **filters,
) -> dict[str, int]:
    """Apply one NF action to explicit ids or to every NF matching the pending-list filters."""
    if ids is not None:
        targets = list(_invoices_for(user).filter(pk__in=ids))
        if len(targets) != len(set(ids)):
            raise Invoice.DoesNotExist('One or more invoices do not exist')
    else:
        targets = list(pending_invoices_service(user=user, **filters))

    if action == 'done' and not issue_date and not use_transaction_date:
        raise ValidationError('A data de emissão é obrigatória')
    if action == 'kind' and target_kind not in InvoiceKind.values:
        raise ValidationError('Tipo de nota inválido')

    changed: list[Invoice] = []
    deleted: list[int] = []
    now = timezone.now()
    with transaction.atomic(), pghistory.context(user=user.pk, source='invoice_bulk'):
        if action == 'done':
            for invoice in targets:
                if invoice.done:  # issued/received NFs keep their original date and number
                    continue
                invoice.done = True
                invoice.issue_date = invoice.transaction.date if use_transaction_date else issue_date
                invoice.updated_at = now
                changed.append(invoice)
            if changed:
                Invoice.objects.bulk_update(changed, ['done', 'issue_date', 'updated_at'], batch_size=500)
        elif action == 'kind':
            occupied = {}
            for transaction_id, existing_kind in Invoice.objects.filter(
                transaction_id__in={invoice.transaction_id for invoice in targets}
            ).values_list('transaction_id', 'kind'):
                occupied.setdefault(transaction_id, set()).add(existing_kind)
            product_only = set(Transaction.objects.filter(
                pk__in=occupied, sale__invoice_mode=InvoiceMode.PRODUCT).values_list('pk', flat=True))
            for invoice in targets:
                if invoice.kind == target_kind or target_kind in occupied.get(invoice.transaction_id, set()):
                    continue
                if target_kind == InvoiceKind.SERVICE and invoice.transaction_id in product_only:
                    continue  # same rule as _save_invoice: product-only sales issue no NFS-e
                invoice.kind = target_kind
                invoice.updated_at = now
                changed.append(invoice)
            if changed:
                Invoice.objects.bulk_update(changed, ['kind', 'updated_at'], batch_size=500)
        elif action == 'delete':
            deleted = [
                invoice.pk for invoice in targets
                if not invoice.done and not invoice.asaas_id and not invoice.bling_id
            ]
            if deleted:
                Invoice.objects.filter(pk__in=deleted).delete()
        elif action in ('waive_file', 'unwaive_file'):
            waived = action == 'waive_file'
            for invoice in targets:
                if not invoice.done or invoice.file_waived == waived:
                    continue
                invoice.file_waived = waived
                invoice.updated_at = now
                changed.append(invoice)
            if changed:
                Invoice.objects.bulk_update(changed, ['file_waived', 'updated_at'], batch_size=500)
        else:
            raise ValidationError('Ação de nota inválida')

    affected = len(changed) + len(deleted)
    return {'affected': affected, 'skipped': len(targets) - affected}


def share_invoices_service(*, user: User, ids: list[int]) -> tuple[InvoiceShare, str]:
    """Link + password (shown once) to the chosen NFs and their files, e.g. for the accountant."""
    from django.contrib.auth.hashers import make_password

    from apps.sales.services import _PASSWORD_ALPHABET, SHARE_DAYS
    if not ids:
        raise ValidationError('Nenhuma nota para compartilhar')
    invoices = list(_invoices_for(user).filter(pk__in=ids))
    if len(invoices) != len(set(ids)):
        raise Invoice.DoesNotExist('One or more invoices do not exist')
    password = ''.join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(8))
    with transaction.atomic():
        share = InvoiceShare.objects.create(token=secrets.token_urlsafe(32), password=make_password(password), created_by=user,
                                            expires_at=timezone.now() + dt.timedelta(days=SHARE_DAYS))
        share.invoices.set(invoices)
    return share, password


def public_invoices_service(*, token: str, password: str):
    """The shared NFs the creator can still see (with their files), oldest first."""
    from django.contrib.auth.hashers import check_password

    from apps.sales.services import SHARE_MAX_ATTEMPTS
    share = InvoiceShare.objects.select_related('created_by').filter(
        token=token, expires_at__gt=timezone.now(), failed_attempts__lt=SHARE_MAX_ATTEMPTS, created_by__is_active=True,
    ).first()
    if share is None:  # unknown, expired or locked: same answer
        raise InvoiceShare.DoesNotExist('Link not found')
    if not check_password(password.strip().upper(), share.password):
        InvoiceShare.objects.filter(pk=share.pk).update(failed_attempts=F('failed_attempts') + 1)
        raise ValidationError('Senha incorreta')
    return (_invoices_for(share.created_by).filter(pk__in=share.invoices.values('pk'))
            .select_related('transaction__company', 'transaction__contact').prefetch_related('attachments')
            .order_by(Coalesce('issue_date', 'transaction__date'), 'id'))


def invoices_zip(invoices) -> bytes:
    """Files of the NFs plus notas.csv listing them all (those without a file too).
    ponytail: built in memory; fine for a month of NFs (PDF/XML of a few hundred KB each)."""
    import csv
    import io
    import zipfile
    out, table = io.BytesIO(), io.StringIO()
    writer = csv.writer(table, delimiter=';')
    writer.writerow(['Emissão', 'Nota', 'Entrada/Saída', 'Número', 'Cliente/Fornecedor', 'Empresa', 'Valor do lançamento', 'Arquivos'])
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zf:
        for inv in invoices:
            tx = inv.transaction
            contact = tx.contact.name if tx.contact else ''
            prefix = re.sub(r'[^\w\-. ]+', '', f'{inv.issue_date or tx.date:%Y-%m-%d} {contact} {inv.get_kind_display()} {inv.number}').strip()
            names = []
            for a in inv.attachments.all():
                names.append(f'{prefix} - {a.name}')
                with a.file.open('rb') as f:
                    zf.writestr(names[-1], f.read())
            writer.writerow([f'{inv.issue_date:%d/%m/%Y}' if inv.issue_date else 'Pendente', inv.get_kind_display(),
                             'Entrada' if tx.type == TransactionType.OUTFLOW else 'Saída', inv.number, contact,
                             tx.company.name, f'{tx.amount}'.replace('.', ','), ', '.join(names)])
        zf.writestr('notas.csv', '\ufeff' + table.getvalue())  # BOM: Excel opens the accents right
    return out.getvalue()


# Series services (installments / recurring)

MAX_SERIES_COUNT = 120  # 10 years of monthly occurrences
RECURRING_MONTHS = 12  # a recurring series always has its occurrences up to 12 months ahead
SERIES_EDITABLE_FIELDS = ('amount', 'subgroup_id', 'account_id', 'contact_id', 'reference', 'notes')


def add_months(day: dt.date, months: int) -> dt.date:
    """Same day N months later, clamped to the month's last day (Jan 31 -> Feb 28)."""
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    return day.replace(year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1]))


def split_amount(total: Decimal, count: int) -> list[Decimal]:
    """Even split in cents; the remainder goes to the first installment so the sum is exact."""
    base = (total / count).quantize(Decimal('0.01'), rounding=ROUND_DOWN)
    return [total - base * (count - 1)] + [base] * (count - 1)


def create_series_service(
    *, user: User, kind: str, first_date: dt.date, count: int | None = None, company_id: int, subgroup_id: int,
    type: str, amount: Decimal | None = None, total_amount: Decimal | None = None,
    status: str = TransactionStatus.PLANNED, account_id: int | None = None,
    contact_id: int | None = None, reference: str = '', notes: str = '', invoice_kinds: list[str] | None = None,
) -> TransactionSeries:
    if kind == SeriesKind.RECURRING:  # no end: the first 12 months now, the next ones as months go by
        count = RECURRING_MONTHS
    if count is None or not 1 <= count <= MAX_SERIES_COUNT:
        raise ValidationError(f'count must be between 1 and {MAX_SERIES_COUNT}')
    if kind == SeriesKind.INSTALLMENT:
        if count < 2:
            raise ValidationError('An installment plan needs at least 2 installments')
        if total_amount is None or amount is not None:
            raise ValidationError('Installments take total_amount (not amount)')
        if total_amount < Decimal('0.01') * count:
            raise ValidationError('total_amount is too small for this many installments')
        amounts = split_amount(total_amount, count)
    else:
        if amount is None or total_amount is not None:
            raise ValidationError('Recurring transactions take amount (not total_amount)')
        amounts = [amount] * count
    if any(a <= 0 for a in amounts):
        raise ValidationError('Amounts must be positive')

    from apps.legal.services import agreement_case_for

    company = list_companies_service(user=user).get(pk=company_id)
    _check_refs(company_id=company.pk, subgroup_id=subgroup_id, account_id=account_id, contact_id=contact_id)
    case_id = agreement_case_for(company.pk, contact_id, type)
    with transaction.atomic(), pghistory.context(user=user.pk):
        series = TransactionSeries.objects.create(
            company=company, kind=kind, count=count, total_amount=sum(amounts), created_by=user,
            invoice_kinds=list(dict.fromkeys(invoice_kinds or ())),
        )
        transactions = Transaction.objects.bulk_create(
            Transaction(
                company=company, subgroup_id=subgroup_id, account_id=account_id, contact_id=contact_id,
                date=add_months(first_date, i), amount=value, type=type, status=status,
                reference=reference.strip(), notes=notes.strip(), series=series, series_index=i + 1,
                collection_case_id=case_id, agreement_installment=case_id is not None,
            )
            for i, value in enumerate(amounts)
        )
        _require_invoices(transactions, series.invoice_kinds)
    return series


def get_series_service(*, user: User, series_id: int) -> TransactionSeries:
    return TransactionSeries.objects.filter(
        company__in=list_companies_service(user=user)
    ).get(pk=series_id)


def series_transactions_service(*, user: User, series_id: int):
    series = get_series_service(user=user, series_id=series_id)
    return series.transactions.select_related('company', 'subgroup', 'account', 'contact').order_by('series_index') #type:ignore


def update_series_service(*, user: User, series_id: int, from_index: int = 1, **fields) -> int:
    """Apply the same change to occurrence `from_index` and every later one. Returns rows changed."""
    series = get_series_service(user=user, series_id=series_id)
    unknown = set(fields) - set(SERIES_EDITABLE_FIELDS)
    if unknown:
        raise ValidationError(f'Fields not editable on a series: {sorted(unknown)}')
    if not fields:
        return 0
    if 'amount' in fields and fields['amount'] <= 0:
        raise ValidationError('Amounts must be positive')
    _check_refs(
        company_id=series.company_id,  # type:ignore
        subgroup_id=fields.get('subgroup_id'), account_id=fields.get('account_id'),
        contact_id=fields.get('contact_id'),
    )
    for field in ('reference', 'notes'):
        if field in fields:
            fields[field] = fields[field].strip()
    with transaction.atomic(), pghistory.context(user=user.pk):
        return series.transactions.filter(series_index__gte=from_index).update( #type:ignore
            **fields, updated_at=timezone.now()
        )


def cancel_series_service(*, user: User, series_id: int, from_index: int = 1) -> int:
    """Delete PLANNED occurrences from `from_index` on. Realized ones are history and stay.
    A recurring series ends here: no more occurrences are created."""
    series = get_series_service(user=user, series_id=series_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        TransactionSeries.objects.filter(pk=series.pk).update(ended=True)
        deleted, _ = series.transactions.filter(    #type:ignore
            series_index__gte=from_index, status=TransactionStatus.PLANNED
        ).delete()
        if not series.transactions.exists():    #type:ignore
            series.delete()
    return deleted



def extend_recurring_series(today: dt.date | None = None) -> int:
    """Recurring series not ended get their next occurrences (copies of the last one, planned) until
    the month 11 months from now. Idempotent; returns how many were created."""
    today = today or timezone.localdate()
    horizon = add_months(today.replace(day=1), RECURRING_MONTHS)  # first day after the covered months
    due = (TransactionSeries.objects.filter(kind=SeriesKind.RECURRING, ended=False)
           .annotate(last=Max('transactions__date')).filter(last__lt=add_months(horizon, -1)))
    created = 0
    for series in due:
        occurrences = series.transactions.order_by('series_index')  # type:ignore
        first, last = occurrences.first(), occurrences.last()
        new, index = [], last.series_index
        while (day := add_months(first.date, index)) < horizon:
            index += 1
            new.append(Transaction(
                company_id=last.company_id, subgroup_id=last.subgroup_id, account_id=last.account_id,
                contact_id=last.contact_id, type=last.type, amount=last.amount, reference=last.reference,
                notes=last.notes, status=TransactionStatus.PLANNED, date=day, series=series, series_index=index,
            ))
        try:
            with transaction.atomic(), pghistory.context(source='recurring'):
                _require_invoices(Transaction.objects.bulk_create(new), series.invoice_kinds)
                TransactionSeries.objects.filter(pk=series.pk).update(count=index)
        except IntegrityError:  # another request extended it meanwhile
            continue
        created += len(new)
    return created


_extended_on: dt.date | None = None


def _extend_recurring_daily() -> None:
    """ponytail: no scheduler in the stack: the first transaction query of the day (per process) extends
    the recurring series; move to a daily job if one appears."""
    global _extended_on
    if _extended_on != timezone.localdate():
        extend_recurring_series()
        _extended_on = timezone.localdate()
