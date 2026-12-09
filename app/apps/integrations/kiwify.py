"""Kiwify checkout: signed order webhooks create contract-less training sales and their cash movements.

Kiwify has two payload shapes in circulation. The parser below deliberately accepts both and keeps the
cents-to-money conversion in one place so a real delivery can confirm the assumption without touching the import.
"""

import datetime as dt
import hashlib
import hmac
import json
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

import pghistory
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.companies.models import Company
from apps.companies.services import list_companies_service
from apps.finance.models import (
    CUSTOMER_REQUIRED,
    Account,
    Contact,
    ContactKind,
    InvoiceKind,
    SalePart,
    SubGroup,
    Transaction,
    TransactionStatus,
    TransactionType,
)
from apps.finance.services import create_transaction_service
from apps.integrations import bling
from apps.integrations.models import EventStatus, KiwifyConfig, WebhookEvent
from apps.sales.models import InvoiceMode, Plan, Product, Sale, SaleStatus
from apps.sales.services import create_sale_service
from apps.users.models import User

logger = logging.getLogger(__name__)
CENT = Decimal('0.01')
SOURCE = 'kiwify'
REJECTED_KEY = 'recusado'
APPROVED = {'order_approved', 'paid'}
REFUNDED = {'order_refunded', 'refunded'}
CHARGEBACK = {'chargeback', 'chargedback'}
PAYMENT_METHODS = {
    'credit_card': 'Cartão de crédito',
    'pix': 'Pix',
    'boleto': 'Boleto',
    'billet': 'Boleto',
}


@dataclass
class OrderData:
    order_id: str = ''
    order_ref: str = ''
    event_type: str = ''
    status: str = ''
    payment_method: str = ''
    installments: int | None = None
    approved_date: dt.date | None = None
    invalid_approved_date: bool = False
    gross: Decimal | None = None
    net: Decimal | None = None
    direct_fee: Decimal | None = None
    customer: dict[str, str] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        event = self.event_type or self.status
        if event in APPROVED:
            return 'approved'
        if event in REFUNDED:
            return 'refund'
        if event in CHARGEBACK:
            return 'chargeback'
        return 'ignored'

    @property
    def fee(self) -> Decimal:
        if self.net is not None and self.gross is not None and self.net < self.gross:
            return self.gross - self.net
        return self.direct_fee or Decimal('0')


def cents_to_money(value: Any) -> Decimal | None:
    """Kiwify amounts are integer cents; numeric strings are accepted too. Invalid/blank values stay absent."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not re.fullmatch(r'-?\d+(?:\.\d+)?', text):
        return None
    try:
        return (Decimal(text) / 100).quantize(CENT)
    except InvalidOperation:
        return None


def _mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _first(mapping: dict, *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and (not isinstance(value, str) or value.strip()):
            return value
    return None


def _text(value: Any, length: int | None = None) -> str:
    if value is None or isinstance(value, (dict, list, tuple, bool)):
        return ''
    text = str(value).strip()
    return text[:length] if length else text


def _approved_date(value: Any) -> tuple[dt.date | None, bool]:
    text = _text(value)
    if not text:
        return None, False
    try:
        return dt.datetime.fromisoformat(text.replace('Z', '+00:00')).date(), False
    except ValueError:
        pass
    try:
        return dt.date.fromisoformat(text[:10]), False
    except ValueError:
        return None, True


def _installments(value: Any) -> int | None:
    text = _text(value)
    if not text or not text.isdigit():
        return None
    number = int(text)
    return number if 1 <= number <= 120 else None


def parse_order(payload: dict) -> OrderData:
    """Read both the legacy webhook (capitalized nested objects) and the API-like lowercase shape."""
    payload = _mapping(payload)
    legacy_customer = _mapping(payload.get('Customer'))
    customer = _mapping(payload.get('customer'))
    address = _mapping(customer.get('address'))
    commissions = _mapping(payload.get('Commissions'))
    payment = _mapping(payload.get('payment'))

    order_id = _text(_first(payload, 'order_id', 'id'))
    event_type = _text(_first(payload, 'webhook_event_type', 'event_type')).lower()
    status = _text(_first(payload, 'order_status', 'status')).lower()
    approved_date, invalid_date = _approved_date(payload.get('approved_date'))

    gross = cents_to_money(_first(commissions, 'charge_amount', 'product_base_price'))
    if gross is None:
        gross = cents_to_money(payment.get('charge_amount'))
    # my_commission is what the producer keeps; Kiwify's real payloads repeat the gross in settlement_amount
    net = cents_to_money(commissions.get('my_commission'))
    if net is None:
        net = cents_to_money(_first(payment, 'net_amount', 'settlement_amount'))
    direct_fee = cents_to_money(commissions.get('kiwify_fee'))
    if direct_fee is None:
        direct_fee = cents_to_money(payment.get('fee'))

    def customer_value(*keys: str) -> Any:
        return _first(legacy_customer, *keys) if legacy_customer else _first(customer, *keys)

    def address_value(*keys: str) -> Any:
        value = _first(legacy_customer, *keys)
        return value if value is not None else _first(address, *keys)

    document = re.sub(r'\D', '', _text(customer_value('CPF', 'cpf', 'CNPJ', 'cnpj', 'document')))[:14]
    normalized_customer = {
        'name': _text(customer_value('full_name', 'name'), 160),
        'email': _text(customer_value('email'), 100).lower(),
        'phone': _text(customer_value('mobile', 'phone'), 50),
        'document': document,
        'postal_code': re.sub(r'\D', '', _text(address_value('zipcode', 'postal_code')))[:8],
        'address_street': _text(address_value('street', 'address_street'), 120),
        'address_number': _text(address_value('number', 'address_number'), 20),
        'address_complement': _text(address_value('complement', 'address_complement'), 60),
        'address_district': _text(address_value('neighborhood', 'district', 'address_district'), 60),
        'address_city': _text(address_value('city', 'address_city'), 80),
        'address_state': _text(address_value('state', 'address_state'), 2).upper(),
    }
    method = _text(payload.get('payment_method'))
    return OrderData(
        order_id=order_id,
        order_ref=_text(_first(payload, 'order_ref', 'reference')) or order_id,
        event_type=event_type,
        status=status,
        payment_method=PAYMENT_METHODS.get(method.lower(), _text(method, 60)),
        installments=_installments(payload.get('installments')),
        approved_date=approved_date,
        invalid_approved_date=invalid_date,
        gross=gross,
        net=net,
        direct_fee=direct_fee,
        customer=normalized_customer,
    )


# Settings and authentication


def authenticate(body: bytes, signature: str | None) -> str | None:
    """Returns why the delivery is rejected, or None when the signature matches."""
    token = KiwifyConfig.get().token
    if not token:
        return 'Token da Kiwify não configurado no sistema'
    if not signature:
        return 'Requisição sem o parâmetro signature'
    expected = hmac.new(token.encode(), body, hashlib.sha1).hexdigest()
    if not hmac.compare_digest(signature.strip().lower().encode(), expected.encode()):
        return 'Assinatura inválida: confira se o token salvo é o mesmo do webhook na Kiwify'
    return None


def save_config_service(
    *, token: str | None, user_id: int | None, company_id: int | None, account_id: int | None,
    revenue_subgroup_id: int | None, fee_subgroup_id: int | None, fee_contact_id: int | None,
    product_id: int | None, plan_id: int | None,
) -> KiwifyConfig:
    for model, pk, label in (
        (User, user_id, 'Usuário'), (Company, company_id, 'Empresa'), (Product, product_id, 'Produto'),
        (Plan, plan_id, 'Plano'), (Contact, fee_contact_id, 'Contato da taxa'),
        (SubGroup, revenue_subgroup_id, 'Subgrupo de receita'), (SubGroup, fee_subgroup_id, 'Subgrupo da taxa'),
    ):
        if pk is not None and not model.objects.filter(pk=pk).exists():
            raise ValidationError(f'{label} não encontrado')
    if account_id is not None and (
        company_id is None or not Account.objects.filter(pk=account_id, company_id=company_id).exists()
    ):
        raise ValidationError('A conta deve pertencer à empresa escolhida')
    config = KiwifyConfig.get()
    secret = (token or '').strip()
    if secret:
        config.token = secret
    for field_name, value in (
        ('user_id', user_id), ('company_id', company_id), ('account_id', account_id),
        ('revenue_subgroup_id', revenue_subgroup_id), ('fee_subgroup_id', fee_subgroup_id),
        ('fee_contact_id', fee_contact_id), ('product_id', product_id), ('plan_id', plan_id),
    ):
        setattr(config, field_name, value)
    config.save()
    return config


def _user(config: KiwifyConfig) -> User:
    user = config.user
    if user is None or not user.is_active:
        raise ValidationError('Integração Kiwify sem usuário ativo')
    return user


def _required(config: KiwifyConfig, *fields: str) -> None:
    labels = {
        'company': 'empresa',
        'account': 'conta',
        'revenue_subgroup': 'subgrupo de receita',
        'fee_subgroup': 'subgrupo da taxa',
        'plan': 'plano',
    }
    missing = [labels[name] for name in fields if getattr(config, f'{name}_id') is None]
    if missing:
        raise ValidationError(f'Configuração da Kiwify incompleta: {", ".join(missing)}')


def _check_scope(config: KiwifyConfig, user: User) -> None:
    if config.account_id is not None and config.company_id is not None and not Account.objects.filter(
        pk=config.account_id, company_id=config.company_id,
    ).exists():
        raise ValidationError('A conta configurada não pertence à empresa configurada')
    if config.company_id is not None and not list_companies_service(user=user).filter(pk=config.company_id).exists():
        raise ValidationError('O usuário da integração Kiwify não tem acesso à empresa configurada')


def _check_order(data: OrderData) -> None:
    if not data.order_id:
        raise ValidationError('Pedido Kiwify sem order_id')
    if len(data.order_id) > 64:
        raise ValidationError('order_id da Kiwify excede 64 caracteres')


def _check_gross(data: OrderData) -> None:
    if data.gross is None or data.gross <= 0:
        raise ValidationError('Pedido Kiwify sem valor bruto (charge_amount) válido')
    if data.fee < 0:
        raise ValidationError('Valor líquido da Kiwify maior que o valor bruto')


def _contact(data: OrderData) -> tuple[Contact, list[str]]:
    values = data.customer
    document, email = values['document'], values['email']
    contact = (document and Contact.objects.filter(document=document).first()) \
        or (email and Contact.objects.filter(email__iexact=email).first()) \
        or Contact()
    contact.kind = ContactKind.CUSTOMER
    for field_name, value in values.items():
        if value and not getattr(contact, field_name):
            setattr(contact, field_name, value)
    if not contact.name:
        raise ValidationError('Pedido Kiwify sem nome do cliente')
    contact.save()
    missing = [label for field_name, label in CUSTOMER_REQUIRED if not getattr(contact, field_name)]
    warnings = [f'Cliente com dados incompletos: {", ".join(missing)}'] if missing else []
    return contact, warnings


def _reference(prefix: str, data: OrderData) -> str:
    return f'{prefix} {data.order_ref}'[:120]


def _link_sale(tx: Transaction, sale: Sale, part: str = '') -> None:
    tx.sale, tx.sale_part = sale, part
    tx.save(update_fields=['sale', 'sale_part', 'updated_at'])


def _import_approved(data: OrderData, config: KiwifyConfig) -> tuple[Sale, list[str]]:
    _check_gross(data)
    _required(config, 'company', 'account', 'revenue_subgroup', 'plan')
    if data.fee > 0:
        _required(config, 'fee_subgroup')
    user = _user(config)
    _check_scope(config, user)
    day = data.approved_date or timezone.localdate()
    warnings = ['Data de aprovação inválida: usada a data de hoje'] if data.invalid_approved_date else []
    with transaction.atomic(), pghistory.context(user=user.pk, source=SOURCE):
        contact, contact_warnings = _contact(data)
        warnings += contact_warnings
        sale = create_sale_service(
            user=user, company_id=config.company_id, date=day, amount=data.gross,
            contact_id=contact.pk, product_id=config.product_id, plan_id=config.plan_id,
            payment_method=data.payment_method, installments_count=data.installments,
            notes=f'Kiwify: pedido {data.order_ref}', kiwify_order_id=data.order_id,
            invoice_mode=InvoiceMode.PRODUCT, notify_form=False,
        )
        inflow = create_transaction_service(
            user=user, company_id=config.company_id, subgroup_id=config.revenue_subgroup_id,
            account_id=config.account_id, contact_id=contact.pk, date=day, amount=data.gross,
            type=TransactionType.INFLOW, status=TransactionStatus.REALIZED, reference=_reference('Kiwify', data),
        )
        _link_sale(inflow, sale, SalePart.INSTALLMENT)
        transaction.on_commit(lambda: bling.issue_on_realized([inflow.pk]))
        if not config.plan.nfe_skus:
            warnings.append('Plano sem itens de NF-e: nota de produto não emitida')
        if data.fee > 0:
            create_transaction_service(
                user=user, company_id=config.company_id, subgroup_id=config.fee_subgroup_id,
                account_id=config.account_id, contact_id=config.fee_contact_id, date=day, amount=data.fee,
                type=TransactionType.OUTFLOW, status=TransactionStatus.REALIZED,
                reference=_reference('Taxa Kiwify', data),
            )
    return sale, warnings


def _reverse(data: OrderData, sale: Sale, config: KiwifyConfig, *, chargeback: bool) -> tuple[Sale, bool, list[str]]:
    _check_gross(data)
    with transaction.atomic(), pghistory.context(user=config.user.pk if config.user_id else None, source=SOURCE):
        sale = Sale.objects.select_for_update().get(pk=sale.pk)
        if sale.status == SaleStatus.CANCELED:
            return sale, False, []
        _required(config, 'company', 'account', 'revenue_subgroup')
        user = _user(config)
        _check_scope(config, user)
        if sale.company_id != config.company_id:
            raise ValidationError('A empresa configurada na Kiwify difere da empresa da venda')
        prefix = 'Chargeback Kiwify' if chargeback else 'Estorno Kiwify'
        with pghistory.context(user=user.pk, source=SOURCE):
            reversal = create_transaction_service(
                user=user, company_id=config.company_id, subgroup_id=config.revenue_subgroup_id,
                account_id=config.account_id, contact_id=sale.contact_id, date=timezone.localdate(), amount=data.gross,
                type=TransactionType.OUTFLOW, status=TransactionStatus.REALIZED, reference=_reference(prefix, data),
            )
            _link_sale(reversal, sale)
            sale.status = SaleStatus.CANCELED
            sale.save(update_fields=['status', 'updated_at'])
        warnings = ['Confira se a Kiwify devolveu a taxa']
        if sale.receivables.filter(type=TransactionType.INFLOW, invoices__kind=InvoiceKind.PRODUCT,
                                   invoices__done=True).exists():
            warnings.append('NF-e de produto emitida: cancele ou faça a devolução no Bling')
    return sale, True, warnings


# Processing


def receive_event_service(*, payload: dict, payload_error: str | None = None) -> WebhookEvent:
    event = WebhookEvent.objects.create(
        source=SOURCE,
        key=_text(_first(payload, 'order_id', 'id'), 40),
        payload=payload,
    )
    if payload_error:
        event.status, event.message, event.processed_at = EventStatus.ERROR, payload_error, timezone.now()
        event.save()
        return event
    return process_event_service(event=event)


def reject_event_service(*, reason: str, body: bytes, query_keys: list[str]) -> WebhookEvent:
    """Logs a delivery that failed authentication so it can be diagnosed; it is never processed."""
    try:
        content = json.loads(body or b'{}')
    except ValueError:
        content = body[:5000].decode(errors='replace')
    return WebhookEvent.objects.create(
        source=SOURCE, key=REJECTED_KEY, status=EventStatus.ERROR, message=reason, processed_at=timezone.now(),
        payload={'rejected': reason, 'query_keys': query_keys, 'body': content},
    )


def process_event_service(*, event: WebhookEvent) -> WebhookEvent:
    """Never raises for a delivery: Kiwify gets 200 and the outcome remains available for reprocessing."""
    if event.key == REJECTED_KEY and 'rejected' in event.payload:
        raise ValidationError('Requisição recusada pela assinatura não pode ser reprocessada; reenvie pela Kiwify')
    try:
        data = parse_order(event.payload)
        if data.kind == 'ignored':
            event.status, event.sale = EventStatus.IGNORED, None
            event.message = f'Evento ignorado: {data.event_type or data.status or "não informado"}'
        else:
            _check_order(data)
            sale = Sale.objects.filter(kiwify_order_id=data.order_id).first()
            config = KiwifyConfig.get()
            if data.kind == 'approved':
                if sale:
                    event.status, event.sale, event.message = EventStatus.IGNORED, sale, 'Pedido já importado'
                else:
                    event.sale, warnings = _import_approved(data, config)
                    event.status, event.message = EventStatus.PROCESSED, '\n'.join(warnings)
            else:
                if sale is None:
                    event.status, event.sale = EventStatus.IGNORED, None
                    event.message = f'Venda não encontrada para o pedido {data.order_ref}'
                else:
                    event.sale, processed, warnings = _reverse(data, sale, config, chargeback=data.kind == 'chargeback')
                    event.status = EventStatus.PROCESSED if processed else EventStatus.IGNORED
                    event.message = '\n'.join(warnings) if processed else 'Pedido já estornado ou cancelado'
    except (ValidationError, ObjectDoesNotExist) as e:
        event.status, event.message = EventStatus.ERROR, '; '.join(getattr(e, 'messages', None) or [str(e)])
    except IntegrityError:
        event.status, event.message = EventStatus.ERROR, 'Não foi possível gravar o pedido Kiwify: registro duplicado ou inválido'
    except Exception:
        logger.exception('Unexpected Kiwify event processing failure: %s', event.pk)
        event.status, event.message = EventStatus.ERROR, 'Erro inesperado ao processar o pedido Kiwify'
    event.processed_at = timezone.now()
    event.save()
    return event
