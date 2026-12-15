import base64
import binascii
import calendar
import datetime as dt
import hmac
import re
import secrets
from decimal import Decimal

import pghistory
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, ValidationError as PydanticError, field_validator, model_validator

from apps.companies.models import Company
from apps.companies.services import normalize_cnpj
from apps.finance.models import Contact, ContactKind, SubGroup
from apps.finance.services import customer_missing, parse_amount
from apps.integrations import pipedrive_api
from apps.integrations.lookups import plain
from apps.integrations.meta_ads import extract_ad_id
from apps.integrations.models import EventStatus, PipedriveConfig, WebhookEvent
from apps.sales.contract_form import send_form_automatically
from apps.sales.models import AddOn, CommissionKind, Plan, Product, Sale, Salesperson
from apps.sales.services import create_commission_service, create_sale_service, generate_receivables_service
from apps.users.models import User
from apps.users.permissions import CHANGE, VIEW, check_permission


def get_pipedrive_config_service(*, user: User) -> PipedriveConfig:
    check_permission(user, 'users', VIEW)
    return PipedriveConfig.get()


def update_pipedrive_config_service(*, user: User, **fields) -> PipedriveConfig:
    check_permission(user, 'users', CHANGE)
    if fields.get('subgroup_id') is not None:
        SubGroup.objects.get(pk=fields['subgroup_id'])
    if fields.get('company_domain') is None:
        fields.pop('company_domain', None)
    else:
        fields['company_domain'] = pipedrive_api.normalize_domain(fields['company_domain'])
    api_token = (fields.pop('api_token', None) or '').strip()
    if api_token:
        fields['api_token'] = api_token
    config = PipedriveConfig.get()
    for key, value in fields.items():
        setattr(config, key, value)
    config.save(update_fields=fields)
    return config


# Credentials (HTTP Basic, set on the Pipedrive automation)

def generate_credentials_service(*, user: User) -> tuple[str, str]:
    """New username + password (shown once); the integration acts as `user` from now on."""
    config = PipedriveConfig.get()
    username, password = f'pipedrive-{secrets.token_hex(3)}', secrets.token_urlsafe(24)
    config.username, config.password, config.user = username, make_password(password), user
    config.save(update_fields=['username', 'password', 'user'])
    return username, password


def authenticate(header: str | None) -> bool:
    config = PipedriveConfig.get()
    if not (header and header.startswith('Basic ') and config.username and config.password):
        return False
    try:
        username, _, password = base64.b64decode(header[6:]).decode().partition(':')
    except (binascii.Error, UnicodeDecodeError):
        return False
    return hmac.compare_digest(username, config.username) and check_password(password, config.password)


# Payload: the JSON body built on the automation (all values may come as text)

DATE_FORMATS = ('%d/%m/%Y', '%d/%m/%y', '%d-%m-%Y', '%d-%m-%y', '%d.%m.%Y', '%d.%m.%y', '%Y-%m-%d')


def _date(text: str) -> dt.date | None:
    for fmt in DATE_FORMATS:
        try:
            return dt.datetime.strptime(text[:10] if fmt == '%Y-%m-%d' else text, fmt).date()
        except ValueError:
            pass
    return None


class DealPayload(BaseModel):
    deal_id: int
    person_id: int | None = None
    person_name: str
    person_email: str = ''
    person_phone: str = ''
    client_document: str = ''
    client_postal_code: str = ''
    client_address_number: str = ''
    client_address_complement: str = ''
    client_district: str = ''
    company_document: str
    proposal_value: Decimal
    product: str = ''
    plan: str = ''
    owner_name: str = ''
    installments: int | None = None
    payment_method: str = ''
    notes: str = ''
    signed_date: dt.date | None = None
    # receivables are generated only when the first installment date comes
    down_payment: Decimal = Decimal('0')
    down_payment_date: dt.date | None = None
    first_installment_date: dt.date | None = None
    # optional extra commissions: name as in Equipe + value (advisor: % after tax; scheduler: fixed R$).
    # crm: any text (e.g. "Equipe Grupo Enriquecedor") = CRM done: each one in Equipe with a CRM value gets it
    advisor_name: str = ''
    advisor_percent: Decimal | None = None
    scheduler_name: str = ''
    scheduler_amount: Decimal | None = None
    crm: str = ''
    # add-ons sold with the plan: names, as a list or one text separated by commas, semicolons or line breaks
    add_ons: list[str] = []
    crm_implementation: list[str] = []  # "Qual o CRM que vamos implementar?": an add-on too, from its own CRM field
    # Meta ad click that generated the lead (the CRM stores them per deal)
    fbclid: str = ''
    utm_content: str = ''
    # free-text date fields ("sem entrada", a typo): never block the sale; field -> text, for the warnings
    invalid_dates: dict[str, str] = {}

    @model_validator(mode='before')
    @classmethod
    def dates(cls, data):
        if isinstance(data, dict):
            data, invalid = dict(data), {}
            for field in ('signed_date', 'down_payment_date', 'first_installment_date'):
                text = '' if data.get(field) is None else str(data[field]).strip()
                data[field] = _date(text) if text else None
                if text and data[field] is None:
                    invalid[field] = text
            data['invalid_dates'] = invalid
        return data

    @field_validator('proposal_value', 'down_payment', 'advisor_percent', 'scheduler_amount', mode='before')
    @classmethod
    def money(cls, v, info):
        if v is None or (isinstance(v, str) and not v.strip()):
            return Decimal('0') if info.field_name in ('proposal_value', 'down_payment') else None
        if isinstance(v, (int, float, Decimal)):
            return Decimal(str(v))
        value = parse_amount(str(v))
        if value is None:
            raise ValueError(f'invalid amount: {v}')
        return value

    @field_validator('add_ons', 'crm_implementation', mode='before')
    @classmethod
    def names(cls, v):
        items = re.split(r'[,;\n]', v) if isinstance(v, str) else (v or [])
        return [str(i).strip() for i in items if str(i).strip()]

    @field_validator('person_id', 'installments', mode='before')
    @classmethod
    def blank_is_none(cls, v):
        if isinstance(v, str):
            v = v.strip()
        return v if v not in ('', None) else None

    @field_validator('fbclid', 'utm_content', mode='before')
    @classmethod
    def attribution(cls, v, info):
        return ('' if v is None else str(v).strip())[:Sale._meta.get_field(info.field_name).max_length]

    @field_validator('person_name', 'person_email', 'person_phone', 'client_document', 'company_document',
                     'client_postal_code', 'client_address_number', 'client_address_complement', 'client_district',
                     'product', 'plan', 'owner_name', 'payment_method', 'notes', 'advisor_name', 'scheduler_name', 'crm',
                     mode='before')
    @classmethod
    def text(cls, v):
        return '' if v is None else str(v).strip()


# Processing

def receive_deal_service(*, payload: dict) -> WebhookEvent:
    event = WebhookEvent.objects.create(payload=payload, key=str(payload.get('deal_id', ''))[:40])
    return process_event_service(event=event)


def process_event_service(*, event: WebhookEvent) -> WebhookEvent:
    """Creates the customer (if new), the sale, the seller commission and, when the dates come, the
    receivables. Never raises: the outcome goes to the event (Pipedrive retries and disables
    webhooks that keep failing)."""
    try:
        data = DealPayload.model_validate(event.payload)
        existing = Sale.objects.filter(pipedrive_id=data.deal_id).first()
        if existing:
            _backfill_attribution(existing, data)
            event.status, event.sale, event.message = EventStatus.IGNORED, existing, 'Negócio já importado'
        else:
            event.sale, warnings = _import_deal(data)
            event.status, event.message = EventStatus.PROCESSED, '\n'.join(warnings)
    except PydanticError as e:
        event.status, event.message = EventStatus.ERROR, '; '.join(
            f'{".".join(map(str, err["loc"]))}: {err["msg"]}' for err in e.errors())
    except (ValidationError, ObjectDoesNotExist) as e:
        event.status, event.message = EventStatus.ERROR, '; '.join(getattr(e, 'messages', None) or [str(e)])
    event.processed_at = timezone.now()
    event.save()
    return event


def _backfill_attribution(sale: Sale, data: DealPayload) -> None:
    """The deal may be resent to bring the ad attribution: fills what the sale lacks, never overwrites."""
    fields = []
    if data.fbclid and not sale.fbclid:
        sale.fbclid = data.fbclid
        fields.append('fbclid')
    if data.utm_content and not sale.utm_content:
        sale.utm_content, sale.ad_id = data.utm_content, sale.ad_id or extract_ad_id(data.utm_content)
        fields += ['utm_content', 'ad_id']
    if fields:
        with pghistory.context(source='pipedrive'):
            sale.save(update_fields=fields)


def _month_after(day: dt.date, keep_day: int) -> dt.date:
    """The month after `day`, on `keep_day` (clamped to that month's last day)."""
    year, month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    return dt.date(year, month, min(keep_day, calendar.monthrange(year, month)[1]))


def _import_deal(data: DealPayload) -> tuple[Sale, list[str]]:
    config = PipedriveConfig.get()
    user = config.user
    if user is None or not user.is_active:
        raise ValidationError('Integração sem usuário ativo: gere as credenciais novamente')
    # the deal's company field: the option text set on the company ("Nome no Pipedrive"), or a CNPJ
    company = Company.objects.filter(pipedrive_label__iexact=data.company_document).first() \
        or Company.objects.filter(cnpj=normalize_cnpj(data.company_document)).first()
    if company is None:
        raise ValidationError(f'Nenhuma empresa com "{data.company_document}" como nome no Pipedrive ou CNPJ')
    if data.proposal_value <= 0:
        raise ValidationError('Valor da proposta vazio')

    bad = data.invalid_dates
    warnings = [f'Data de assinatura inválida ("{bad["signed_date"]}"): usada a data de hoje'] if 'signed_date' in bad else []
    if 'down_payment_date' in bad and data.down_payment > 0:
        warnings.append(f'Data da entrada inválida ("{bad["down_payment_date"]}"): usada a data da venda')
    if 'first_installment_date' in bad:
        warnings.append(f'Data da 1ª parcela inválida ("{bad["first_installment_date"]}"): parcelas não geradas')
    deferred_installments = (
        data.first_installment_date is None and 'first_installment_date' not in bad and (data.installments or 0) >= 1
    )
    if deferred_installments:
        warnings.append('Data da 1ª parcela vazia: parcelas geradas quando o cliente enviar o formulário')
    # same rule as generate_receivables_service: the entrada falls on its date, else on the sale date
    entry_date = data.down_payment_date or data.signed_date or timezone.localdate()
    if data.down_payment > 0 and data.first_installment_date and data.first_installment_date <= entry_date:
        moved = _month_after(entry_date, data.first_installment_date.day)
        warnings.append(f'1ª parcela ({data.first_installment_date:%d/%m/%Y}) não pode ser no dia da entrada ou antes: '
                        f'movida para {moved:%d/%m/%Y}')
        data.first_installment_date = moved
    with transaction.atomic(), pghistory.context(user=user.pk, source='pipedrive'):
        contact = _contact(data)
        product = None
        if data.product:
            product = Product.objects.filter(name__iexact=data.product).first() \
                or Product.objects.create(name=data.product)
        plan = None
        name = re.sub(r'\s*\(.*?\)', '', data.plan).strip()  # "Plano PRO (04 Assessorias)" -> "Plano PRO"
        if name:  # its NF-e items are set up later on the Plans screen
            plan = Plan.objects.filter(name__iexact=name).first() or Plan.objects.create(name=name)
        roles = {}
        for field, name, label in (('salesperson_id', data.owner_name, 'Vendedor'), ('delivery_responsible_id', data.advisor_name, 'Assessor'),
                                   ('scheduler_id', data.scheduler_name, 'SDR')):
            person = Salesperson.objects.filter(name__iexact=name).first() if name else None
            if name and person is None:
                warnings.append(f'{label} "{name}" não encontrado na Equipe: sem comissão')
            roles[field] = person.pk if person else None
        add_on_ids = []
        by_name = {plain(a.name): a.pk for a in AddOn.objects.filter(active=True)}
        for name in [*data.add_ons, *data.crm_implementation]:
            if plain(name).startswith(('nao possui', 'nao tem')):  # mandatory CRM fields have a "none" option
                continue
            if plain(name) in by_name:
                add_on_ids.append(by_name[plain(name)])
            else:
                warnings.append(f'Adicional não cadastrado: {name}')
        # the deal's values win over the ones set per role in Equipe
        sale = create_sale_service(
            user=user, company_id=company.pk, date=data.signed_date or timezone.localdate(), amount=data.proposal_value,
            contact_id=contact.pk, product_id=product.pk if product else None, plan_id=plan.pk if plan else None,
            payment_method=data.payment_method[:60], installments_count=data.installments, notes=data.notes,
            pipedrive_id=data.deal_id, fbclid=data.fbclid, utm_content=data.utm_content,
            ad_id=extract_ad_id(data.utm_content), notify_form=False, add_on_ids=add_on_ids, **roles,
            commission_values={CommissionKind.ADVISOR: data.advisor_percent, CommissionKind.SCHEDULING: data.scheduler_amount},
        )
        warnings += _crm_commissions(user, sale, data)
        if data.first_installment_date or (deferred_installments and data.down_payment > 0):
            warnings += _receivables(user, sale, data, config)
    # outside the DB transaction: charges created on Asaas must not point to rolled-back receivables
    from apps.integrations.asaas import charge_sale_warnings, should_charge_sale
    if customer_missing(contact):
        if should_charge_sale(sale):
            warnings.append('Cobranças no Asaas aguardando o formulário do cliente')
    else:
        warnings += charge_sale_warnings(user=user, sale=sale)
    if failure := send_form_automatically(user, sale):
        warnings.append(failure)
    return sale, warnings


def _crm_commissions(user: User, sale: Sale, data: DealPayload) -> list[str]:
    warnings = []
    if data.crm:
        crm_team = Salesperson.objects.filter(active=True, earns_commission=True, crm_amount__gt=0)
        if not crm_team:
            warnings.append('CRM informado, mas ninguém na Equipe tem valor de CRM: sem comissão')
        for person in crm_team:
            create_commission_service(user=user, sale_id=sale.pk, salesperson_id=person.pk, kind=CommissionKind.CRM,
                                      fixed_amount=person.crm_amount)
    return warnings


def _contact(data: DealPayload) -> Contact:
    """Pipedrive person id, then document, then e-mail; otherwise a new contact. Fills blanks and becomes a
    customer; missing customer data is completed later through the public contract form."""
    document = normalize_cnpj(data.client_document)
    contact = (data.person_id and Contact.objects.filter(pipedrive_id=data.person_id).first()) \
        or (document and Contact.objects.filter(document=document).first()) \
        or (data.person_email and Contact.objects.filter(email__iexact=data.person_email).first()) \
        or Contact(name=data.person_name)
    contact.kind = ContactKind.CUSTOMER
    for field, value in (('pipedrive_id', data.person_id), ('document', document),
                         ('email', data.person_email.lower()), ('phone', data.person_phone),
                         ('postal_code', re.sub(r'\D', '', data.client_postal_code)[:8]),
                         ('address_number', data.client_address_number[:20]),
                         ('address_complement', data.client_address_complement[:60]),
                         ('address_district', data.client_district[:60])):
        if value and not getattr(contact, field):
            if field == 'document' and Contact.objects.filter(document=value).exclude(pk=contact.pk).exists():
                continue
            if field == 'pipedrive_id' and Contact.objects.filter(pipedrive_id=value).exclude(pk=contact.pk).exists():
                continue
            setattr(contact, field, value)
    contact.save()
    return contact


def _receivables(user: User, sale: Sale, data: DealPayload, config: PipedriveConfig) -> list[str]:
    if config.subgroup_id is None:  # type:ignore
        return ['Parcelas não geradas: defina o subgrupo das parcelas em Integrações']
    try:
        with transaction.atomic():
            generate_receivables_service(
                user=user, sale_id=sale.pk, subgroup_id=config.subgroup_id,
                first_date=data.first_installment_date or data.down_payment_date or sale.date,
                installments=(data.installments or 1) if data.first_installment_date else 0,
                down_payment=data.down_payment, down_payment_date=data.down_payment_date,
            )
    except ValidationError as e:
        return [f'Parcelas não geradas: {"; ".join(e.messages)}']
    return []


def reprocess_event_service(*, event_id: int, payload: dict | None = None) -> WebhookEvent:
    """`payload`: a failed Pipedrive deal corrected by hand (the automation does not resend edited deals)."""
    event = WebhookEvent.objects.get(pk=event_id)
    if payload is not None:
        if event.source != 'pipedrive' or event.status != EventStatus.ERROR:
            raise ValidationError('Só dá para editar negócio do Pipedrive com erro')
        event.payload = payload
    if event.source == 'kiwify':
        from apps.integrations import kiwify
        return kiwify.process_event_service(event=event)
    if event.source == 'asaas':
        from apps.integrations import asaas
        return asaas.process_event_service(event=event)
    if event.source == 'bling':
        from apps.integrations import bling
        return bling.process_event_service(event=event)
    if event.source == 'api4com':
        from apps.integrations import api4com
        return api4com.process_event_service(event=event)
    return process_event_service(event=event)
