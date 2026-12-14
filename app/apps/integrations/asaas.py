"""Asaas: charges for a sale's receivables and, once paid (webhook), settlement + NFS-e.

Port of the team's local tool: one key per company (its CNPJ checked against the account), customer by
CPF/CNPJ with Asaas notifications off, BOLETO (boleto + Pix) with fine/interest, NFS-e of a % of each
paid charge. Every create is deduplicated (externalReference / invoice per payment) so retries are safe.
"""

import datetime as dt
import hmac
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal

import pghistory
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from apps.attachments.models import Attachment
from apps.attachments.services import MAX_SIZE
from apps.companies.models import Company
from apps.finance.models import Account, Contact, ContactKind, Invoice, InvoiceKind, Transaction, TransactionStatus, TransactionType
from apps.finance.services import check_customer, check_invoice_issue_realized
from apps.integrations.models import AsaasConfig, EventStatus, WebhookEvent
from apps.sales.models import InvoiceMode, Sale
from apps.users.models import User

BASE_URL = {True: 'https://api-sandbox.asaas.com/v3', False: 'https://api.asaas.com/v3'}
PAID = {'PAYMENT_RECEIVED', 'PAYMENT_CONFIRMED'}
PAID_CHARGE_STATUSES = {'RECEIVED', 'CONFIRMED', 'RECEIVED_IN_CASH'}
DEAD_NFSE = {'ERROR', 'CANCELED', 'PROCESSING_CANCELLATION'}
CENT = Decimal('0.01')


# HTTP

def request(config: AsaasConfig, method: str, path: str, body: dict | None = None, **query) -> dict:
    url = BASE_URL[config.sandbox] + path + (f'?{urllib.parse.urlencode(query)}' if query else '')
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None, headers={
        'access_token': config.api_key, 'Content-Type': 'application/json', 'User-Agent': 'gestao-empresarial',
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            errors = json.loads(e.read()).get('errors') or []
        except ValueError:
            errors = []
        raise ValidationError('Asaas: ' + ('; '.join(x.get('description', '') for x in errors) or f'HTTP {e.code}'))
    except (urllib.error.URLError, TimeoutError) as e:
        raise ValidationError(f'Asaas indisponível: {getattr(e, "reason", e)}')


def _config(company_id: int) -> AsaasConfig:
    config = AsaasConfig.objects.filter(company_id=company_id).exclude(api_key='').first()
    if config is None:
        raise ValidationError('Empresa sem integração com o Asaas')
    return config


# Settings

def save_config_service(*, company_id: int, api_key: str | None = None, account_id: int | None = None, **fields) -> AsaasConfig:
    company = Company.objects.get(pk=company_id)
    config = AsaasConfig.objects.filter(company=company).first() \
        or AsaasConfig(company=company, webhook_token=secrets.token_urlsafe(32))
    if account_id is not None and not Account.objects.filter(pk=account_id, company=company).exists():
        raise ValidationError('Conta de outra empresa')
    config.account_id = account_id  # type:ignore
    for field, value in fields.items():
        setattr(config, field, value.strip() if isinstance(value, str) else value)
    try:
        config.description_template.format(percent='', reference='', description='', contract_date='')
    except (KeyError, IndexError, ValueError):
        raise ValidationError('Modelo da descrição: use só {percent}, {reference}, {description} e {contract_date}')
    if api_key:
        config.api_key = api_key.strip()
    if config.api_key:  # the key must be the company's own account
        document = re.sub(r'\D', '', request(config, 'GET', '/myAccount/commercialInfo').get('cpfCnpj') or '')
        if document != company.cnpj:
            raise ValidationError(f'A chave é da conta {document or "?"}, não do CNPJ da empresa')
    config.save()
    return config


# Charges

def _customer_body(c: Contact | None) -> dict:
    if c is None:
        raise ValidationError('Venda sem cliente')
    if c.kind != ContactKind.CUSTOMER:
        raise ValidationError(f'"{c.name}" está cadastrado como fornecedor: mude para cliente e complete o cadastro')
    check_customer(c)  # everything the NFS-e needs
    return {
        'name': c.company_name or c.name, 'cpfCnpj': c.document, 'email': c.email,  # type:ignore
        'mobilePhone': re.sub(r'\D', '', c.phone)[-11:] or None, 'postalCode': c.postal_code,  # type:ignore
        'addressNumber': c.address_number, 'complement': c.address_complement or None,  # type:ignore
        'province': c.address_district or None, 'notificationDisabled': True,  # type:ignore
    }


def _customer(config: AsaasConfig, contact: Contact | None) -> str:
    """Found by CPF/CNPJ (then updated with the system's data) or created."""
    body = _customer_body(contact)
    found = [x for x in request(config, 'GET', '/customers', cpfCnpj=body['cpfCnpj'])['data'] if not x.get('deleted')]
    if found:
        return request(config, 'POST', f'/customers/{found[0]["id"]}', body)['id']
    return request(config, 'POST', '/customers', body)['id']


def _label(tx: Transaction) -> str:
    if tx.reference:
        return tx.reference
    if tx.series_id:  # type:ignore
        return f'parcela {tx.series_index}/{tx.series.count}'  # type:ignore
    return 'parcela única'


def create_charges_service(*, user: User, sale_id: int) -> int:
    """One charge per planned receivable still without one (each its own due date and value)."""
    from apps.sales.services import get_sale_service

    sale = get_sale_service(user=user, sale_id=sale_id)
    config = _config(sale.company_id)  # type:ignore
    # past due ones are skipped (Asaas refuses past due dates; the dunning charges them): they used to abort them all
    pending = list(sale.receivables.filter(type=TransactionType.INFLOW, status=TransactionStatus.PLANNED, asaas_id='',
                                           date__gte=timezone.localdate()).select_related('series').order_by('date', 'id'))
    if not pending:
        raise ValidationError('Nenhuma parcela a vencer sem cobrança')
    customer = _customer(config, sale.contact)
    with pghistory.context(user=user.pk, source='asaas'):
        for tx in pending:  # saved one by one: a failure halfway keeps what Asaas already has
            _charge(config, customer, tx, sale, tx.date)
    return len(pending)


def _charge(config: AsaasConfig, customer: str, tx: Transaction, sale: Sale | None, due: dt.date) -> str:
    """Charge of the receivable (the one already on Asaas, by externalReference, or a new one), stored on it."""
    ref = f'tx-{tx.pk}'
    product = sale.product.name if sale and sale.product else 'Prestação de serviços'  # type:ignore
    found = request(config, 'GET', '/payments', externalReference=ref)['data']
    payment = found[0] if found else _outside_charge(config, customer, tx, ref, due) or request(config, 'POST', '/payments', {
        'customer': customer, 'billingType': 'BOLETO', 'value': float(tx.amount),
        'dueDate': due.isoformat(), 'description': f'{product} – {_label(tx)}'[:500],
        'externalReference': ref,
        'fine': {'value': float(config.fine_percent), 'type': 'PERCENTAGE'},
        'interest': {'value': float(config.interest_percent)},
    })
    tx.asaas_id, tx.asaas_url = payment['id'], payment.get('invoiceUrl') or ''
    Transaction.objects.filter(pk=tx.pk).update(asaas_id=tx.asaas_id, asaas_url=tx.asaas_url)
    return tx.asaas_url


def _outside_charge(config: AsaasConfig, customer: str, tx: Transaction, ref: str, due: dt.date) -> dict | None:
    """Open charge of this installment made straight on Asaas (an installment plan there, no externalReference):
    same customer and value, due within 10 days of the installment, not linked to another one, the nearest single
    match. It gets linked (externalReference) and, when overdue, moved to `due`, instead of a second charge."""
    linked = set(Transaction.objects.exclude(asaas_id='').values_list('asaas_id', flat=True))
    near = sorted((abs((dt.date.fromisoformat(p['dueDate']) - tx.date).days), p['id'], p)
                  for p in request(config, 'GET', '/payments', customer=customer, limit=100)['data']
                  if p.get('status') in {'PENDING', 'OVERDUE'} and not p.get('externalReference') and p['id'] not in linked
                  and Decimal(str(p['value'])) == tx.amount)
    near = [n for n in near if n[0] <= 10]
    if not near or (len(near) > 1 and near[0][0] == near[1][0]):  # none, or two equally close: create a new one
        return None
    payment = near[0][2]
    payment_due = dt.date.fromisoformat(payment['dueDate'])
    if payment['status'] == 'OVERDUE':
        payment_due = max(due, timezone.localdate())
    return {**payment, **_update_payment(
        config, payment, payment_due, Decimal(str(payment['value'])), externalReference=ref,
    )}


def _update_payment(config: AsaasConfig, payment: dict, due: dt.date, value: Decimal, **fields) -> dict:
    return request(config, 'PUT', f'/payments/{payment["id"]}', {
        'billingType': payment['billingType'], 'value': float(value), 'dueDate': due.isoformat(), **fields,
    })


def should_charge_sale(sale: Sale) -> bool:
    """Whether this sale uses Asaas and has both receivables and a configured company account."""
    return 'ASAAS' in sale.payment_method.upper() and sale.receivables.exists() \
        and AsaasConfig.objects.filter(company_id=sale.company_id).exclude(api_key='').exists()


def charge_sale_warnings(*, user: User, sale: Sale) -> list[str]:
    """After the receivables are committed: ASAAS sales of a company with a key get their charges. Never raises:
    what failed comes back as warnings (a charge must not point to rolled-back receivables, nor undo the sale)."""
    if not should_charge_sale(sale):
        return []
    warnings = []
    try:
        create_charges_service(user=user, sale_id=sale.pk)
    except ValidationError as e:
        warnings.append(f'Cobranças no Asaas não geradas: {"; ".join(e.messages)}')
    late = sale.receivables.filter(status=TransactionStatus.PLANNED, asaas_id='').count()
    if late:
        warnings.append(f'{late} parcela(s) vencida(s) sem cobrança no Asaas')
    return warnings


def ensure_charge(tx: Transaction, due: dt.date) -> str:
    """Link of the receivable's charge, created on Asaas (due on `due`: past dates are refused there) when it has
    none. Company without Asaas: ''. Customer data missing or Asaas refusing: ValidationError."""
    if tx.asaas_id:
        return charge_url(tx)
    try:
        config = _config(tx.company_id)  # type:ignore
    except ValidationError:  # company without Asaas
        return ''
    with pghistory.context(source='asaas'):
        return _charge(config, _customer(config, tx.contact), tx, tx.sale, due)


def charge_url(tx: Transaction) -> str:
    """Link of the charge for the customer; charges made before the link was stored are looked up once."""
    if tx.asaas_id and not tx.asaas_url:
        try:
            tx.asaas_url = request(_config(tx.company_id), 'GET', f'/payments/{tx.asaas_id}').get('invoiceUrl') or ''  # type:ignore
        except ValidationError:  # Asaas down: the message goes without the link this time
            return ''
        Transaction.objects.filter(pk=tx.pk).update(asaas_url=tx.asaas_url)
    return tx.asaas_url


def receive_in_cash(tx: Transaction) -> None:
    """Settled in the system (Pix to the account, cash...): its open Asaas charge is marked received too,
    so the customer is not charged again. Already paid / deleted on Asaas: nothing to do."""
    if not tx.asaas_id:
        return
    config = _config(tx.company_id)  # type:ignore
    payment = request(config, 'GET', f'/payments/{tx.asaas_id}')
    if payment.get('deleted') or payment.get('status') in PAID_CHARGE_STATUSES:
        return
    request(config, 'POST', f'/payments/{tx.asaas_id}/receiveInCash',
            {'paymentDate': tx.date.isoformat(), 'value': float(tx.amount), 'notifyCustomer': False})


def check_charge_not_paid(tx: Transaction) -> None:
    """Preflight a destructive action: a charge settled on Asaas must be settled locally first."""
    if not tx.asaas_id:
        return
    payment = request(_config(tx.company_id), 'GET', f'/payments/{tx.asaas_id}')  # type:ignore
    if payment.get('status') in PAID_CHARGE_STATUSES:
        raise ValidationError(
            f'A cobrança da parcela #{tx.pk} consta como paga no Asaas. '
            'Aguarde a baixa automática ou registre o pagamento da parcela antes de refazer as parcelas'
        )


def sync_charge(tx: Transaction, deleted: bool = False) -> None:
    """Due date / value edited, or receivable deleted, in the system: same on Asaas (only open charges)."""
    if not tx.asaas_id or tx.status != TransactionStatus.PLANNED:
        return
    config = _config(tx.company_id)  # type:ignore
    if deleted:
        request(config, 'DELETE', f'/payments/{tx.asaas_id}')
    else:
        due = max(tx.date, timezone.localdate())  # late installment: Asaas refuses past due dates
        payment = request(config, 'GET', f'/payments/{tx.asaas_id}')
        _update_payment(config, payment, due, tx.amount)


def move_charge(tx: Transaction, due: dt.date) -> str:
    """Late installment given more time: only its charge (created when missing) moves to `due`; the installment
    keeps its real due date. Company without Asaas: ''."""
    url = ensure_charge(tx, due)
    if tx.asaas_id:
        config = _config(tx.company_id)  # type:ignore
        payment = request(config, 'GET', f'/payments/{tx.asaas_id}')
        _update_payment(config, payment, due, tx.amount)
    return url


# Webhook

def authenticate(token: str | None) -> bool:
    if not token:
        return False
    config = AsaasConfig.objects.filter(webhook_token=token).first()
    return config is not None and hmac.compare_digest(token, config.webhook_token)


def receive_event_service(*, payload: dict) -> WebhookEvent:
    item = payload.get('payment') or payload.get('invoice') or {}
    event = WebhookEvent.objects.create(source='asaas', payload=payload, key=str(item.get('id', ''))[:40])
    return process_event_service(event=event)


def process_event_service(*, event: WebhookEvent) -> WebhookEvent:
    """Never raises (Asaas pauses the queue after failures): the outcome goes to the event."""
    payload = event.payload
    try:
        if payload.get('event') in PAID:
            event.status, event.message = _paid(payload['payment'])
        elif payload.get('event') == 'PAYMENT_UPDATED':
            event.status, event.message = _updated(payload['payment'])
        elif str(payload.get('event', '')).startswith('INVOICE_'):
            event.status, event.message = _invoice_update(payload['invoice'])
        else:
            event.status, event.message = EventStatus.IGNORED, payload.get('event', '')
        payment_id = (payload.get('payment') or {}).get('id') or (payload.get('invoice') or {}).get('payment')
        tx = Transaction.objects.filter(asaas_id=payment_id).first() if payment_id else None
        event.sale_id = tx.sale_id if tx else None  # type:ignore
    except ValidationError as e:
        event.status, event.message = EventStatus.ERROR, '; '.join(e.messages)
    except (KeyError, TypeError) as e:
        event.status, event.message = EventStatus.ERROR, f'Payload inesperado: {e}'
    event.processed_at = timezone.now()
    event.save()
    return event


def _paid(p: dict) -> tuple[str, str]:
    tx = Transaction.objects.select_related('company', 'contact', 'series', 'sale__product').filter(asaas_id=p['id']).first()
    if tx is None:  # charge made on Asaas: settled here only when its installment is certain
        from apps.integrations.asaas_reconcile import auto_settle
        settled = auto_settle(p)
        if settled is None:
            return EventStatus.IGNORED, 'Cobrança fora do sistema (fica para a conciliação)'
        return EventStatus.PROCESSED, f'Cobrança fora do sistema: parcela #{settled.pk} baixada pela conciliação automática'
    config = _config(tx.company_id)  # type:ignore
    with pghistory.context(source='asaas'):
        if tx.status == TransactionStatus.PLANNED:  # settled even if the NFS-e below fails (reprocess retries it)
            tx.status = TransactionStatus.REALIZED
            tx.date = dt.date.fromisoformat(p.get('clientPaymentDate') or p.get('paymentDate') or timezone.localdate().isoformat())
            tx.account_id = tx.account_id or config.account_id  # type:ignore
            tx.flex_due = None
            tx.save(update_fields=['status', 'date', 'account', 'flex_due', 'updated_at'])
            from apps.dunning.services import sync_cards_service
            transaction.on_commit(sync_cards_service)  # paid: the dunning card closes now, not on the next board load
        try:
            message = 'Parcela baixada; ' + _issue_invoices(config, tx, p)
        except ValidationError as e:  # the event shows the error; the NFs keep it too (Reprocess retries them)
            record_issue_failure(tx, '; '.join(e.messages))
            raise
    return EventStatus.PROCESSED, message


def _issue_invoices(config: AsaasConfig, tx: Transaction, p: dict | None) -> str:
    """The NFs of a settled receivable: NFS-e (Asaas) for the service share and product NF-e (Bling) for the rest,
    or just one of them by the sale's invoice mode. `p`: its Asaas charge, None when paid outside Asaas."""
    if product_only(tx):
        product = Invoice.objects.get_or_create(transaction=tx, kind=InvoiceKind.PRODUCT)[0]
        from apps.integrations import bling
        bling.issue_on_payment(product)
        message = 'NF-e de produto solicitada'
    else:
        invoice = Invoice.objects.filter(transaction=tx, kind=InvoiceKind.SERVICE).first()
        if invoice and (invoice.asaas_id or invoice.done):
            share_only, message = None, 'NFS-e já existia'  # its product NF-e was decided then
        else:  # before the product NF-e: an NFS-e Asaas already issued for the whole value leaves no room for it
            share_only, message = request_nfse(config, tx, p), 'NFS-e solicitada'
        # Asaas only issues NFS-e; the product NF-e (other half) goes to Bling when the company uses it, else stays pending
        if not service_only(tx):
            if share_only is not False:  # a redelivery only retries a product NF-e already there
                product = Invoice.objects.get_or_create(transaction=tx, kind=InvoiceKind.PRODUCT)[0] if share_only \
                    else Invoice.objects.filter(transaction=tx, kind=InvoiceKind.PRODUCT).first()
                if product:
                    from apps.integrations import bling
                    bling.issue_on_payment(product)
            else:
                Invoice.objects.filter(transaction=tx, kind=InvoiceKind.PRODUCT, done=False, bling_id='').delete()
                message += '; NFS-e de 100% já emitida pelo Asaas: sem NF de produto'
    return message


def issue_after_settle(tx: Transaction, p: dict | None) -> str:
    """Settled outside the payment webhook (reconciliation, by hand): the same NFs as a paid charge. Never raises:
    '' when requested, else the reason, kept on the NF until it goes through. Company without Asaas: product NF-e only."""
    config = AsaasConfig.objects.filter(company_id=tx.company_id).exclude(api_key='').first()
    if config is None:
        from apps.integrations import bling
        bling.issue_on_realized([tx.pk])
        return ''
    try:
        _issue_invoices(config, tx, p)
        return ''
    except ValidationError as e:
        reason = '; '.join(e.messages)
    except (KeyError, TypeError) as e:  # odd API answer
        reason = f'resposta inesperada do Asaas: {e}'
    record_issue_failure(tx, reason)
    return reason


def record_issue_failure(tx: Transaction, reason: str) -> None:
    """Keeps why the receivable's NFs did not go out on each NF it needs: a service + product sale gets its product
    NF-e too, even when the failure came before it (e.g. customer data missing at the NFS-e), so a retry sees both."""
    kinds = [InvoiceKind.PRODUCT] if product_only(tx) else [InvoiceKind.SERVICE]
    if tx.sale_id and not product_only(tx) and not service_only(tx):  # type:ignore
        kinds.append(InvoiceKind.PRODUCT)
    for kind in kinds:
        invoice, _ = Invoice.objects.get_or_create(transaction=tx, kind=kind)
        if not invoice.done and not invoice.bling_id and not (kind == InvoiceKind.SERVICE and invoice.asaas_id):
            invoice.error = reason[:1000]
            invoice.save(update_fields=['error', 'updated_at'])


def issue_on_realized(transaction_ids: list[int]) -> None:
    """Sale receivables settled by hand (Pix to the account, cash...): their NFs, as for a paid charge. The webhook
    that follows receive_in_cash (PAYMENT_RECEIVED_IN_CASH) issues nothing, so it is done here, linked to the charge."""
    txs = Transaction.objects.select_related('company', 'contact', 'series', 'sale__product', 'sale__plan').filter(
        pk__in=transaction_ids, type=TransactionType.INFLOW, status=TransactionStatus.REALIZED, sale__isnull=False)
    for tx in txs:
        p = None
        if tx.asaas_id:
            config = AsaasConfig.objects.filter(company_id=tx.company_id).exclude(api_key='').first()
            try:
                p = request(config, 'GET', f'/payments/{tx.asaas_id}') if config else None
            except ValidationError as e:  # never a standalone NFS-e for a charge: it could duplicate the charge's one
                record_issue_failure(tx, '; '.join(e.messages))
                continue
        issue_after_settle(tx, p)


def request_nfse(config: AsaasConfig, tx: Transaction, p: dict | None) -> bool:
    """Asks Asaas for the receivable's NFS-e, linked to its charge `p` or, paid outside Asaas (Pix, cash), standalone
    for the customer. Deduplicated on Asaas (per payment / externalReference), so a retry never issues twice; the
    Asaas id goes to the invoice, done/number come back by webhook (_invoice_update). One in ERROR was never
    authorized: it is cancelled on Asaas and a new one is requested.
    A charge made on Asaas may carry its own NFS-e for the whole value (installment plan with automatic NF): still
    SCHEDULED it is cancelled and ours (the share) requested; already issued it stays, and False comes back: the
    installment is fully invoiced, a product NF-e on top would pay the taxes twice."""
    if product_only(tx):
        raise ValidationError('Venda com nota só de produto não emite NFS-e')
    check_invoice_issue_realized(transaction_id=tx.pk)
    origin = {'payment': p['id']} if p else {'externalReference': f'nfse-tx-{tx.pk}'}
    value = Decimal(str(p['value'])) if p else tx.amount
    over = lambda i: Decimal(str(i.get('value') or 0)) > _share_value(tx, config, value) + CENT  # noqa: E731
    found = request(config, 'GET', '/invoices', **origin)['data']
    for i in found:
        if i.get('status') == 'ERROR' or (i.get('status') == 'SCHEDULED' and over(i)):
            request(config, 'POST', f'/invoices/{i["id"]}/cancel')
            i['status'] = 'CANCELED'
    # ponytail: any other status is reused (SCHEDULED, SYNCHRONIZED, AUTHORIZED...): an unknown one never issues twice
    found = [i for i in found if i.get('status') not in DEAD_NFSE]
    if found:
        data = found[0]
    else:
        if p is None:
            origin['customer'] = _customer(config, tx.contact)
        elif p.get('customer'):  # customer data fixed in the system since the charge: Reprocess picks it up
            request(config, 'POST', f'/customers/{p["customer"]}', _customer_body(tx.contact))
        data = request(config, 'POST', '/invoices', _invoice_body(config, tx, value, origin))
    Invoice.objects.update_or_create(transaction=tx, kind=InvoiceKind.SERVICE, defaults={'asaas_id': data['id'], 'error': ''})
    return not (found and over(data))


def _updated(p: dict) -> tuple[str, str]:
    """Due date / value changed on Asaas: same on the open receivable. A late installment keeps its real due date:
    there Asaas's due date is only the payment link's deadline (moved to today by sync_charge / _outside_charge),
    and copying it would take the installment out of the dunning."""
    tx = Transaction.objects.filter(asaas_id=p['id'], status=TransactionStatus.PLANNED).first()
    if tx is None:
        return EventStatus.IGNORED, 'Cobrança fora do sistema ou já baixada'
    date, amount = dt.date.fromisoformat(p['dueDate']), Decimal(str(p['value']))
    today = timezone.localdate()
    if tx.date < today <= date:
        flex_changed = tx.flex_due != date
        tx.flex_due = date
        date = tx.date
        if tx.amount == amount:
            if flex_changed:
                with pghistory.context(source='asaas'):
                    tx.save(update_fields=['flex_due', 'updated_at'])
            return EventStatus.IGNORED, 'Prazo da cobrança adiado; vencimento original mantido'
    if (tx.date, tx.amount) == (date, amount):
        if tx.flex_due is not None:
            tx.flex_due = None
            with pghistory.context(source='asaas'):
                tx.save(update_fields=['flex_due', 'updated_at'])
            return EventStatus.PROCESSED, 'Vencimento original restaurado'
        return EventStatus.IGNORED, 'Sem mudança'
    if date != tx.date:
        tx.flex_due = None
    tx.date, tx.amount = date, amount
    with pghistory.context(source='asaas'):
        tx.save(update_fields=['date', 'amount', 'flex_due', 'updated_at'])
    return EventStatus.PROCESSED, f'Vencimento {date:%d/%m/%Y}, valor {amount}'


def product_only(tx: Transaction) -> bool:
    """Product-only contracts: one NF-e covers the whole installment, no NFS-e."""
    return tx.sale is not None and tx.sale.invoice_mode == InvoiceMode.PRODUCT  # type:ignore


def service_only(tx: Transaction) -> bool:
    """Older contracts: the NFS-e covers the whole installment, no product NF-e."""
    return tx.sale is not None and tx.sale.invoice_mode == InvoiceMode.SERVICE  # type:ignore


def check_service_name(config: AsaasConfig) -> None:
    if not config.service_name:  # Asaas requires the name even with the id
        raise ValidationError('Nome do serviço municipal da NFS-e não configurado (Integrações)')


def _share_value(tx: Transaction, config: AsaasConfig, value: Decimal) -> Decimal:
    """The NFS-e's part of a payment: the configured share (the rest is the product NF-e), or all of it."""
    share = Decimal('100') if service_only(tx) else config.invoice_percent
    return (value * share / 100).quantize(CENT)


def _invoice_body(config: AsaasConfig, tx: Transaction, value: Decimal, origin: dict) -> dict:
    """origin: {'payment': id} or, standalone, {'customer': id, 'externalReference': ref}."""
    sale = tx.sale
    check_service_name(config)
    share = Decimal('100') if service_only(tx) else config.invoice_percent
    percent = share.normalize()
    description = config.description_template.format(
        percent=f'{percent:f}'.replace('.', ','), reference=_label(tx).lower(),
        description=(sale.product.name if sale and sale.product else 'prestação de serviços'),  # type:ignore
        contract_date=(sale.date if sale else tx.date).strftime('%d/%m/%Y'),
    )
    body = {
        **origin, 'serviceDescription': description, 'observations': '',
        'value': float(_share_value(tx, config, value)),
        'deductions': 0, 'effectiveDate': timezone.localdate().isoformat(),
        'municipalServiceName': config.service_name,
        'taxes': {'retainIss': False, 'iss': float(config.iss_rate), 'cofins': 0, 'csll': 0, 'inss': 0, 'ir': 0, 'pis': 0},
    }
    if config.service_id:  # national service code (Portal Nacional has no municipal service list: the id is refused)
        code = config.service_id.strip()
        body['municipalServiceCode'] = '.'.join((code[:2], code[2:4], code[4:])) if re.fullmatch(r'\d{6}', code) else code
    return body


def attach_files(invoice: Invoice, files: list[tuple[str, str, str]], domain: str) -> list[str]:
    """(url, ext, mime) as the invoice's attachments, only from `domain` (the URLs come from payloads)."""
    have, errors = {a.mime_type for a in invoice.attachments.all()}, []
    for url, ext, mime in files:
        if mime in have:  # Reprocess / redelivery
            continue
        url = url or ''
        host = urllib.parse.urlparse(url).hostname or ''
        if not (url.startswith('https://') and (host == domain or host.endswith('.' + domain))):
            continue
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'gestao-empresarial'})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read(MAX_SIZE + 1)
        except (urllib.error.URLError, TimeoutError) as e:
            errors.append(f'{ext}: {getattr(e, "reason", e)}')
            continue
        if not data or len(data) > MAX_SIZE:
            errors.append(f'{ext}: tamanho inválido')
            continue
        name = f'{"NFS-e" if invoice.kind == InvoiceKind.SERVICE else "NF-e"} {invoice.number or invoice.pk}.{ext}'
        Attachment.objects.create(content_type=ContentType.objects.get_for_model(Invoice), object_id=invoice.pk,
                                  file=ContentFile(data, name=name), name=name, mime_type=mime, size=len(data))
    return errors


def _invoice_update(i: dict) -> tuple[str, str]:
    invoice = Invoice.objects.filter(asaas_id=i['id']).first()
    if invoice is None:
        return EventStatus.IGNORED, 'NFS-e fora do sistema'
    status = i.get('status', '')
    with pghistory.context(source='asaas'):
        if status == 'AUTHORIZED':
            invoice.done, invoice.number, invoice.error = True, str(i.get('number') or ''), ''
            invoice.issue_date = dt.date.fromisoformat(i.get('effectiveDate') or timezone.localdate().isoformat())
            invoice.save()
            errors = attach_files(invoice, [(i.get('pdfUrl'), 'pdf', 'application/pdf'),
                                            (i.get('xmlUrl'), 'xml', 'application/xml')], 'asaas.com')
            if errors:  # NF already marked issued; Reprocess retries the download
                return EventStatus.ERROR, 'NFS-e emitida, arquivo não baixado: ' + '; '.join(errors)
        elif status in ('ERROR', 'CANCELED'):  # pending again, unlinked: issuing again requests a new NFS-e
            invoice.done, invoice.issue_date, invoice.asaas_id = False, None, ''
            invoice.error = i.get('statusDescription') or status
        invoice.save()
    return EventStatus.PROCESSED, f'NFS-e {status}'
