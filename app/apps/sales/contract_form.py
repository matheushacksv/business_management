"""Customer form of the contract: a public link where the customer fills in the company and partners (checked against
the Receita), WhatsApp delivery of the link, the review notice to the group and the signing links."""

import datetime as dt
import itertools
import logging
import re

import pghistory
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.finance.models import Contact, ContactPartner, SalePart, TransactionStatus, TransactionType
from apps.finance.services import normalize_state_registration, update_transaction_service
from apps.integrations import lookups, openwa
from apps.integrations.models import PipedriveConfig, WhatsAppConfig
from apps.sales.contract import generate_contract_service
from apps.sales.models import ContractForm, ContractSignature, Sale, SignatureStatus
from apps.sales.services import _sales_for, generate_receivables_service
from apps.users.models import User

logger = logging.getLogger(__name__)

MARITAL_STATUS = ['solteiro(a)', 'casado(a)', 'divorciado(a)', 'viúvo(a)', 'em união estável']
FORM_PATH = '/c/'
DUE_DAYS = (5, 10, 15, 20, 25)  # days of the month the customer may pick for the installments


def fill(template: str, **values: str) -> str:
    """Replaces {key} placeholders (plain replace: a stray brace in the text is harmless)."""
    for key, value in values.items():
        template = template.replace('{' + key + '}', value)
    return template


TITLES = {'dr', 'dra', 'sr', 'sra', 'srta', 'prof', 'profa', 'eng'}


def first_name(name: str) -> str:
    """Greeting name: 'Dr. MATHEUS Silva' and 'M A T H E U S' -> 'Matheus'."""
    words = [w for w in re.findall(r"[^\W\d_][\w'-]*", name) if w.lower() not in TITLES]
    letters = list(itertools.takewhile(lambda w: len(w) == 1, words))  # a name typed letter by letter
    return (''.join(letters) if len(letters) > 1 else next(iter(words), '')).title()


def _base_url(base_url: str | None) -> str:
    # the automatic send has no request: the first allowed origin is the system's address
    return (base_url or (settings.CORS_ALLOWED_ORIGINS or [''])[0]).rstrip('/')


# Link access

def is_open(form: ContractForm) -> bool:
    """The link works until the contract goes out for signature (a refused or revoked one reopens it); never for a
    sale whose contract was signed outside the system."""
    if Sale.objects.filter(pk=form.sale_id, contract_signed_at__isnull=False).exists():
        return False
    return not ContractSignature.objects.filter(
        sale_id=form.sale_id, status__in=[SignatureStatus.PENDING, SignatureStatus.SIGNED]).exists()


def form_by_token(token: str) -> ContractForm:
    return ContractForm.objects.select_related('sale__contact', 'sale__company', 'sale__plan', 'created_by').get(token=token)


def awaits_installments(sale: Sale) -> bool:
    """A Pipedrive sale whose down payment may exist, but whose installments wait for the customer's due day."""
    if sale.pipedrive_id is None or not sale.installments_count or PipedriveConfig.get().subgroup_id is None:
        return False
    inflows = sale.receivables.filter(type=TransactionType.INFLOW)
    if inflows.filter(sale_part=SalePart.INSTALLMENT).exists():
        return False
    scheduled = inflows.aggregate(total=Sum('amount'))['total'] or 0
    return scheduled < sale.amount


def asks_due_day(sale: Sale) -> bool:
    """Installment sales with a planned installment left, or still awaiting them, let the customer pick the day."""
    inflows = sale.receivables.filter(type=TransactionType.INFLOW)
    reschedulable = inflows.count() > 1 and inflows.filter(
        sale_part=SalePart.INSTALLMENT, status=TransactionStatus.PLANNED).exists()
    return reschedulable or awaits_installments(sale)


def public_form_service(*, token: str) -> dict:
    """Only what the customer needs to see."""
    form = form_by_token(token)
    sale, contact = form.sale, form.sale.contact
    base = {'company_name': sale.company.name, 'plan_name': sale.plan.name if sale.plan else ''}
    if not is_open(form) or contact is None:
        return {**base, 'closed': True}
    return {
        **base, 'closed': False, 'submitted': form.submitted_at is not None,
        'due_days': list(DUE_DAYS), 'asks_due_day': asks_due_day(sale),
        'kind': 'person' if len(contact.document) == 11 else 'company',
        'name': (contact.company_name or contact.name) if len(contact.document) != 11 else contact.name,
        'document': contact.document, 'email': contact.email, 'phone': contact.phone, 'postal_code': contact.postal_code,
        'address_street': contact.address_street, 'address_number': contact.address_number,
        'address_complement': contact.address_complement, 'address_district': contact.address_district,
        'address_city': contact.address_city, 'address_state': contact.address_state,
        'state_registration': contact.state_registration, 'no_state_registration': contact.no_state_registration,
        'partners': [{'name': p.name, 'cpf': p.cpf, 'nationality': p.nationality, 'marital_status': p.marital_status,
                      'address': p.address, 'email': p.email, 'phone': p.phone} for p in contact.partners.all()],
    }


# CNPJ check

def verify_company(document: str, partners: list[dict]) -> tuple[dict | None, dict[str, str], list[str]]:
    """(Receita data or None, errors by field, warnings). The Receita being down only warns."""
    if not lookups.valid_cnpj(document):
        return None, {'document': 'CNPJ inválido'}, []
    try:
        info = lookups.lookup_cnpj(document)
    except ValidationError as e:
        return None, {'document': e.messages[0]}, []
    if info is None:
        return None, {}, ['CNPJ não verificado na Receita']
    errors, warnings = {}, []
    registered = {lookups.plain(p['name']): p['cpf_digits'] for p in info['partners']}
    for index, partner in enumerate(partners):
        visible = registered.get(lookups.plain(partner['name']))
        if visible is None:
            warnings.append(f'Sócio {partner["name"]} não consta no quadro societário da Receita')
        elif len(visible) == 6 and partner['cpf'][3:9] != visible:  # masked CPF "***123456**"
            errors[f'partners.{index}.cpf'] = 'CPF não confere com o sócio na Receita'
    return info, errors, warnings


def check_cnpj_service(*, token: str, document: str) -> dict:
    form_by_token(token)
    info, errors, _ = verify_company(document, [])
    if errors:
        raise ValidationError(errors)
    return {'checked': info is not None, 'name': info['name'] if info else '', 'address': info['address'] if info else None}


# Submit

def _valid_email(email: str) -> bool:
    try:
        validate_email(email)
    except ValidationError:
        return False
    return True


def _validate(data: dict) -> tuple[dict[str, str], list[str], bool]:
    errors: dict[str, str] = {}
    company = data['kind'] == 'company'
    if not data['name'].strip():
        errors['name'] = 'Informe o nome'
    if len(data['document']) != (14 if company else 11):
        errors['document'] = 'CNPJ inválido' if company else 'CPF inválido'
    elif not company and not lookups.valid_cpf(data['document']):
        errors['document'] = 'CPF inválido'
    state_registration = normalize_state_registration(data['state_registration'])
    if company and not data['no_state_registration'] and not 2 <= len(state_registration) <= 14:
        errors['state_registration'] = 'Informe a inscrição estadual ou marque "Empresa sem Inscrição Estadual"'
    if not 10 <= len(data['phone']) <= 13:
        errors['phone'] = 'Telefone inválido'
    if not _valid_email(data['email']):
        errors['email'] = 'E-mail inválido'
    for field, label in (('postal_code', 'CEP'), ('address_street', 'rua'), ('address_number', 'número'),
                         ('address_district', 'bairro'), ('address_city', 'cidade'), ('address_state', 'UF')):
        if not data[field]:
            errors[field] = f'Informe o {label}' if field != 'address_city' else 'Informe a cidade'
    partners = data['partners']
    if company and not partners:
        errors['partners'] = 'Informe ao menos um sócio'
    for index, partner in enumerate(partners if company else []):
        if not partner['name'].strip():
            errors[f'partners.{index}.name'] = 'Informe o nome'
        if not lookups.valid_cpf(partner['cpf']):
            errors[f'partners.{index}.cpf'] = 'CPF inválido'
        if partner['marital_status'] not in MARITAL_STATUS:
            errors[f'partners.{index}.marital_status'] = 'Escolha o estado civil'
        if not _valid_email(partner['email']):
            errors[f'partners.{index}.email'] = 'E-mail inválido'
        if not 10 <= len(partner['phone']) <= 13:
            errors[f'partners.{index}.phone'] = 'Telefone inválido'
        if not partner['address'].strip():
            errors[f'partners.{index}.address'] = 'Informe o endereço'
        if not partner['nationality'].strip():
            errors[f'partners.{index}.nationality'] = 'Informe a nacionalidade'
    warnings, checked = [], False
    if company and 'document' not in errors:
        info, found, warnings = verify_company(data['document'], partners)
        errors |= found
        checked = info is not None
    return errors, warnings, checked


def _next_month(day: dt.date) -> dt.date:
    return dt.date(day.year + day.month // 12, day.month % 12 + 1, day.day)  # due days are at most 25: always valid


def _first_date_on_due_day(due_day: int, month: dt.date, inflows: list) -> dt.date:
    """The chosen day in `month`, moved whole months until strictly after today and every down payment/deposit."""
    upfront = [r.date for r in inflows if r.sale_part in (SalePart.DEPOSIT, SalePart.DOWN_PAYMENT)]
    floor = max([timezone.localdate(), *upfront])
    due = month.replace(day=due_day)
    while due <= floor:
        due = _next_month(due)
    return due


def reschedule_installments(form: ContractForm, due_day: int) -> list[str]:
    """The planned installments move to `due_day`, one month apart, the first one after today and after the sale's
    down payment/deposit. Amounts, paid ones and the down payment stay. Returns the Asaas failures: the local date
    changes anyway."""
    inflows = list(form.sale.receivables.filter(type=TransactionType.INFLOW))
    parcels = sorted((r for r in inflows if r.sale_part == SalePart.INSTALLMENT and r.status == TransactionStatus.PLANNED),
                     key=lambda r: (r.date, r.pk))
    due = _first_date_on_due_day(due_day, parcels[0].date, inflows)
    warnings = []
    for tx in parcels:
        if tx.date != due:
            try:
                update_transaction_service(user=form.created_by, transaction_id=tx.pk, date=due)
            except (ValidationError, ObjectDoesNotExist) as e:
                warnings.append(f'Vencimento no Asaas não alterado: {"; ".join(getattr(e, "messages", None) or [str(e)])}')
                tx.date = due
                tx.save(update_fields=['date', 'updated_at'])  # competence follows in save()
        due = _next_month(due)
    return warnings


def generate_installments(form: ContractForm, due_day: int) -> list[str]:
    """Create the deferred installments for the amount still unscheduled, on the customer's chosen due day."""
    sale = form.sale
    inflows = list(sale.receivables.filter(type=TransactionType.INFLOW))
    first_date = _first_date_on_due_day(due_day, timezone.localdate(), inflows)
    try:
        with transaction.atomic():  # a failure halfway leaves the customer's data, not half the installments
            generate_receivables_service(
                user=form.created_by, sale_id=sale.pk, subgroup_id=PipedriveConfig.get().subgroup_id,
                first_date=first_date, installments=sale.installments_count,
            )
    except ValidationError as e:
        return [f'Parcelas não geradas: {"; ".join(e.messages)}']
    return []


def _review_notice(form: ContractForm, warnings: list[str], base_url: str | None) -> None:
    config = WhatsAppConfig.get()
    if not config.review_group:
        return
    sale, contact = form.sale, form.sale.contact
    text = fill(config.review_message, cliente=contact.name, empresa=contact.company_name or contact.name,
                plano=sale.plan.name if sale.plan else '', link=f'{_base_url(base_url)}/sales?sale={sale.pk}',
                avisos='\n'.join(f'⚠️ {w}' for w in warnings))
    openwa.send_text(config.group_session, config.review_group, text.strip())


def submit_contract_form_service(*, token: str, data: dict, base_url: str | None = None) -> None:
    form = form_by_token(token)
    if not is_open(form):
        raise ValidationError('Formulário encerrado')
    errors, warnings, checked = _validate(data)
    contact = form.sale.contact
    if 'document' not in errors:
        if Contact.objects.filter(document=data['document']).exclude(pk=contact.pk).exists():
            errors['document'] = 'Não foi possível usar este documento: fale com o atendimento'
    awaiting_installments = awaits_installments(form.sale)
    asks = awaiting_installments or asks_due_day(form.sale)
    due_day = data.get('due_day')
    if asks and not (type(due_day) is int and due_day in DUE_DAYS):
        errors['due_day'] = 'Escolha um dos dias'
    if errors:
        raise ValidationError(errors)
    company = data['kind'] == 'company'
    with transaction.atomic(), pghistory.context(source='contract_form'):
        if asks:
            warnings += generate_installments(form, due_day) if awaiting_installments else reschedule_installments(form, due_day)
            form.due_day = due_day
        contact.document, contact.email, contact.phone = data['document'], data['email'], data['phone']
        contact.no_state_registration = company and data['no_state_registration']
        contact.state_registration = normalize_state_registration(data['state_registration']) if company and not contact.no_state_registration else ''
        if company:
            contact.company_name = data['name']
        else:
            contact.name, contact.company_name = data['name'], ''
        for field in ('postal_code', 'address_street', 'address_number', 'address_complement', 'address_district',
                      'address_city', 'address_state'):
            setattr(contact, field, data[field])
        contact.save()
        contact.partners.all().delete()
        ContactPartner.objects.bulk_create([ContactPartner(contact=contact, position=i + 1, **{
            k: p[k] for k in ('name', 'cpf', 'nationality', 'marital_status', 'address', 'email', 'phone')})
            for i, p in enumerate(data['partners'] if company else [])])
        form.submitted_at, form.cnpj_checked = timezone.now(), checked
        form.notes = '\n'.join(warnings)
        form.save(update_fields=['submitted_at', 'cnpj_checked', 'notes', 'due_day'])
    try:  # outside the transaction: the data stays even when the contract cannot be generated
        generate_contract_service(user=form.created_by, sale_id=form.sale_id)
    except (ValidationError, ObjectDoesNotExist) as e:
        warnings.append(f'Contrato não gerado: {"; ".join(getattr(e, "messages", None) or [str(e)])}')
    # The customer data is complete now: charge only receivables that still need one, after any due-day change.
    if form.sale.receivables.filter(
            type=TransactionType.INFLOW, status=TransactionStatus.PLANNED, asaas_id='',
            date__gte=timezone.localdate()).exists():
        from apps.integrations.asaas import charge_sale_warnings
        warnings += charge_sale_warnings(user=form.created_by, sale=form.sale)
    try:
        _review_notice(form, warnings, base_url)
    except ValidationError as e:
        logger.warning('Review notice of sale %s not sent: %s', form.sale_id, '; '.join(e.messages))


# Internal side

def get_contract_form_service(*, user: User, sale_id: int, create: bool = False) -> ContractForm | None:
    sale = _sales_for(user).get(pk=sale_id)
    form = ContractForm.objects.filter(sale=sale).first()
    if form is None and create:
        with pghistory.context(user=user.pk):
            form = ContractForm.objects.create(sale=sale, created_by=user)
    return form


def send_contract_form_service(*, user: User, sale_id: int, base_url: str | None = None) -> ContractForm:
    sale = _sales_for(user).select_related('contact').get(pk=sale_id)
    contact = sale.contact
    if contact is None:
        raise ValidationError('Informe o cliente da venda')
    if not re.sub(r'\D', '', contact.phone):
        raise ValidationError('Cadastre o telefone do cliente')
    config = WhatsAppConfig.get()
    form = get_contract_form_service(user=user, sale_id=sale_id, create=True)
    if not is_open(form):  # type:ignore
        raise ValidationError('O contrato já foi enviado para assinatura')
    chat_id = openwa.chat_id_for_phone(config.form_session, contact.phone)
    openwa.send_text(config.form_session, chat_id, fill(config.form_message, cliente=first_name(contact.name),
                                                       link=f'{_base_url(base_url)}{FORM_PATH}{form.token}'))  # type:ignore
    form.sent_at = timezone.now()  # type:ignore
    with pghistory.context(user=user.pk):
        form.save(update_fields=['sent_at'])  # type:ignore
    return form  # type:ignore


def send_form_automatically(user: User, sale: Sale) -> str | None:
    """Sends the form link when enabled and possible: nothing happens (logged) while the WhatsApp config is incomplete,
    the plan needs no contract, the contract is already signed, the sale has no contact with a phone or the link was already sent. Never raises."""
    if (sale.plan_id and not sale.plan.requires_contract) or sale.contract_signed_at:
        return None
    config = WhatsAppConfig.get()
    contact = Contact.objects.filter(pk=sale.contact_id).first() if sale.contact_id else None
    if not config.auto_form or contact is None or not re.sub(r'\D', '', contact.phone):
        return None
    if not (config.base_url and config.api_key and config.form_session):
        logger.info('Contract form of sale %s not sent: WhatsApp not configured', sale.pk)
        return None
    if ContractForm.objects.filter(sale_id=sale.pk, sent_at__isnull=False).exists():
        return None
    try:
        send_contract_form_service(user=user, sale_id=sale.pk)
    except (ValidationError, ObjectDoesNotExist) as e:
        reason = '; '.join(getattr(e, 'messages', None) or [str(e)])
    except Exception:  # whatever happens, the sale stays saved
        logger.exception('Contract form of sale %s not sent', sale.pk)
        reason = 'erro inesperado'
    else:
        return None
    logger.warning('Contract form of sale %s not sent: %s', sale.pk, reason)
    return f'Formulário do contrato não enviado: {reason}'


# Signing links

def send_signing_links(people, signers: list[dict]) -> list[str]:
    """Each client signer gets their own ZapSign link (`signers` answer in the order they were sent). Warnings: who was
    skipped (no phone) and what failed; the ZapSign document stands either way."""
    config = WhatsAppConfig.get()
    if not config.auto_signature:
        return []
    warnings, skipped = [], []
    for person, zapsign_signer in zip(people, signers):
        if person.role != 'client':
            continue
        if not re.sub(r'\D', '', person.phone):
            skipped.append(person.name)
            continue
        try:
            chat_id = openwa.chat_id_for_phone(config.signature_session, person.phone)
            openwa.send_text(config.signature_session, chat_id,
                             fill(config.signature_message, nome=first_name(person.name), link=zapsign_signer['sign_url']))
        except ValidationError as e:
            warnings.append(f'Link não enviado a {person.name}: {"; ".join(e.messages)}')
    if skipped:
        warnings.append(f'Sem telefone, link não enviado a: {", ".join(skipped)}')
    return warnings
