"""Sale contract: the master (HTML with {{placeholders}}) filled with the sale's data into an editable draft,
rendered to PDF with WeasyPrint. Every block is built deterministically, no AI."""
import base64
import html
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import mammoth
import nh3
import pghistory
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Max, Q, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from weasyprint import CSS, HTML
from weasyprint.text.fonts import FontConfiguration
from weasyprint.urls import URLFetcher, URLFetchingError

from apps.companies.models import ContractSigner, SignerRole
from apps.companies.services import list_companies_service
from apps.finance.models import Contact, ContactPartner, SalePart, TransactionStatus, TransactionType
from apps.sales.models import ContractTemplate, SaleContract
from apps.sales.services import _sales_for
from apps.sales.statement_pdf import MONTHS, money
from apps.users.models import User

DATA = Path(__file__).parent / 'data'
PLACEHOLDERS = ['texto', 'contratado', 'contratado_nome', 'cnpj_contratado', 'cidade', 'razao_social', 'plano',
                'entregaveis', 'adicionais', 'apostilas', 'forma_de_pagamento', 'metade', 'data_extenso']
SIGNATURE_BLOCKS = {'assinatura_contratante': 'client', 'assinatura_contratado': 'contractor',
                    'assinatura_testemunhas': 'witness'}  # filled when the PDF is rendered, from the company's signers
KEYS = PLACEHOLDERS + list(SIGNATURE_BLOCKS)
MAX_DOCX_SIZE = 20 * 1024 * 1024  # like the attachments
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
        'contratado': _bold(company.contract_qualification),
        'contratado_nome': html.escape(legal_name[1] if legal_name else company.name, quote=False),
        'cnpj_contratado': _cnpj(company.cnpj),
        'cidade': html.escape(company.contract_city, quote=False),
        'razao_social': html.escape(contact.company_name or contact.name, quote=False),
        'plano': html.escape(plan.name, quote=False),
        'entregaveis': _list(plan.deliverables),
        'adicionais': _list('\n'.join([*(a.deliverables for a in sale.add_ons.all()), sale.contract_extras])),
        'apostilas': _list(plan.handouts),
        'forma_de_pagamento': html.escape(payment.rstrip('.'), quote=False),  # the master continues the sentence
        'metade': money(sale.amount / 2).removeprefix('R$ '),
        'data_extenso': f'{today.day} de {MONTHS[today.month - 1].lower()} de {today.year}',
    }


# What the editor can produce; everything else (scripts, handlers, external URLs, styles) is dropped
_TAGS = {'p', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'strong', 'b', 'em', 'i', 'u', 's',
         'blockquote', 'hr', 'img', 'div', 'span'}
_INLINE_IMAGE = re.compile(r'data:image/(?:png|jpe?g|gif|webp);base64,[A-Za-z0-9+/=\s]+\Z')


def _attribute(tag: str, attr: str, value: str) -> str | None:
    return value if attr != 'src' or _INLINE_IMAGE.match(value) else None


_IMG_WITHOUT_SRC = re.compile(r'<img(?![^>]*\ssrc=)[^>]*>')


def clean_html(raw: str) -> str:
    return _IMG_WITHOUT_SRC.sub('', nh3.clean(raw, tags=_TAGS, clean_content_tags={'script', 'style'}, url_schemes={'data'}, link_rel=None,
                     attributes={'*': {'style', 'data-type', 'data-id', 'data-label'}, 'img': {'src', 'alt', 'width', 'height'}},
                     filter_style_properties={'text-align'}, attribute_filter=_attribute))


_KEY_PARAGRAPH = re.compile(r'<p>\s*\{\{\s*(\w+)\s*\}\}\s*</p>')


def _fill(template: str, values: dict[str, str]) -> str:
    """Plain replacement of {{key}}; a block value (list, signatures) takes the place of the paragraph holding the key."""
    def block(match):
        value = values.get(match[1])
        return value if value is not None and (not value or value.startswith(('<ul', '<div'))) else match[0]
    return _PLACEHOLDER.sub(lambda m: values.get(m[1], m[0]), _KEY_PARAGRAPH.sub(block, template))


def _mark(values: dict[str, str]) -> dict[str, str]:
    """Wraps each generated value in a `data-type="auto"` span (the editor highlights them for review); lists mark each item."""
    def span(key: str, text: str) -> str:
        return f'<span data-type="auto" data-id="{key}">{text}</span>'
    out = {}
    for key, value in values.items():
        if not value:
            out[key] = value
        elif value.startswith('<ul'):
            out[key] = re.sub(r'<li>(.*?)</li>', lambda m: f'<li>{span(key, m[1])}</li>', value)
        else:
            out[key] = span(key, value)
    return out


def generate_contract_service(*, user: User, sale_id: int, template_id: int | None = None) -> SaleContract:
    """Fills the template (the company's default one when none is chosen; a chosen one may belong to any of the user's
    companies) with the sale's data and stores it as the sale's draft, overwriting the previous one."""
    sale = _sales_for(user).select_related('company', 'contact', 'plan').get(pk=sale_id)
    templates = list_templates_service(user=user)
    template = (templates.filter(pk=template_id) if template_id else templates.filter(company=sale.company, is_default=True)).first()
    if template_id and template is None:
        raise ValidationError('Modelo de contrato não encontrado')
    missing = [] if template and template.html.strip() else ['modelo de contrato']
    partners = list(sale.contact.partners.all()) if sale.contact else []
    values = _values(sale, partners, missing)
    if missing:
        raise ValidationError(f'Faltam dados para gerar o contrato: {"; ".join(missing)}')
    now = timezone.now()
    with transaction.atomic(), pghistory.context(user=user.pk):
        contract, _ = SaleContract.objects.update_or_create(sale=sale, defaults={
            'html': _fill(template.html, _mark(values)), 'template': template, 'generated_at': now, 'updated_at': now, 'generated_by': user})
    return contract


def get_contract_service(*, user: User, sale_id: int) -> SaleContract | None:
    _sales_for(user).get(pk=sale_id)
    return SaleContract.objects.filter(sale_id=sale_id).first()


def update_contract_service(*, user: User, sale_id: int, html: str) -> SaleContract:
    contract = get_contract_service(user=user, sale_id=sale_id)
    if contract is None:
        raise ValidationError('Gere o contrato primeiro')
    html = clean_html(html)
    if not html.strip():
        raise ValidationError('O contrato não pode ficar vazio')
    contract.html, contract.updated_at = html, timezone.now()
    with transaction.atomic(), pghistory.context(user=user.pk):
        contract.save(update_fields=['html', 'updated_at'])
    return contract


# Templates (one default per company)

def list_templates_service(*, user: User):
    return ContractTemplate.objects.filter(company__in=list_companies_service(user=user)).select_related('company')


def _template(user: User, template_id: int) -> ContractTemplate:
    return list_templates_service(user=user).get(pk=template_id)


def _make_default(template: ContractTemplate) -> None:
    ContractTemplate.objects.filter(company_id=template.company_id, is_default=True).exclude(pk=template.pk).update(is_default=False)
    template.is_default = True
    template.save(update_fields=['is_default'])


def create_template_service(*, user: User, name: str, company_id: int, html: str = '', is_default: bool = False) -> ContractTemplate:
    company = list_companies_service(user=user).get(pk=company_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        template = ContractTemplate.objects.create(
            name=name.strip(), company=company, html=clean_html(html), created_by=user, updated_by=user)
        if is_default or not ContractTemplate.objects.filter(company=company, is_default=True).exists():
            _make_default(template)
    return template


def update_template_service(*, user: User, template_id: int, **fields) -> ContractTemplate:
    template = _template(user, template_id)
    is_default = fields.pop('is_default', None)
    if 'name' in fields:
        fields['name'] = fields['name'].strip()
    if 'html' in fields:
        fields['html'] = clean_html(fields['html'])
    for field, value in fields.items():
        setattr(template, field, value)
    template.updated_by = user
    with transaction.atomic(), pghistory.context(user=user.pk):
        template.save(update_fields=[*fields, 'updated_by', 'updated_at'])
        if is_default:
            _make_default(template)
        elif is_default is False and template.is_default:
            raise ValidationError('Escolha outro modelo como padrão')
    return template


def duplicate_template_service(*, user: User, template_id: int) -> ContractTemplate:
    template = _template(user, template_id)
    return create_template_service(user=user, name=f'{template.name} (cópia)'[:120], company_id=template.company_id, html=template.html)


def delete_template_service(*, user: User, template_id: int) -> None:
    template = _template(user, template_id)
    with transaction.atomic(), pghistory.context(user=user.pk):
        template.delete()
        if template.is_default and (other := ContractTemplate.objects.filter(company_id=template.company_id).first()):
            _make_default(other)


def import_docx_service(*, user: User, company_id: int, file) -> ContractTemplate:
    """A .docx (untrusted) converted to HTML, images inline, then sanitized, as a new template."""
    if not file.name.lower().endswith('.docx'):
        raise ValidationError('Envie um arquivo .docx')
    if not file.size or file.size > MAX_DOCX_SIZE:
        raise ValidationError(f'Arquivo inválido (máx. {MAX_DOCX_SIZE // (1024 * 1024)} MB)')
    try:
        converted = mammoth.convert_to_html(file, style_map='u => u').value
    except Exception:  # not a zip / not a Word document
        raise ValidationError('Não foi possível ler o arquivo .docx')
    cleaned = clean_html(converted)
    if not cleaned.strip():
        raise ValidationError('O arquivo está vazio')
    return create_template_service(user=user, name=Path(file.name).stem[:120], company_id=company_id, html=cleaned)


# Every generated contract, with where it stands on the signature

def list_contracts_service(*, user: User, company_id=None, status=None, search: str | None = None):
    qs = SaleContract.objects.filter(sale__in=_sales_for(user)).select_related(
        'sale__contact', 'sale__company', 'sale__contract_signature', 'template').annotate(
        status=Coalesce(F('sale__contract_signature__status'), Value('draft')))  # draft = generated, not sent
    if company_id:
        qs = qs.filter(sale__company_id__in=company_id)
    if status:
        qs = qs.filter(status__in=status)
    if search:
        qs = qs.filter(Q(sale__contact__name__icontains=search) | Q(sale__contact__company_name__icontains=search))
    return qs.order_by('-generated_at', '-id')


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


# Signers: the customer (contact and partners with an e-mail), then the company's contractor and witnesses

@dataclass
class Signer:
    key: str
    role: str  # client | contractor | witness
    name: str
    document: str  # label shown under the name, '' when unknown
    email: str
    phone: str = ''
    selfie: bool = False
    email_code: bool = False


ROLE_LABEL = {'client': 'CONTRATANTE', 'contractor': 'CONTRATADO', 'witness': 'TESTEMUNHA'}
QUALIFICATION = {'client': 'Contratante', 'contractor': 'Contratado', 'witness': 'Testemunha'}


def signers_of(sale) -> list[Signer]:
    company, contact = sale.company, sale.contact
    signers = []
    # A company client signs through its partners (with an e-mail); a person (or a company without them) signs itself
    partners = list(contact.partners.exclude(email='')) if contact and len(contact.document) == 14 else []
    signers += [Signer(f'client-{p.pk}', 'client', p.name, f'CPF {_cpf(p.cpf)}', p.email, p.phone,
                       company.contract_client_selfie, company.contract_client_email_code) for p in partners]
    if contact and not partners:
        document = {14: f'CNPJ {_cnpj(contact.document)}', 11: f'CPF {_cpf(contact.document)}'}.get(len(contact.document), '')
        signers.append(Signer('client-0', 'client', contact.name, document, contact.email, contact.phone,
                              company.contract_client_selfie, company.contract_client_email_code))
    for signer in company.contract_signers.order_by('role', 'order', 'id'):  # contractor first
        signers.append(Signer(f'{signer.role}-{signer.pk}', signer.role, signer.name, f'CPF {_cpf(signer.cpf)}' if signer.cpf else '',
                              signer.email, signer.phone, signer.require_selfie, signer.email_code))
    return signers


def _sign_block(signer: Signer) -> str:
    document = f'<p>{html.escape(signer.document)}</p>' if signer.document else ''
    return (f'<div class="sign"><div class="sig-area" data-signer="{signer.key}"></div><div class="rule"></div>'
            f'<p><b>{ROLE_LABEL[signer.role]}</b></p><p>{html.escape(signer.name)}</p>{document}</div>')


def _signature_blocks(signers: list[Signer]) -> dict[str, str]:
    blocks = {}
    for key, role in SIGNATURE_BLOCKS.items():
        boxes = ''.join(_sign_block(s) for s in signers if s.role == role)
        blocks[key] = f'<div class="signs">{boxes}</div>' if boxes else ''
    return blocks


# PDF: fixed page, fonts, footer and signature boxes; the template and the draft are only the body

_FONTS = [(DATA / f'Mulish-{style}.ttf', weight, 'italic' if 'talic' in style else 'normal')
          for style, weight in (('regular', 400), ('bold', 700), ('italic', 400), ('boldItalic', 700))]
_FONT_CSS = ''.join(f'@font-face {{ font-family: Mulish; font-weight: {weight}; font-style: {slant}; '
                    f'src: url({path.as_uri()}); }}' for path, weight, slant in _FONTS)
_ALLOWED_FILES = {path.as_uri() for path, *_ in _FONTS}
_LOGO = 'data:image/png;base64,' + base64.b64encode((DATA / 'contract_logo.png').read_bytes()).decode()
_PRINT_CSS = '''
@page { size: A4; margin: 25.4mm 25.4mm 36mm;
  @bottom-center { content: element(foot); vertical-align: top; }
  @bottom-right { content: counter(page); font: 8pt Mulish, sans-serif; vertical-align: bottom; } }
body { font: 12pt/1.15 Mulish, "DejaVu Sans", sans-serif; text-align: justify; color: #000; }
h1 { font-size: 14pt; text-align: center; margin: 6pt 0 12pt; }
h2 { font-size: 12pt; margin: 16pt 0 6pt; break-after: avoid; }
h3, h4 { font-size: 12pt; margin: 12pt 0 6pt; break-after: avoid; }
p { margin: 6pt 0; }
img { max-width: 100%; }
ul { margin: 6pt 0; padding-left: 22pt; }
ul li { margin: 2pt 0; }
li > p { margin: 0; }
ol { list-style: none; counter-reset: l; margin: 6pt 0; padding-left: 22pt; }
ol li { counter-increment: l; margin: 3pt 0; }
ol li::before { content: counter(l, lower-alpha) ") "; }
ol li > p:first-child { display: inline; }
.signs { margin-top: 12pt; text-align: left; }
.sign { display: inline-block; width: 46%; vertical-align: top; margin: 12pt 3% 0 0; break-inside: avoid; }
.sign p { margin: 0; text-align: left; font-size: 10pt; }
.sig-area { width: 160px; height: 92px; }
.sign .rule { border-top: 1px solid #000; margin-bottom: 3pt; }
.foot { position: running(foot); text-align: center; font-size: 9pt; }
.foot img { height: 22pt; }
.foot .rule { border-top: 1px solid #000; margin: 4pt 0; }
.foot p { margin: 0; text-align: center; }
'''


class _LocalFetcher(URLFetcher):
    """The draft is user-editable HTML: only inline (data:) images and our own fonts load, never the network or disk."""

    def fetch(self, url, headers=None):
        if not (url.startswith('data:') or url in _ALLOWED_FILES):
            raise URLFetchingError(f'external resource blocked: {url}')
        return super().fetch(url, headers)


def _positions(document) -> dict[str, dict]:
    """Where each signature box landed, as ZapSign wants it: page (from 0) and % of the page from its left/bottom edge."""
    found = {}
    for number, page in enumerate(document.pages):
        box = page._page_box
        for node in box.descendants():
            key = node.element.get('data-signer') if node.element is not None and node.element_tag == 'div' else None
            if key and key not in found:
                width, height = box.margin_width(), box.margin_height()
                found[key] = {'page': number, 'left': node.border_box_x() / width * 100, 'width': node.border_width() / width * 100,
                              'bottom': (height - node.border_box_y() - node.border_height()) / height * 100,
                              'height': node.border_height() / height * 100}
    return found


def render_contract(contract: SaleContract) -> tuple[bytes, dict[str, dict]]:
    """The PDF of the draft and the position of each signature box in it (keys of `signers_of`)."""
    sale = contract.sale
    body = _fill(contract.html, _signature_blocks(signers_of(sale)))
    foot = f'<div class="foot"><img src="{_LOGO}" alt=""><div class="rule"></div><p>CNPJ {_cnpj(sale.company.cnpj)}</p></div>'
    fetcher = _LocalFetcher(allowed_protocols=('data', 'file'))
    fonts = FontConfiguration()
    document = HTML(string=f'<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8"></head><body>{foot}{body}</body></html>',
                    url_fetcher=fetcher).render(
        stylesheets=[CSS(string=_FONT_CSS + _PRINT_CSS, url_fetcher=fetcher, font_config=fonts)], font_config=fonts)
    return document.write_pdf(), _positions(document)


def contract_pdf(contract: SaleContract) -> bytes:
    return render_contract(contract)[0]
