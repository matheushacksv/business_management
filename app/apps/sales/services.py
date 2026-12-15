import base64
import datetime as dt
import logging
import secrets
from decimal import Decimal

import pghistory
from django.contrib.contenttypes.models import ContentType
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import BooleanField, Case, DateField, DecimalField, Exists, F, OuterRef, Prefetch, ProtectedError, Q, Subquery, Sum, Value, When
from django.utils import timezone
from django.db.models.functions import Coalesce, Greatest, TruncDate, TruncMonth

from apps.attachments.models import Attachment
from apps.automations.models import Trigger
from apps.automations.triggers import fire_after_commit
from apps.companies.models import MonthlyTax
from apps.companies.services import list_companies_service
from apps.finance.models import Account, Contact, SalePart, SubGroup, Transaction, TransactionSeries, TransactionStatus, TransactionType
from apps.finance.services import create_contact_service, create_series_service, create_transaction_service, link_transactions_to_sale_service
from apps.integrations import zapsign
from apps.integrations.models import ZapSignConfig
from apps.sales.models import FIXED_KINDS, FULL_RELEASE_KINDS, PERCENT_KINDS, STANDALONE_KINDS, AddOn, Adjustment, AdjustmentKind, Commission, ContractSignature, CommissionDue, CommissionKind, Plan, Product, SalaryPayment, Sale, Salesperson, SaleStatus, SalesConfig, SignatureStatus, StatementShare, StatementSignature
from apps.users.models import User

ZERO = Decimal('0')
MONEY = DecimalField(max_digits=16, decimal_places=2)
CONTRACT_REFRESH_INTERVAL = dt.timedelta(seconds=60)
logger = logging.getLogger(__name__)


def _clean(name: str) -> str:
    return ' '.join(name.split())


# Products / salespeople: small configurable lists with the same shape

def _create_named(model, *, name: str, **extra):
    try:
        with transaction.atomic():
            return model.objects.create(name=_clean(name), **extra)
    except IntegrityError:
        raise ValidationError(f'{model._meta.verbose_name.capitalize()} with this name already exists')


def _update_named(obj, **fields):
    if 'name' in fields:
        fields['name'] = _clean(fields['name'])
    for field, value in fields.items():
        setattr(obj, field, value)
    try:
        with transaction.atomic():
            obj.save(update_fields=list(fields) or None)
    except IntegrityError:
        raise ValidationError(f'{obj._meta.verbose_name.capitalize()} with this name already exists')
    return obj


def _delete_protected(obj):
    try:
        obj.delete()
    except ProtectedError:
        raise ValidationError(f'{obj._meta.verbose_name.capitalize()} is in use by sales; deactivate it instead')


def create_product_service(*, name: str) -> Product:
    return _create_named(Product, name=name)


def list_products_service(*, active: bool | None = None):
    qs = Product.objects.all()
    return qs if active is None else qs.filter(active=active)


def update_product_service(*, product_id: int, **fields) -> Product:
    return _update_named(Product.objects.get(pk=product_id), **fields)


def delete_product_service(*, product_id: int) -> None:
    _delete_protected(Product.objects.get(pk=product_id))


def _skus(skus: list[str]) -> list[str]:
    return [s.strip() for s in skus if s.strip()]


def create_plan_service(*, name: str, requires_contract: bool = True, nfe_skus: list[str] | None = None,
                        deliverables: str = '', handouts: str = '') -> Plan:
    return _create_named(Plan, name=name, requires_contract=requires_contract, nfe_skus=_skus(nfe_skus or []),
                         deliverables=deliverables.strip(), handouts=handouts.strip())


def list_plans_service(*, active: bool | None = None):
    qs = Plan.objects.all()
    return qs if active is None else qs.filter(active=active)


def update_plan_service(*, plan_id: int, **fields) -> Plan:
    if 'nfe_skus' in fields:
        fields['nfe_skus'] = _skus(fields['nfe_skus'])
    for field in ('deliverables', 'handouts'):
        if field in fields:
            fields[field] = fields[field].strip()
    return _update_named(Plan.objects.get(pk=plan_id), **fields)


def delete_plan_service(*, plan_id: int) -> None:
    _delete_protected(Plan.objects.get(pk=plan_id))


def create_add_on_service(*, name: str, deliverables: str = '') -> AddOn:
    return _create_named(AddOn, name=name, deliverables=deliverables.strip())


def list_add_ons_service(*, active: bool | None = None):
    qs = AddOn.objects.all()
    return qs if active is None else qs.filter(active=active)


def update_add_on_service(*, add_on_id: int, **fields) -> AddOn:
    if 'deliverables' in fields:
        fields['deliverables'] = fields['deliverables'].strip()
    return _update_named(AddOn.objects.get(pk=add_on_id), **fields)


def delete_add_on_service(*, add_on_id: int) -> None:
    AddOn.objects.get(pk=add_on_id).delete()  # sales just lose the extra


def create_salesperson_service(*, name: str, email: str = '', user_id: int | None = None, monthly_salary=Decimal('0'),
                               crm_amount=None, earns_commission: bool = True) -> Salesperson:
    return _create_named(Salesperson, name=name, email=email, user_id=user_id, monthly_salary=monthly_salary,
                         crm_amount=crm_amount, earns_commission=earns_commission)


def list_salespeople_service(*, active: bool | None = None):
    qs = Salesperson.objects.all()
    return qs if active is None else qs.filter(active=active)


def update_salesperson_service(*, salesperson_id: int, **fields) -> Salesperson:
    return _update_named(Salesperson.objects.get(pk=salesperson_id), **fields)


def delete_salesperson_service(*, salesperson_id: int) -> None:
    _delete_protected(Salesperson.objects.get(pk=salesperson_id))


# Sales
# Access follows the company. Each sale carries how much was received so far.

def _received(status=TransactionStatus.REALIZED):
    return Coalesce(
        Sum('receivables__amount', filter=Q(
            receivables__status=status, receivables__type=TransactionType.INFLOW,
        )),
        Value(ZERO), output_field=MONEY,
    )


def _sales_for(user: User):
    return Sale.objects.filter(company__in=list_companies_service(user=user))


def _with_totals(qs):
    return qs.annotate(
        received_amount=_received(TransactionStatus.REALIZED),
        scheduled_amount=_received(TransactionStatus.PLANNED),
    ).select_related(
        'company', 'contact', 'product', 'plan', 'salesperson', 'delivery_responsible', 'scheduler', 'contract_signature',
    ).prefetch_related('add_ons', Prefetch(
        'commissions',
        queryset=Commission.objects.filter(kind=CommissionKind.SCHEDULING).select_related('salesperson'),
        to_attr='scheduling_commissions',
    ))


SALE_REFS = ('contact_id', 'product_id', 'plan_id', 'salesperson_id', 'delivery_responsible_id', 'scheduler_id')


def _check_sale_refs(*, contact_id=None, product_id=None, plan_id=None, salesperson_id=None, delivery_responsible_id=None,
                     scheduler_id=None):
    for model, pk, label in (
        (Contact, contact_id, 'Contact'), (Product, product_id, 'Product'), (Plan, plan_id, 'Plan'),
        (Salesperson, salesperson_id, 'Salesperson'), (Salesperson, delivery_responsible_id, 'Delivery responsible'),
        (Salesperson, scheduler_id, 'Scheduler'),
    ):
        if pk is not None and not model.objects.filter(pk=pk).exists():
            raise ValidationError(f'{label} does not exist')


def _check_add_ons(ids: list[int] | None) -> list[int]:
    ids = list(dict.fromkeys(ids or []))
    if AddOn.objects.filter(pk__in=ids).count() != len(ids):
        raise ValidationError('Add-on does not exist')
    return ids


# Role on the sale -> its commission, at the value set in SalesConfig
ROLES = (('salesperson_id', CommissionKind.SELLER, 'seller_percent'),
         ('delivery_responsible_id', CommissionKind.ADVISOR, 'advisor_percent'),
         ('scheduler_id', CommissionKind.SCHEDULING, 'scheduling_amount'))


def _sync_role_commissions(sale: Sale, previous: dict[str, int | None], values: dict | None = None) -> None:
    """`previous`: the role fields that changed, with the person they had. That person's unpaid commission
    of the role goes; the new one gets the role's value (`values` overrides it), unless they do not earn
    commissions (owners). Paid commissions stay on record."""
    config = SalesConfig.get()
    for field, kind, setting in ROLES:
        if field not in previous:
            continue
        if previous[field]:
            sale.commissions.filter(kind=kind, salesperson_id=previous[field], payment__isnull=True).delete()  # type:ignore
        person_id = getattr(sale, field)
        value = (values or {}).get(kind) or getattr(config, setting)
        if not person_id or not value or not Salesperson.objects.filter(pk=person_id, earns_commission=True).exists() \
                or sale.commissions.filter(kind=kind, salesperson_id=person_id).exists():  # type:ignore
            continue
        Commission.objects.create(sale=sale, salesperson_id=person_id, kind=kind,
                                  **({'percent': value} if kind in PERCENT_KINDS else {'fixed_amount': value}))


def _send_form_automatically(user: User, sale: Sale) -> None:
    if sale.plan_id and not sale.plan.requires_contract:
        return
    from apps.sales.contract_form import send_form_automatically  # contract_form imports this module
    send_form_automatically(user, sale)


def create_sale_service(*, user: User, company_id: int, date: dt.date, amount: Decimal,
                        commission_values: dict | None = None, notify_form: bool = True,
                        add_on_ids: list[int] | None = None, receivables: dict | None = None,
                        warnings: list[str] | None = None, **fields) -> Sale:
    """`notify_form`: the customer form goes out by WhatsApp when enabled (the Pipedrive import sends it itself, after
    its own transaction, to record failures). `receivables`: arguments of `generate_receivables_service`, created in
    the same transaction (invalid ones undo the sale); the Asaas charges come after it and only add to `warnings`."""
    company = list_companies_service(user=user).get(pk=company_id)
    _check_sale_refs(**{k: fields.get(k) for k in SALE_REFS})
    add_on_ids = _check_add_ons(add_on_ids)
    for field in ('payment_method', 'payment_terms', 'notes', 'contract_extras'):
        if field in fields:
            fields[field] = fields[field].strip()
    try:
        with transaction.atomic(), pghistory.context(user=user.pk):
            sale = Sale.objects.create(company=company, date=date, amount=amount, **fields)
            sale.add_ons.set(add_on_ids)
            _sync_role_commissions(sale, {field: None for field, *_ in ROLES}, commission_values)
            if receivables:
                generate_receivables_service(user=user, sale_id=sale.pk, **receivables)
            fire_after_commit(Trigger.SALE_CREATED, sale_id=sale.pk)
            if sale.contract_signed_at:
                fire_after_commit(Trigger.CONTRACT_SIGNED, sale_id=sale.pk)
    except IntegrityError:
        raise ValidationError('Invalid sale')
    if receivables and warnings is not None:
        from apps.integrations.asaas import charge_sale_warnings
        warnings += charge_sale_warnings(user=user, sale=sale)
    if notify_form:
        _send_form_automatically(user, sale)
    return get_sale_service(user=user, sale_id=sale.pk)


SALE_ORDERING = ('date', '-date', 'amount', '-amount', 'created_at', '-created_at')


def filter_sales(
    *, user: User, company_id=None, date_from=None, date_to=None, status=None, product_id=None,
    salesperson_id=None, delivery_responsible_id=None, contact_id=None, search: str | None = None,
    ordering: str | None = None,
):
    filters = {
        'company_id': company_id, 'date__gte': date_from, 'date__lte': date_to, 'status': status,
        'product_id': product_id, 'salesperson_id': salesperson_id,
        'delivery_responsible_id': delivery_responsible_id, 'contact_id': contact_id,
    }
    lookups = {}
    for key, value in filters.items():
        if value is None or value == []:
            continue
        lookups[f'{key}__in' if isinstance(value, (list, tuple, set)) else key] = value
    qs = _sales_for(user).filter(**lookups)
    if search:
        search = search.removeprefix('#')
        condition = (
            Q(contact__name__icontains=search) | Q(contact__company_name__icontains=search)
            | Q(notes__icontains=search) | Q(payment_terms__icontains=search)
        )
        if search.isdigit():
            condition |= Q(pk=int(search))
        qs = qs.filter(condition)
    if ordering:
        if ordering not in SALE_ORDERING:
            raise ValidationError(f'Invalid ordering: {ordering}')
        qs = qs.order_by(ordering, '-id')
    return qs


def list_sales_service(*, user: User, **filters):
    # Totals join the receivables: aggregate over filter_sales(), never over this queryset
    return _with_totals(filter_sales(user=user, **filters))


def get_sale_service(*, user: User, sale_id: int) -> Sale:
    return _with_totals(_sales_for(user)).get(pk=sale_id)


def list_sale_suggestions_service(
    *, user: User, contact_id: int | None = None, company_id: int | None = None, search: str | None = None,
):
    """Small picker list: the customer's sales first, then other sales of the same company."""
    qs = _sales_for(user)
    if company_id is not None:
        list_companies_service(user=user).get(pk=company_id)
        qs = qs.filter(company_id=company_id)
    if search := (search or '').strip().removeprefix('#'):
        condition = (
            Q(contact__name__icontains=search) | Q(contact__company_name__icontains=search)
            | Q(company__name__icontains=search)
        )
        if search.isdigit():
            condition |= Q(pk=int(search))
        qs = qs.filter(condition)
    same_contact = Case(
        When(contact_id=contact_id, then=Value(True)), default=Value(False), output_field=BooleanField(),
    ) if contact_id is not None else Value(False, output_field=BooleanField())
    return qs.annotate(same_contact=same_contact).select_related('contact', 'plan', 'company').order_by(
        '-same_contact', '-date', '-id',
    )[:30]


def update_sale_service(*, user: User, sale_id: int, **fields) -> Sale:
    # ponytail: company is immutable, like transactions (receivables belong to it)
    sale = _sales_for(user).get(pk=sale_id)
    _check_sale_refs(**{k: fields.get(k) for k in SALE_REFS})
    add_on_ids = fields.pop('add_on_ids', None)  # None: untouched
    if add_on_ids is not None:
        add_on_ids = _check_add_ons(add_on_ids)
    for field in ('payment_method', 'payment_terms', 'notes', 'contract_extras'):
        if field in fields:
            fields[field] = fields[field].strip()
    previous = {field: getattr(sale, field) for field, *_ in ROLES if field in fields and fields[field] != getattr(sale, field)}
    contact_changed = 'contact_id' in fields and fields['contact_id'] != sale.contact_id  # the edit form always sends it
    for field, value in fields.items():
        setattr(sale, field, value)
    try:
        with transaction.atomic(), pghistory.context(user=user.pk):
            first_signature = bool(fields.get('contract_signed_at')) and _sales_for(user).select_for_update().get(
                pk=sale_id,
            ).contract_signed_at is None
            sale.save(update_fields=[*fields, 'updated_at'])
            if add_on_ids is not None:
                sale.add_ons.set(add_on_ids)
            _sync_role_commissions(sale, previous)
            if first_signature:
                fire_after_commit(Trigger.CONTRACT_SIGNED, sale_id=sale_id)
    except IntegrityError:
        raise ValidationError('Invalid sale')
    if contact_changed and sale.contact_id:  # a contact set later: the form goes out once it has a phone
        _send_form_automatically(user, sale)
    return get_sale_service(user=user, sale_id=sale.pk)


def delete_sale_service(*, user: User, sale_id: int) -> None:
    """Takes its receivables (paid ones too: the UI warns) and commissions along. Outflows that paid
    commissions stay: that money left the account."""
    sale = _sales_for(user).get(pk=sale_id)
    from apps.integrations.asaas import sync_charge
    for tx in sale.receivables.exclude(asaas_id=''):
        sync_charge(tx, deleted=True)
    with transaction.atomic(), pghistory.context(user=user.pk):
        series_ids = set(sale.receivables.exclude(series=None).values_list('series_id', flat=True))
        sale.receivables.all().delete()
        TransactionSeries.objects.filter(pk__in=series_ids, transactions=None).delete()
        sale.delete()


def _validate_receivables_plan(
    *, sale: Sale, remaining: Decimal, subgroup_id: int, installments: int, down_payment: Decimal,
    account_id: int | None,
) -> None:
    """Validate before redo deletes any Asaas charge, and again inside the generation transaction."""
    if not SubGroup.objects.filter(pk=subgroup_id).exists():
        raise ValidationError('Subgroup does not exist')
    if account_id is not None and not Account.objects.filter(pk=account_id, company_id=sale.company_id).exists():
        raise ValidationError('Account does not exist in this company')
    if remaining <= 0:
        raise ValidationError('Sale is already fully scheduled')
    if down_payment < 0 or down_payment >= remaining:
        raise ValidationError('Down payment must be lower than the amount to schedule')
    if installments < 0 or (installments == 0 and down_payment <= 0):
        raise ValidationError('installments must be at least 1')
    if installments > 120:
        raise ValidationError('count must be between 1 and 120')
    if installments > 1 and remaining - down_payment < Decimal('0.01') * installments:
        raise ValidationError('total_amount is too small for this many installments')


def generate_receivables_service(
    *, user: User, sale_id: int, subgroup_id: int, first_date: dt.date, installments: int,
    down_payment: Decimal = ZERO, down_payment_date: dt.date | None = None,
    account_id: int | None = None,
) -> list[Transaction]:
    """Create the sale's receivables: optional down payment + installments for the rest.

    Covers what is still not scheduled (sale amount - receivables already linked). With installments=0, creates
    only a down payment whose installments will be scheduled later.
    """
    sale = get_sale_service(user=user, sale_id=sale_id)
    linked = sale.receivables.filter(type=TransactionType.INFLOW).aggregate(
        total=Coalesce(Sum('amount'), Value(ZERO), output_field=MONEY))['total']
    remaining = sale.amount - linked
    _validate_receivables_plan(
        sale=sale, remaining=remaining, subgroup_id=subgroup_id, installments=installments,
        down_payment=down_payment, account_id=account_id,
    )

    common = {
        'company_id': sale.company_id, 'subgroup_id': subgroup_id, 'type': TransactionType.INFLOW,  # type:ignore
        'account_id': account_id, 'contact_id': sale.contact_id, 'status': TransactionStatus.PLANNED,  # type:ignore
    }
    rest = remaining - down_payment
    with transaction.atomic(), pghistory.context(user=user.pk):
        created = []
        if down_payment > 0:
            created.append(create_transaction_service(
                user=user, date=down_payment_date or sale.date, amount=down_payment,
                reference='Entrada', **common,
            ))
        if installments == 1:
            created.append(create_transaction_service(user=user, date=first_date, amount=rest, **common))
        elif installments > 1:
            series = create_series_service(
                user=user, kind='installment', count=installments, first_date=first_date,
                total_amount=rest, **common,
            )
            created.extend(series.transactions.order_by('series_index'))
        Transaction.objects.filter(pk__in=[t.pk for t in created]).update(sale=sale, sale_part=SalePart.INSTALLMENT)
        if down_payment > 0:
            Transaction.objects.filter(pk=created[0].pk).update(sale_part=SalePart.DOWN_PAYMENT)
    return list(Transaction.objects.filter(pk__in=[t.pk for t in created]).order_by('date', 'id'))


def redo_receivables_service(
    *, user: User, sale_id: int, subgroup_id: int, first_date: dt.date, installments: int,
    down_payment: Decimal = ZERO, down_payment_date: dt.date | None = None,
    account_id: int | None = None,
) -> dict[str, list[Transaction] | list[str]]:
    """Replace planned receivables and their Asaas charges; realized inflows stay and reduce the new plan."""
    from apps.dunning.services import flex_card_of
    from apps.integrations import asaas

    sale = get_sale_service(user=user, sale_id=sale_id)
    open_receivables = list(sale.receivables.filter(
        type=TransactionType.INFLOW, status=TransactionStatus.PLANNED,
    ).prefetch_related('invoices').order_by('date', 'id'))
    if not open_receivables:
        raise ValidationError('A venda não tem parcelas em aberto para refazer')

    realized = sale.receivables.filter(type=TransactionType.INFLOW, status=TransactionStatus.REALIZED).aggregate(
        total=Coalesce(Sum('amount'), Value(ZERO), output_field=MONEY))['total']
    _validate_receivables_plan(
        sale=sale, remaining=sale.amount - realized, subgroup_id=subgroup_id, installments=installments,
        down_payment=down_payment, account_id=account_id,
    )
    if down_payment and sale.receivables.filter(
            type=TransactionType.INFLOW, status=TransactionStatus.REALIZED, sale_part=SalePart.DOWN_PAYMENT).exists():
        raise ValidationError('Já existe uma entrada recebida; a nova entrada deve ser zero')

    # Every refusal happens before the first external deletion.
    for tx in open_receivables:
        if any(invoice.done or invoice.bling_id or invoice.asaas_id for invoice in tx.invoices.all()):
            raise ValidationError(f'A parcela #{tx.pk} tem nota fiscal emitida ou em emissão e não pode ser refeita')
        if tx.collection_case_id or tx.agreement_installment:
            raise ValidationError(f'A parcela #{tx.pk} está vinculada ao jurídico e não pode ser refeita')
        if flex_card_of(tx):
            raise ValidationError(f'A parcela #{tx.pk} está em um card de cobrança e não pode ser refeita')
    for tx in open_receivables:
        asaas.check_charge_not_paid(tx)

    # Outside the database transaction: after each remote delete, immediately remove the stale local link. If a later
    # call fails, retrying continues from the remaining charges and never leaves a receivable pointing at a deleted one.
    for tx in open_receivables:
        if tx.asaas_id:
            asaas.sync_charge(tx, deleted=True)
            with pghistory.context(user=user.pk):
                Transaction.objects.filter(pk=tx.pk).update(asaas_id='', asaas_url='')

    with transaction.atomic(), pghistory.context(user=user.pk):
        series_ids = {tx.series_id for tx in open_receivables if tx.series_id}
        Transaction.objects.filter(pk__in=[tx.pk for tx in open_receivables]).delete()
        TransactionSeries.objects.filter(pk__in=series_ids, transactions=None).delete()
        created = generate_receivables_service(
            user=user, sale_id=sale.pk, subgroup_id=subgroup_id, first_date=first_date, installments=installments,
            down_payment=down_payment, down_payment_date=down_payment_date, account_id=account_id,
        )

    warnings = asaas.charge_sale_warnings(user=user, sale=sale)
    receivables = list(sale.receivables.filter(pk__in=[tx.pk for tx in created]).select_related(
        'company', 'subgroup', 'account', 'contact', 'sale__plan').order_by('date', 'id'))
    return {'receivables': receivables, 'warnings': warnings}


def unlinked_receivables_service(*, user: User, sale_id: int):
    """Inflows of the sale's customer and company that still belong to no sale: candidates to link by hand."""
    sale = get_sale_service(user=user, sale_id=sale_id)
    if sale.contact_id is None:
        return Transaction.objects.none()
    return (Transaction.objects.filter(company_id=sale.company_id, contact_id=sale.contact_id,
                                       type=TransactionType.INFLOW, sale__isnull=True, transfer__isnull=True)
            .select_related('company', 'subgroup', 'account', 'contact').order_by('date', 'id'))


def link_receivables_service(*, user: User, sale_id: int, transaction_ids: list[int]) -> list[Transaction]:
    """Attach imported inflows through the same rules used by every transaction screen."""
    sale = get_sale_service(user=user, sale_id=sale_id)
    if sale.contact_id is None:
        raise ValidationError('Venda sem cliente: defina o cliente antes de vincular recebimentos')
    ids = list(dict.fromkeys(transaction_ids))
    link_transactions_to_sale_service(user=user, transaction_ids=ids, sale_id=sale.pk)
    return list(sale.receivables.filter(pk__in=ids).select_related(
        'company', 'subgroup', 'account', 'contact', 'sale__plan').order_by('date', 'id'))


# Commissions
# On the full sale amount, released once the contract is signed and the customer paid the down payment (the
# first installment when there is none; other kinds than seller/advisor: the first part paid), computed live so edited
# dates just work. Due the month after that payment or after the sale (SalesConfig). The amount follows the line:
# `percent` = % of the sale after the company's tax, `fixed_amount` = that value.

CENT = Decimal('0.01')


def tax_rate_for(c: Commission) -> Decimal:
    """Tax of the sale's month (annotated by _commissions_for), else the company's. Zero without a sale."""
    if not c.sale_id:  # type:ignore
        return ZERO
    if not hasattr(c, 'month_tax'):
        c.month_tax = MonthlyTax.objects.filter(  # type:ignore
            company_id=c.sale.company_id, month=c.sale.date.replace(day=1)).values_list('rate', flat=True).first()
    return c.month_tax if c.month_tax is not None else c.sale.company.tax_rate  # type:ignore


def commission_client(c: Commission) -> str:
    """Who it was sold to; without a sale, what it is for."""
    if not c.sale_id:  # type:ignore
        return c.description
    return c.sale.contact.name if c.sale.contact else f'Venda #{c.sale_id}'  # type:ignore


def commission_amount(c: Commission) -> Decimal:
    if c.payment_id is not None and c.paid_amount is not None:  # type:ignore
        return c.paid_amount  # frozen when paid
    if c.percent is not None:
        after_tax = c.sale.amount * (1 - tax_rate_for(c) / 100)
        return (after_tax * c.percent / 100).quantize(CENT)  # type:ignore
    return c.fixed_amount or ZERO


def _commissions_for(user: User):
    """`first_payment` = release date of the commission (NULL = not released): the later of the sale's payment
    (sellers/advisors: down payment fully paid, with none the first installment paid; other kinds: the first
    receivable paid, even one part of a split down payment; deposits never count) and its contract signature.
    Blank `sale_part` counts as an installment. Paid commissions keep the oldest realized inflow. Without a sale it
    is released on its own date. `owner_id` / `ref_date`: company and date of the sale, or of the commission itself."""
    inflows = Transaction.objects.filter(sale=OuterRef('sale_id'), type=TransactionType.INFLOW)
    down = inflows.filter(sale_part=SalePart.DOWN_PAYMENT)
    first = inflows.exclude(sale_part__in=[SalePart.DEPOSIT, SalePart.DOWN_PAYMENT]).order_by('date', 'id')
    earliest = inflows.exclude(sale_part=SalePart.DEPOSIT).order_by('date', 'id')
    full_release = Q(kind__in=list(FULL_RELEASE_KINDS))  # the others are released on the first part paid
    legacy = inflows.filter(status=TransactionStatus.REALIZED).order_by('date').values('date')[:1]
    companies = list_companies_service(user=user)
    return Commission.objects.filter(Q(sale__company__in=companies) | Q(company__in=companies)).select_related(
        'sale__company', 'sale__contact', 'company', 'salesperson', 'payment'
    ).annotate(
        owner_id=Coalesce('sale__company_id', 'company_id'), ref_date=Coalesce('sale__date', 'date'),
    ).annotate(
        has_down=Exists(down), down_open=Exists(down.exclude(status=TransactionStatus.REALIZED)),
        down_date=Subquery(down.order_by('-date').values('date')[:1]),
        first_date=Subquery(first.values('date')[:1]), first_status=Subquery(first.values('status')[:1]),
        earliest_date=Subquery(earliest.values('date')[:1]), earliest_status=Subquery(earliest.values('status')[:1]),
        contract_date=TruncDate('sale__contract_signed_at'),
    ).annotate(
        paid_on=Case(
            When(~full_release & Q(earliest_status=TransactionStatus.REALIZED), then='earliest_date'),
            When(~full_release, then=Value(None)),
            When(has_down=True, down_open=False, then='down_date'), When(has_down=True, then=Value(None)),
            When(first_status=TransactionStatus.REALIZED, then='first_date'),
            default=Value(None), output_field=DateField()),
    ).annotate(
        first_payment=Case(
            When(sale__isnull=True, then='date'),
            When(payment__isnull=False, then=Subquery(legacy)),
            When(paid_on__isnull=False, sale__plan__requires_contract=False, then='paid_on'),
            When(paid_on__isnull=False, contract_date__isnull=False, then=Greatest('paid_on', 'contract_date')),
            default=Value(None), output_field=DateField()),
        sale_month=TruncMonth('sale__date', output_field=DateField()),
    ).annotate(
        month_tax=Subquery(MonthlyTax.objects.filter(
            company_id=OuterRef('sale__company_id'), month=OuterRef('sale_month')).values('rate')[:1]),
    )


def _commission_values(kind: str, percent, fixed_amount):
    if kind in PERCENT_KINDS:
        if percent is None:
            raise ValidationError('This kind of commission needs a percent')
        return percent, None
    if kind in FIXED_KINDS:
        if fixed_amount is None:
            raise ValidationError('This kind of commission needs a fixed amount')
        return None, fixed_amount
    if (percent is None) == (fixed_amount is None):
        raise ValidationError('This kind of commission needs either a percent or a fixed amount')
    return percent, fixed_amount


def _check_standalone(kind: str, percent, description: str) -> None:
    if kind not in STANDALONE_KINDS:
        raise ValidationError('This kind of commission needs a sale')
    if percent is not None:
        raise ValidationError('A commission without a sale takes a fixed amount')
    if not description:
        raise ValidationError('A commission without a sale needs a description')


def create_standalone_commission_service(
    *, user: User, salesperson_id: int, company_id: int, date: dt.date, kind: str, fixed_amount, description: str,
    percent=None,
) -> Commission:
    """Commission on no sale (e.g. an internal project): released and due on `date`."""
    description = description.strip()
    _check_standalone(kind, percent, description)
    company = list_companies_service(user=user).get(pk=company_id)
    _check_sale_refs(salesperson_id=salesperson_id)
    percent, fixed_amount = _commission_values(kind, percent, fixed_amount)
    with transaction.atomic(), pghistory.context(user=user.pk):
        c = Commission.objects.create(salesperson_id=salesperson_id, company=company, date=date, kind=kind,
                                      fixed_amount=fixed_amount, description=description)
    return _commissions_for(user).get(pk=c.pk)


def list_sale_commissions_service(*, user: User, sale_id: int):
    _sales_for(user).get(pk=sale_id)
    return _commissions_for(user).filter(sale_id=sale_id).order_by('kind', 'id')


def create_commission_service(
    *, user: User, sale_id: int, salesperson_id: int, kind: str, percent=None, fixed_amount=None, description: str = '',
) -> Commission:
    sale = _sales_for(user).get(pk=sale_id)
    _check_sale_refs(salesperson_id=salesperson_id)
    percent, fixed_amount = _commission_values(kind, percent, fixed_amount)
    with transaction.atomic(), pghistory.context(user=user.pk):
        c = Commission.objects.create(
            sale=sale, salesperson_id=salesperson_id, kind=kind, percent=percent,
            fixed_amount=fixed_amount, description=description.strip(),
        )
    return _commissions_for(user).get(pk=c.pk)


def _editable_commission(user: User, commission_id: int) -> Commission:
    c = _commissions_for(user).get(pk=commission_id)
    if c.payment_id is not None:  # type:ignore
        raise ValidationError('Commission already paid: delete its payment first')
    return c


def update_commission_service(*, user: User, commission_id: int, **fields) -> Commission:
    c = _editable_commission(user, commission_id)
    if 'salesperson_id' in fields:
        _check_sale_refs(salesperson_id=fields['salesperson_id'])
    if 'description' in fields:
        fields['description'] = fields['description'].strip()
    if 'company_id' in fields:
        list_companies_service(user=user).get(pk=fields['company_id'])
    if c.sale_id and ({'date', 'company_id'} & fields.keys()):  # type:ignore
        raise ValidationError('Date and company come from the sale')
    for field, value in fields.items():
        setattr(c, field, value)
    # Switching % <-> R$ on a flexible kind: the value just set replaces the other one
    if fields.get('percent') is not None and 'fixed_amount' not in fields:
        c.fixed_amount = None
    if fields.get('fixed_amount') is not None and 'percent' not in fields:
        c.percent = None
    if not c.sale_id:  # type:ignore
        _check_standalone(c.kind, c.percent, c.description)
    c.percent, c.fixed_amount = _commission_values(c.kind, c.percent, c.fixed_amount)
    with transaction.atomic(), pghistory.context(user=user.pk):
        c.save()
    return _commissions_for(user).get(pk=c.pk)


def delete_commission_service(*, user: User, commission_id: int) -> None:
    c = _editable_commission(user, commission_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        c.delete()


def sales_month_for(due_month: dt.date) -> tuple[dt.date, dt.date]:
    """Commissions due in November come from October (sales or first payments)."""
    last = due_month.replace(day=1) - dt.timedelta(days=1)
    return last.replace(day=1), last


def list_commissions_service(*, user: User, month: dt.date | None = None, salesperson_id=None, company_id=None, status=None):
    # Canceled sale: its unpaid commissions disappear; paid ones stay on record. Zeroed ones (an owner on the sale,
    # e.g. Henrique) owe nothing: out of the list, so a batch payment never hits "Nothing to pay"
    qs = (_commissions_for(user).exclude(sale__status=SaleStatus.CANCELED, payment__isnull=True)  # no sale: stays
          .exclude(payment__isnull=True, percent=0).exclude(payment__isnull=True, fixed_amount=0))
    if status == 'planned':  # waiting for the customer's first payment: no due month yet
        qs, month, status = qs.filter(first_payment__isnull=True, payment__isnull=True), None, None
    else:
        qs = qs.filter(Q(first_payment__isnull=False) | Q(payment__isnull=False))  # released (or paid before the rule)
    if month:
        if SalesConfig.get().commission_due == CommissionDue.PAYMENT:
            qs = qs.annotate(due_base=Coalesce('first_payment', 'ref_date')).filter(due_base__range=sales_month_for(month))
        else:
            qs = qs.filter(ref_date__range=sales_month_for(month))
    if salesperson_id:
        qs = qs.filter(salesperson_id__in=salesperson_id)
    if company_id:
        qs = qs.filter(owner_id__in=company_id)
    if status:
        qs = qs.filter(payment__isnull=status == 'pending')
    return qs.order_by('salesperson__name', 'ref_date', 'id')


def _contact_for(salesperson: Salesperson) -> Contact:
    return Contact.objects.filter(name__iexact=salesperson.name).order_by('pk').first() \
        or create_contact_service(name=salesperson.name)


def pay_commissions_service(*, user: User, ids: list[int], date: dt.date, subgroup_id: int,
                            month: dt.date | None = None) -> list[Transaction]:
    """One realized outflow per professional and company; the commissions get linked to it (paid).
    Competence = the sales month the statement refers to (`month` is the statement's due month; without it, the
    latest sales month among the commissions)."""
    with transaction.atomic(), pghistory.context(user=user.pk):
        items = list(_commissions_for(user).filter(pk__in=ids).select_for_update(of=('self',)))
        if len(items) != len(set(ids)):
            raise Commission.DoesNotExist('One or more commissions do not exist')
        if any(c.payment_id is not None for c in items):  # type:ignore
            raise ValidationError('Some commissions are already paid')
        if any(c.sale_id and c.sale.status == SaleStatus.CANCELED for c in items):  # type:ignore
            raise ValidationError('Commissions of canceled sales cannot be paid')
        if any(c.first_payment is None for c in items):  # type:ignore
            raise ValidationError('Comissão liberada só após o contrato assinado e a entrada (ou a 1ª parcela) paga')
        groups: dict[tuple[int, int], list[Commission]] = {}
        for c in items:
            groups.setdefault((c.salesperson_id, c.owner_id), []).append(c)  # type:ignore
        payments = []
        for group in groups.values():
            amounts = [commission_amount(c) for c in group]
            total = sum(amounts, ZERO)
            if total <= 0:
                raise ValidationError(f'Nothing to pay to {group[0].salesperson.name}')
            months = sorted({c.ref_date.strftime('%m/%Y') for c in group})  # type:ignore
            competence = sales_month_for(month)[0] if month else max(c.ref_date for c in group).replace(day=1)  # type:ignore
            tx = create_transaction_service(
                user=user, company_id=group[0].owner_id, subgroup_id=subgroup_id, date=date,  # type:ignore
                amount=total, type=TransactionType.OUTFLOW, status=TransactionStatus.REALIZED, competence=competence,
                contact_id=_contact_for(group[0].salesperson).pk,
                reference=f'Comissões vendas {", ".join(months)}'[:120],
                notes='\n'.join(f'{commission_client(c)} · {c.get_kind_display()}: {a}' for c, a in zip(group, amounts)),
            )
            for c, a in zip(group, amounts):
                c.payment, c.paid_amount = tx, a
            Commission.objects.bulk_update(group, ['payment', 'paid_amount'])
            payments.append(tx)
    return payments


# Monthly statement: fixed pay + commissions due in the month

def salary_statement_service(*, user: User, salesperson_id: int, month: dt.date) -> dict:
    person = Salesperson.objects.get(pk=salesperson_id)
    month = month.replace(day=1)
    paid = SalaryPayment.objects.filter(salesperson=person, month=month).select_related('payment').first()
    return {
        'salesperson': person,
        'month': month,
        'sales_month': sales_month_for(month)[0],
        'salary': paid.amount if paid else person.monthly_salary,
        'salary_payment_id': paid.payment_id if paid else None,
        'salary_paid_on': paid.payment.date if paid else None,
        'adjustments': list(Adjustment.objects.filter(salesperson=person, month=month).select_related('payment')),
        'commissions': list(list_commissions_service(user=user, month=month, salesperson_id=[person.pk])
                            .select_related('sale__company', 'sale__contact', 'salesperson', 'payment')),
        'signature': StatementSignature.objects.filter(salesperson=person, month=month).first(),
    }


def pay_salary_service(*, user: User, salesperson_id: int, month: dt.date, date: dt.date,
                       company_id: int, subgroup_id: int, amount: Decimal | None = None) -> Transaction:
    """Realized outflow for the fixed pay; the amount is frozen in SalaryPayment (one per month)."""
    month = month.replace(day=1)
    with transaction.atomic(), pghistory.context(user=user.pk):
        person = Salesperson.objects.select_for_update().get(pk=salesperson_id)
        if SalaryPayment.objects.filter(salesperson=person, month=month).exists():
            raise ValidationError('Fixed pay of this month is already paid')
        amount = person.monthly_salary if amount is None else amount
        if amount <= 0:
            raise ValidationError(f'{person.name} has no fixed pay')
        # open deductions are netted in the same transfer
        deductions = list(Adjustment.objects.select_for_update()
                          .filter(salesperson=person, month=month, amount__lt=0, payment__isnull=True))
        net = amount + sum((a.amount for a in deductions), ZERO)
        if net <= 0:
            raise ValidationError('Descontos maiores que o fixo')
        tx = create_transaction_service(
            user=user, company_id=company_id, subgroup_id=subgroup_id, date=date, amount=net,
            type=TransactionType.OUTFLOW, status=TransactionStatus.REALIZED, competence=sales_month_for(month)[0],
            contact_id=_contact_for(person).pk, reference=f'Fixo ref. {sales_month_for(month)[0]:%m/%Y}',
            notes='\n'.join(f'{a.description}: {a.amount}' for a in deductions),
        )
        SalaryPayment.objects.create(salesperson=person, month=month, amount=amount, payment=tx)
        for a in deductions:
            a.payment = tx
        Adjustment.objects.bulk_update(deductions, ['payment'])
    return tx


# Statement signature (ZapSign): one document per salesperson + month

def _delete_on_zapsign(signature: StatementSignature) -> None:
    """Removes a pending document; one already gone there (404) is fine."""
    try:
        zapsign.request('DELETE', f'/docs/{signature.doc_token}/')
    except ValidationError as e:
        if e.code != 404:  # already gone on ZapSign
            raise


def send_statement_signature_service(*, user: User, salesperson_id: int, month: dt.date) -> StatementSignature:
    config = ZapSignConfig.get()
    zapsign.check_configured(config)
    person = Salesperson.objects.select_related('user').get(pk=salesperson_id)
    email = person.email or (person.user.email if person.user_id else '')
    if config.send_email and not email:
        raise ValidationError(f'Cadastre o e-mail de {person.name} na Equipe')
    month = month.replace(day=1)
    statement = salary_statement_service(user=user, salesperson_id=person.pk, month=month)
    from apps.sales.statement_pdf import statement_pdf  # it imports this module
    pdf = statement_pdf(statement)
    previous = StatementSignature.objects.filter(salesperson=person, month=month).first()
    if previous and previous.status == SignatureStatus.PENDING:  # a signed one is kept on ZapSign
        _delete_on_zapsign(previous)
    # Screen signature, plus a code sent to the email when enabled and there is an email to send it to
    auth_mode = 'assinaturaTela-tokenEmail' if config.email_code and email else 'assinaturaTela'
    signer = {'name': person.name, 'lock_name': True, 'auth_mode': auth_mode,
              'send_automatic_email': config.send_email, 'require_selfie_photo': config.require_selfie,
              'send_automatic_whatsapp': False, 'signature_placement': '<<assinatura>>'}
    if email:
        signer.update(email=email, lock_email=True)
    doc = zapsign.request('POST', '/docs/', {
        'name': f"Demonstrativo de comissões - {person.name} - {statement['sales_month']:%m/%Y}"[:255],
        'base64_pdf': base64.b64encode(pdf).decode(), 'lang': 'pt-br', 'disable_signer_emails': not config.send_email,
        'external_id': f'statement-{person.pk}-{month:%Y-%m}',
        'signers': [signer],
    })
    with transaction.atomic(), pghistory.context(user=user.pk):
        signature, _ = StatementSignature.objects.update_or_create(
            salesperson=person, month=month,
            defaults={'doc_token': doc['token'], 'sign_url': doc['signers'][0]['sign_url'],
                      'status': SignatureStatus.PENDING, 'signed_at': None, 'created_by': user},
        )
    return signature


def revoke_statement_signature_service(*, user: User, salesperson_id: int, month: dt.date) -> StatementSignature:
    """Pending or signed only. A pending document is deleted on ZapSign; a signed one stays there as a record."""
    signature = StatementSignature.objects.filter(salesperson_id=salesperson_id, month=month.replace(day=1)).first()
    if signature is None or signature.status not in (SignatureStatus.PENDING, SignatureStatus.SIGNED):
        raise ValidationError('Nada para revogar')
    if signature.status == SignatureStatus.PENDING:
        _delete_on_zapsign(signature)
    with transaction.atomic(), pghistory.context(user=user.pk):
        signature.status = SignatureStatus.REVOKED
        signature.save(update_fields=['status'])
    return signature


def statement_signed_file_service(*, user: User, salesperson_id: int, month: dt.date) -> str:
    signature = StatementSignature.objects.filter(salesperson_id=salesperson_id, month=month.replace(day=1)).first()
    if signature is None or signature.status != SignatureStatus.SIGNED:
        raise ValidationError('Demonstrativo ainda não assinado')
    url = zapsign.request('GET', f'/docs/{signature.doc_token}/').get('signed_file')  # temporary link, 60 min
    if not url:
        raise ValidationError('Arquivo assinado indisponível no ZapSign')
    return url


# Contract signature (ZapSign): one document per sale, signed by the customer

def _phone_digits(phone: str) -> str:
    digits = ''.join(c for c in phone if c.isdigit())
    return digits[2:] if len(digits) > 11 and digits.startswith('55') else digits


def _signer(config: ZapSignConfig, name: str, email: str, phone: str = '', *, selfie: bool | None = None,
            email_code: bool | None = None, qualification: str = '') -> dict:
    """A ZapSign signer; authentication defaults to the ZapSign config (statements), contracts pass the company's."""
    email_code = config.email_code if email_code is None else email_code
    auth_mode = 'assinaturaTela-tokenEmail' if email_code and email else 'assinaturaTela'
    signer = {'name': name, 'lock_name': True, 'auth_mode': auth_mode,
              'send_automatic_email': config.send_email,
              'require_selfie_photo': config.require_selfie if selfie is None else selfie,
              'send_automatic_whatsapp': False}
    if qualification:
        signer['qualification'] = qualification
    if email:
        signer.update(email=email, lock_email=True)
    if phone := _phone_digits(phone):
        signer.update(phone_country='55', phone_number=phone)
    return signer


def request_contract_signature_service(*, user: User, sale_id: int, attachment_id: int | None = None) -> ContractSignature:
    """Sends the contract to everyone who signs it (the customer and partners with an e-mail, the company's contractor
    and witnesses): the sale's generated contract rendered to PDF and saved as an attachment, or one PDF already
    attached (`attachment_id`). Signatures go where the template's signature blocks are. A pending previous document
    is replaced."""
    from apps.sales.contract import QUALIFICATION, get_contract_service, render_contract, signers_of
    from apps.sales.contract_form import send_signing_links
    config = ZapSignConfig.get()
    zapsign.check_configured(config)
    sale = _sales_for(user).select_related('contact', 'company').get(pk=sale_id)
    contact = sale.contact
    if contact is None:
        raise ValidationError('Informe o cliente da venda')
    name = f'Contrato - {contact.name} - {sale.date:%d/%m/%Y}'
    positions = {}
    if attachment_id is None:
        contract = get_contract_service(user=user, sale_id=sale_id)
        if contract is None:
            raise ValidationError('Gere o contrato primeiro')
        (pdf, positions), attachment = render_contract(contract), None
    else:
        attachment = sale.attachments.filter(pk=attachment_id).first()  # type:ignore
        if attachment is None or not attachment.name.lower().endswith('.pdf'):
            raise ValidationError('Escolha um PDF da venda')
        with attachment.file.open('rb') as f:
            pdf = f.read()
    people = signers_of(sale)
    for person in people:
        if person.role != 'client' and not person.email:
            raise ValidationError(f'Cadastre o e-mail de {person.name} nas assinaturas do contrato da empresa')
        if person.role == 'client' and config.send_email and not person.email:
            raise ValidationError(f'Cadastre o e-mail de {person.name}')
    previous = ContractSignature.objects.filter(sale=sale).first()
    if previous and previous.status == SignatureStatus.PENDING:  # a signed one is kept on ZapSign
        _delete_on_zapsign(previous)
    doc = zapsign.request('POST', '/docs/', {
        'name': name[:255],
        'base64_pdf': base64.b64encode(pdf).decode(), 'lang': 'pt-br', 'disable_signer_emails': not config.send_email,
        'external_id': f'contract-{sale.pk}',
        'signers': [_signer(config, p.name, p.email, p.phone, selfie=p.selfie, email_code=p.email_code,
                            qualification=QUALIFICATION[p.role]) for p in people],
    })
    rubricas = [{'type': 'signature', 'page': at['page'], 'signer_token': zapsign_signer['token'],
                 'relative_position_left': round(at['left'], 2), 'relative_position_bottom': round(at['bottom'], 2),
                 'relative_size_x': round(at['width'], 2), 'relative_size_y': round(at['height'], 2)}
                for p, zapsign_signer in zip(people, doc['signers']) if (at := positions.get(p.key))]
    if rubricas:
        try:
            zapsign.request('POST', f'/docs/{doc["token"]}/place-signatures/', {'rubricas': rubricas})
        except ValidationError:  # do not leave a document with signatures in the wrong place
            _delete_on_zapsign(ContractSignature(doc_token=doc['token']))  # type:ignore
            raise
    with transaction.atomic(), pghistory.context(user=user.pk):
        if attachment is None:  # keep what was sent
            Attachment.objects.create(
                content_type=ContentType.objects.get_for_model(Sale), object_id=sale.pk,
                file=ContentFile(pdf, name=f'{name}.pdf'), name=f'{name}.pdf'[:255], mime_type='application/pdf',
                size=len(pdf), uploaded_by=user)
        signature, _ = ContractSignature.objects.update_or_create(
            sale=sale,
            defaults={'doc_token': doc['token'], 'sign_url': doc['signers'][0]['sign_url'],
                      'client_tokens': [zapsign_signer['token'] for p, zapsign_signer in zip(people, doc['signers'])
                                        if p.role == 'client'],
                      'status': SignatureStatus.PENDING, 'signed_at': None, 'checked_at': None, 'created_by': user},
        )
    signature.warnings = send_signing_links(people, doc['signers'])  # type:ignore  # after the document exists: never undoes it
    return signature


def _contract_signature(user: User, sale_id: int) -> ContractSignature | None:
    _sales_for(user).get(pk=sale_id)
    return ContractSignature.objects.select_related('sale').filter(sale_id=sale_id).first()


def _refresh_contract_signature(*, signature: ContractSignature, user: User | None = None,
                                force: bool = False) -> ContractSignature:
    """Poll one pending document. Automatic callers claim a 60-second slot before making the request."""
    now = timezone.now()
    pending = ContractSignature.objects.filter(pk=signature.pk, status=SignatureStatus.PENDING)
    if not force:
        pending = pending.filter(Q(checked_at__isnull=True) | Q(checked_at__lte=now - CONTRACT_REFRESH_INTERVAL))
    if not pending.update(checked_at=now):
        signature.refresh_from_db()
        return signature
    try:
        document = zapsign.request('GET', f'/docs/{signature.doc_token}/')
    except ValidationError:
        logger.exception('Could not refresh contract signature %s from ZapSign', signature.pk)
        signature.refresh_from_db()
        return signature
    context = {'source': 'zapsign-refresh', **({'user': user.pk} if user is not None else {})}
    with transaction.atomic(), pghistory.context(**context):
        signature.refresh_from_db()  # a webhook may have signed it while the request was in flight
        zapsign.apply_client_signature(signature, document.get('signers') or [])
    return signature


def refresh_contract_signature_service(*, user: User, sale_id: int,
                                       force: bool = False) -> ContractSignature | None:
    signature = _contract_signature(user, sale_id)  # company scope is checked before any ZapSign request
    if signature is None or signature.status != SignatureStatus.PENDING:
        return signature
    return _refresh_contract_signature(signature=signature, user=user, force=force)


def revoke_contract_signature_service(*, user: User, sale_id: int) -> ContractSignature:
    """Pending or signed only. A pending document is deleted on ZapSign; a signed one stays there as a record
    and stops counting as the sale's contract signature."""
    signature = _contract_signature(user, sale_id)
    if signature is None or signature.status not in (SignatureStatus.PENDING, SignatureStatus.SIGNED):
        raise ValidationError('Nada para revogar')
    if signature.status == SignatureStatus.PENDING:
        _delete_on_zapsign(signature)
    with transaction.atomic(), pghistory.context(user=user.pk):
        if signature.status == SignatureStatus.SIGNED and signature.sale.contract_signed_at == signature.signed_at:
            Sale.objects.filter(pk=sale_id).update(contract_signed_at=None)
        signature.status = SignatureStatus.REVOKED
        signature.save(update_fields=['status'])
    return signature


def contract_signed_file_service(*, user: User, sale_id: int) -> str:
    signature = _contract_signature(user, sale_id)
    if signature is None or signature.status != SignatureStatus.SIGNED:
        raise ValidationError('Contrato ainda não assinado')
    url = zapsign.request('GET', f'/docs/{signature.doc_token}/').get('signed_file')  # temporary link, 60 min
    if not url:
        raise ValidationError('Arquivo assinado indisponível no ZapSign')
    return url


def set_contract_signed_service(*, user: User, sale_id: int, signed_on: dt.date | None) -> Sale:
    """Contract signed on paper: the date it was signed (None = not signed)."""
    with transaction.atomic(), pghistory.context(user=user.pk):
        sale = _sales_for(user).select_for_update(of=('self',)).get(pk=sale_id)
        first_signature = sale.contract_signed_at is None and signed_on is not None
        sale.contract_signed_at = timezone.make_aware(dt.datetime.combine(signed_on, dt.time.min)) if signed_on else None
        sale.save(update_fields=['contract_signed_at', 'updated_at'])
        if first_signature:
            fire_after_commit(Trigger.CONTRACT_SIGNED, sale_id=sale.pk)
    return get_sale_service(user=user, sale_id=sale_id)


# Adjustments: credits and deductions of a month

def create_adjustment_service(*, user: User, salesperson_id: int, month: dt.date, description: str, amount: Decimal,
                              kind: AdjustmentKind | None = None) -> Adjustment:
    if not amount:
        raise ValidationError('Amount cannot be zero')
    kind = kind or (AdjustmentKind.DEDUCTION if amount < 0 else AdjustmentKind.BONUS)
    if (kind == AdjustmentKind.DEDUCTION) != (amount < 0):
        expected = 'negativo' if kind == AdjustmentKind.DEDUCTION else 'positivo'
        raise ValidationError(f'O tipo {AdjustmentKind(kind).label} exige valor {expected}')
    person = Salesperson.objects.get(pk=salesperson_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        return Adjustment.objects.create(salesperson=person, month=month.replace(day=1), kind=kind,
                                         description=description.strip(), amount=amount)


def delete_adjustment_service(*, user: User, adjustment_id: int) -> None:
    adj = Adjustment.objects.get(pk=adjustment_id)
    if adj.payment_id is not None:  # type:ignore
        raise ValidationError('Paid adjustments cannot be removed')
    with transaction.atomic(), pghistory.context(user=user.pk):
        adj.delete()


def pay_adjustments_service(*, user: User, salesperson_id: int, month: dt.date, date: dt.date,
                            company_id: int, subgroup_id: int) -> list[Transaction]:
    """Open adjustments of the month: credits -> one outflow, deductions still open (fixed pay already paid) -> one reversal (inflow)."""
    with transaction.atomic(), pghistory.context(user=user.pk):
        person = Salesperson.objects.get(pk=salesperson_id)
        items = list(Adjustment.objects.select_for_update()
                     .filter(salesperson=person, month=month.replace(day=1), payment__isnull=True))
        if not items:
            raise ValidationError('No open adjustments')
        ref = f'Ajustes ref. {sales_month_for(month)[0]:%m/%Y}'
        payments = []
        for type, group in ((TransactionType.OUTFLOW, [a for a in items if a.amount > 0]),
                            (TransactionType.INFLOW, [a for a in items if a.amount < 0])):
            if not group:
                continue
            tx = create_transaction_service(
                user=user, company_id=company_id, subgroup_id=subgroup_id, date=date,
                amount=abs(sum((a.amount for a in group), ZERO)), type=type, status=TransactionStatus.REALIZED,
                competence=sales_month_for(month)[0], contact_id=_contact_for(person).pk, reference=ref,
                notes='\n'.join(f'{a.description}: {a.amount}' for a in group),
            )
            for a in group:
                a.payment = tx
            Adjustment.objects.bulk_update(group, ['payment'])
            payments.append(tx)
    return payments


# Public statement link: random token + generated password (stored hashed, shown once)

SHARE_DAYS = 60
SHARE_MAX_ATTEMPTS = 10
_PASSWORD_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no 0/O/1/I


def share_statement_service(*, user: User, salesperson_id: int, month: dt.date) -> tuple[StatementShare, str]:
    """(Re)generates the link of a month: a new token and password invalidate the previous ones."""
    person = Salesperson.objects.get(pk=salesperson_id)
    password = ''.join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(8))
    share, _ = StatementShare.objects.update_or_create(
        salesperson=person, month=month.replace(day=1),
        defaults={'token': secrets.token_urlsafe(32), 'password': make_password(password), 'failed_attempts': 0,
                  'expires_at': timezone.now() + dt.timedelta(days=SHARE_DAYS), 'created_by': user},
    )
    return share, password


def public_statement_service(*, token: str, password: str) -> dict:
    share = StatementShare.objects.select_related('created_by').filter(
        token=token, expires_at__gt=timezone.now(), failed_attempts__lt=SHARE_MAX_ATTEMPTS, created_by__is_active=True,
    ).first()
    if share is None:  # unknown, expired or locked: same answer
        raise StatementShare.DoesNotExist('Link not found')
    if not check_password(password.strip().upper(), share.password):
        StatementShare.objects.filter(pk=share.pk).update(failed_attempts=F('failed_attempts') + 1)
        raise ValidationError('Senha incorreta')
    return salary_statement_service(user=share.created_by, salesperson_id=share.salesperson_id, month=share.month)  # type:ignore


# Tax by month: changes the unpaid seller/advisor commissions of that month's sales

def list_month_taxes_service(*, user: User, month: dt.date) -> list[dict]:
    month = month.replace(day=1)
    rates = dict(MonthlyTax.objects.filter(month=month).values_list('company_id', 'rate'))
    return [{'company_id': c.pk, 'company_name': c.name, 'default_rate': c.tax_rate, 'rate': rates.get(c.pk)}
            for c in list_companies_service(user=user).order_by('name')]


def set_month_tax_service(*, user: User, company_id: int, month: dt.date, rate: Decimal | None) -> None:
    """rate None = back to the company's default."""
    company = list_companies_service(user=user).get(pk=company_id)
    month = month.replace(day=1)
    with transaction.atomic(), pghistory.context(user=user.pk):
        if rate is None:
            MonthlyTax.objects.filter(company=company, month=month).delete()
        else:
            MonthlyTax.objects.update_or_create(company=company, month=month, defaults={'rate': rate})
