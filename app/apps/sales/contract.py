"""Sale contract: the master (HTML with {{placeholders}}) filled with the sale's data into an editable draft,
rendered to PDF with WeasyPrint. Every block is built deterministically, no AI."""
import html
import re
from decimal import Decimal
from pathlib import Path

import pghistory
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from weasyprint import CSS, HTML
from weasyprint.text.fonts import FontConfiguration
from weasyprint.urls import URLFetcher, URLFetchingError

from apps.finance.models import Contact, ContactPartner, SalePart, TransactionStatus, TransactionType
from apps.sales.models import SaleContract, SalesConfig
from apps.sales.services import _sales_for
from apps.sales.statement_pdf import MONTHS, money
from apps.users.models import User

DATA = Path(__file__).parent / 'data'
PLACEHOLDERS = ['texto', 'contratada', 'contratada_nome', 'cnpj_contratada', 'cidade', 'razao_social', 'plano',
                'entregaveis', 'adicionais', 'apostilas', 'forma_de_pagamento', 'metade', 'data_extenso']
_PLACEHOLDER = re.compile(r'\{\{\s*(\w+)\s*\}\}')
_BOLD = re.compile(r'\*\*(.+?)\*\*')
KIWIFY, ASAAS = 'kiwify', 'asaas'
SAME_AMOUNT = Decimal('0.05')  # installments differing by cents (rounding) count as equal


# Formatting

def _bold(text: str) -> str:
    """Escaped, with `**x**` as bold."""
    return _BOLD.sub(r'<b>\1</b>', html.escape(text, quote=False))


def _date(day) -> str:
    return f'{day:%d/%m/%Y}'


def _cnpj(value: str) -> str:
    return f'{value[:2]}.{value[2:5]}.{value[5:8]}/{value[8:12]}-{value[12:]}' if len(value) == 14 else value


def _cpf(value: str) -> str:
    return f'{value[:3]}.{value[3:6]}.{value[6:9]}-{value[9:]}' if len(value) == 11 else value


def _address(contact: Contact) -> str:
    street = ', '.join(filter(None, [contact.address_street, contact.address_number,
                                     contact.address_complement, contact.address_district]))
    place = '/'.join(filter(None, [contact.address_city, contact.address_state]))
    cep = contact.postal_code
    return ', '.join(filter(None, [street, place, f'CEP {cep[:5]}-{cep[5:]}' if len(cep) == 8 else '']))


def _list(text: str) -> str:
    items = [line.strip() for line in text.splitlines() if line.strip()]
    return '<ul>' + ''.join(f'<li>{html.escape(item, quote=False)}</li>' for item in items) + '</ul>' if items else ''


# Qualification of the CONTRATANTE

def _partner_text(partner: ContactPartner) -> str:
    parts = [f'**{partner.name.upper()}**', partner.nationality, partner.marital_status,
             f'residente em {partner.address}' if partner.address else '',
             f'inscrito no CPF sob o n. {_cpf(partner.cpf)}']
    return ', '.join(filter(None, parts))


def _qualification(contact: Contact, partners: list[ContactPartner]) -> str:
    email = f', e endereço eletrônico: {contact.email}'
    if len(contact.document) == 14:
        names = [_partner_text(p) for p in partners]
        represented = ', '.join(names[:-1]) + ' e ' + names[-1] if len(names) > 1 else names[0]
        text = (f'**{contact.company_name or contact.name}**, pessoa jurídica de direito privado inscrita no CNPJ sob o n. '
                f'{_cnpj(contact.document)}, com sede na {_address(contact)}{email}, neste ato representada por {represented}')
    else:
        text = (f'**{contact.name.upper()}**, inscrito no CPF sob o n. {_cpf(contact.document)}, '
                f'residente e domiciliado(a) em {_address(contact)}{email}')
    return _bold(text + '.')


# Payment clause: one of the 6 models, from the sale's receivables and payment method

def _platform(payment_method: str) -> str | None:
    method = payment_method.upper()
    if 'KIWIFY' in method:
        return KIWIFY
    return ASAAS if 'ASAAS' in method or 'BOLETO' in method else None


def _installments(parcels) -> str:
    amounts = [p.amount for p in parcels]
    n = len(parcels)
    if max(amounts) - min(amounts) <= SAME_AMOUNT:
        return f'{n} parcela de {money(amounts[0])}' if n == 1 else f'{n} parcelas de {money(amounts[0])}'
    listed = [f'{money(p.amount)} em {_date(p.date)}' for p in parcels]
    return f'{n} parcelas, sendo {", ".join(listed[:-1])} e {listed[-1]}'


def payment_clause(sale, missing: list[str]) -> str:
    rows = list(sale.receivables.filter(type=TransactionType.INFLOW).order_by('date', 'id'))
    if not rows:
        missing.append('parcelas (recebíveis) da venda')
        return ''
    upfront = [r for r in rows if r.sale_part in (SalePart.DEPOSIT, SalePart.DOWN_PAYMENT)]
    parcels = [r for r in rows if r not in upfront]
    if not parcels:  # only the upfront payments: they are the whole sale
        parcels, upfront = rows, []
    platform = _platform(sale.payment_method)
    total, first, n = money(sale.amount), parcels[0], len(parcels)
    first_on = _date(first.date)
    plan = _installments(parcels)
    both = 'Se compromete a pagar ao CONTRATADO, por meio de transferência bancária (PIX) ou boleto, '
    kiwify = 'Se compromete a pagar ao CONTRATADO, através da plataforma da Kiwify, '
    asaas = 'através da plataforma ASAAS, ' if platform == ASAAS else ''  # unknown method (e.g. the company's name): PIX/boleto
    if upfront:
        down, down_on = money(sum(r.amount for r in upfront)), _date(upfront[0].date)
        if platform == KIWIFY:
            return (f'{kiwify}o valor total de {total}, com um sinal de {down}, já pago no dia {down_on}, mais {plan}, '
                    f'a ser pago no dia {first_on} através do link de pagamento da kiwify.')
        return (f'{both}{asaas}o valor total de {total}, com um sinal de {down} pago no dia '
                f'{down_on}, mais {plan}, com o primeiro pagamento no dia {first_on}, e as demais no mesmo dia dos '
                'meses subsequentes.')
    elif n == 1 and platform == KIWIFY:
        return f'{kiwify}o valor total de {total}. O valor foi pago, à vista, no cartão no dia {first_on}.'
    elif n == 1 and first.status == TransactionStatus.REALIZED:
        return (f'{both}o valor total de {total}, que foi pago integralmente no dia {first_on}.')
    elif platform == KIWIFY:
        return f'{kiwify}o valor total de {total}, em {plan}. O valor foi pago no cartão no dia {first_on}.'
    return (f'{both}{asaas}o valor total de {total}, em {plan}, com o primeiro pagamento no '
            f'dia {first_on}, e as demais no mesmo dia dos meses subsequentes, até que finde a obrigação.')


# Generation

def _values(sale, partners: list[ContactPartner], missing: list[str]) -> dict[str, str]:
    contact, company, plan = sale.contact, sale.company, sale.plan
    if contact is None:
        missing.append('cliente da venda')
    else:
        if len(contact.document) not in (11, 14):
            missing.append('CPF/CNPJ do cliente')
        for field, label in (('email', 'e-mail'), ('address_street', 'rua'), ('address_city', 'cidade'),
                             ('address_state', 'estado')):
            if not getattr(contact, field):
                missing.append(f'{label} do cliente')
        if len(contact.document) == 14 and not partners:
            missing.append('sócios do cliente (ao menos um)')
    if plan is None:
        missing.append('plano da venda')
    elif not plan.deliverables.strip():
        missing.append(f'entregáveis do plano {plan.name}')
    if not (company.contract_qualification.strip() and company.contract_city.strip()):
        missing.append(f'texto do contrato da empresa {company.name} (qualificação e cidade)')
    payment = payment_clause(sale, missing)
    if missing:
        return {}
    today = timezone.localdate()
    legal_name = re.search(r'\*\*CONTRATADO:\s*(.+?)\*\*', company.contract_qualification)
    return {
        'texto': _qualification(contact, partners),
        'contratada': _bold(company.contract_qualification),
        'contratada_nome': html.escape(legal_name[1] if legal_name else company.name, quote=False),
        'cnpj_contratada': _cnpj(company.cnpj),
        'cidade': html.escape(company.contract_city, quote=False),
        'razao_social': html.escape(contact.company_name or contact.name, quote=False),
        'plano': html.escape(plan.name, quote=False),
        'entregaveis': _list(plan.deliverables),
        'adicionais': _list(sale.contract_extras),
        'apostilas': _list(plan.handouts),
        'forma_de_pagamento': html.escape(payment.rstrip('.'), quote=False),  # the master continues the sentence
        'metade': money(sale.amount / 2).removeprefix('R$ '),
        'data_extenso': f'{today.day} de {MONTHS[today.month - 1].lower()} de {today.year}',
    }


def generate_contract_service(*, user: User, sale_id: int) -> SaleContract:
    """Fills the master with the sale's data and stores it as the sale's draft, overwriting the previous one."""
    sale = _sales_for(user).select_related('company', 'contact', 'plan').get(pk=sale_id)
    master = SalesConfig.get().contract_template
    missing = [] if master.strip() else ['modelo de contrato']
    partners = list(sale.contact.partners.all()) if sale.contact else []
    values = _values(sale, partners, missing)
    if missing:
        raise ValidationError(f'Faltam dados para gerar o contrato: {"; ".join(missing)}')
    now = timezone.now()
    with transaction.atomic(), pghistory.context(user=user.pk):
        contract, _ = SaleContract.objects.update_or_create(sale=sale, defaults={
            'html': _PLACEHOLDER.sub(lambda m: values.get(m[1], m[0]), master), 'generated_at': now, 'updated_at': now, 'generated_by': user})
    return contract


def get_contract_service(*, user: User, sale_id: int) -> SaleContract | None:
    _sales_for(user).get(pk=sale_id)
    return SaleContract.objects.filter(sale_id=sale_id).first()


def update_contract_service(*, user: User, sale_id: int, html: str) -> SaleContract:
    contract = get_contract_service(user=user, sale_id=sale_id)
    if contract is None:
        raise ValidationError('Gere o contrato primeiro')
    if not html.strip():
        raise ValidationError('O contrato não pode ficar vazio')
    contract.html, contract.updated_at = html, timezone.now()
    with transaction.atomic(), pghistory.context(user=user.pk):
        contract.save(update_fields=['html', 'updated_at'])
    return contract


# Master (SalesConfig singleton)

def update_contract_template_service(*, html: str) -> SalesConfig:
    config = SalesConfig.get()
    config.contract_template = html
    config.save(update_fields=['contract_template'])
    return config


# Partners of the sale's customer

def _contact_of(user: User, sale_id: int) -> Contact:
    contact = _sales_for(user).select_related('contact').get(pk=sale_id).contact
    if contact is None:
        raise ValidationError('Informe o cliente da venda')
    return contact


def _clean_partner(fields: dict) -> dict:
    for field in ('name', 'nationality', 'marital_status', 'address', 'email'):
        if field in fields:
            fields[field] = fields[field].strip()
    if 'email' in fields:
        fields['email'] = fields['email'].lower()
    if 'cpf' in fields:
        fields['cpf'] = re.sub(r'\D', '', fields['cpf'])
        if len(fields['cpf']) != 11:
            raise ValidationError('CPF inválido')
    if 'name' in fields and not fields['name']:
        raise ValidationError('Informe o nome do sócio')
    return fields


def list_partners_service(*, user: User, sale_id: int):
    return _contact_of(user, sale_id).partners.all()


def create_partner_service(*, user: User, sale_id: int, **fields) -> ContactPartner:
    contact = _contact_of(user, sale_id)
    position = (contact.partners.aggregate(last=Max('position'))['last'] or 0) + 1
    with transaction.atomic(), pghistory.context(user=user.pk):
        return ContactPartner.objects.create(contact=contact, position=position, **_clean_partner(fields))


def _partner(user: User, sale_id: int, partner_id: int) -> ContactPartner:
    return _contact_of(user, sale_id).partners.get(pk=partner_id)


def update_partner_service(*, user: User, sale_id: int, partner_id: int, **fields) -> ContactPartner:
    partner = _partner(user, sale_id, partner_id)
    for field, value in _clean_partner(fields).items():
        setattr(partner, field, value)
    with transaction.atomic(), pghistory.context(user=user.pk):
        partner.save(update_fields=list(fields))
    return partner


def delete_partner_service(*, user: User, sale_id: int, partner_id: int) -> None:
    with transaction.atomic(), pghistory.context(user=user.pk):
        _partner(user, sale_id, partner_id).delete()


# PDF

_FONTS = [(DATA / f'Mulish-{style}.ttf', weight, 'italic' if 'talic' in style else 'normal')
          for style, weight in (('regular', 400), ('bold', 700), ('italic', 400), ('boldItalic', 700))]
_FONT_CSS = ''.join(f'@font-face {{ font-family: Mulish; font-weight: {weight}; font-style: {slant}; '
                    f'src: url({path.as_uri()}); }}' for path, weight, slant in _FONTS)
_ALLOWED_FILES = {path.as_uri() for path, *_ in _FONTS}


class _LocalFetcher(URLFetcher):
    """The draft is user-editable HTML: only inline (data:) images and our own fonts load, never the network or disk."""

    def fetch(self, url, headers=None):
        if not (url.startswith('data:') or url in _ALLOWED_FILES):
            raise URLFetchingError(f'external resource blocked: {url}')
        return super().fetch(url, headers)


def contract_pdf(contract: SaleContract) -> bytes:
    fetcher = _LocalFetcher(allowed_protocols=('data', 'file'))
    fonts = FontConfiguration()
    return HTML(string=contract.html, url_fetcher=fetcher).write_pdf(
        stylesheets=[CSS(string=_FONT_CSS, url_fetcher=fetcher, font_config=fonts)], font_config=fonts)
