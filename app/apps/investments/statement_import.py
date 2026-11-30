"""C6 Bank "Extrato de Aplicações de Cliente" (PDF) → investments and their movements.

One investment per company + title (e.g. "CDBPO 102% CDICETIP"), found again on the next statements.
The first import opens it with the previous balance as an application; then applications, redemptions
(gross: the balance drops by it; IR/IOF go to the notes) and the final balance, so the yield comes out
of the position like a balance typed by hand. Days already imported are skipped: importing the same
statement twice changes nothing. No cash legs: the money movements come from the bank account statement.
"""

import datetime as dt
import re
import unicodedata
from decimal import Decimal
from io import BytesIO

import pghistory
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max

from apps.companies.services import list_companies_service
from apps.investments.models import Investment, InvestmentKind, Movement, MovementKind
from apps.investments.services import position
from apps.users.models import User

INSTITUTION = 'C6 Bank'
MAX_SIZE = 10 * 1024 * 1024
# date + 10 amounts: previous balance, application, yield, redemption, IR, IOF, difference, final balance, IR/IOF balances
ROW = re.compile(r'^(\d{2}/\d{2}/\d{4})((?:\s+-?[\d.]+,\d{2}){10})$')
FIELDS = ('previous', 'applied', 'yield', 'redeemed', 'ir', 'iof', 'difference', 'final')


def parse_applications_text(text: str) -> tuple[str, dict[str, list[dict]]]:
    """(client name, rows per title in date order)."""
    client, title, titles = '', None, {}
    for raw in text.splitlines():
        line = ' '.join(raw.split())
        if line.startswith('Cliente:') and not client:
            client = line.removeprefix('Cliente:').strip()
        elif line.startswith('Título:'):
            title = line.removeprefix('Título:').strip()
        elif title and (m := ROW.match(line)):
            values = [Decimal(v.replace('.', '').replace(',', '.')) for v in m.group(2).split()]  # 1.234,56 / -0,01
            titles.setdefault(title, []).append(
                {'date': dt.datetime.strptime(m.group(1), '%d/%m/%Y').date(), **dict(zip(FIELDS, values))})
    return client, titles


def _read(file) -> tuple[str, dict[str, list[dict]]]:
    from pypdf import PdfReader
    if file.size and file.size > MAX_SIZE:
        raise ValidationError('Arquivo maior que 10 MB')
    try:
        text = '\n'.join(p.extract_text(extraction_mode='layout') for p in PdfReader(BytesIO(file.read())).pages)
    except Exception:  # pypdf raises many types on broken files
        raise ValidationError('Não foi possível ler o PDF')
    client, titles = parse_applications_text(text)
    if not client or not titles:
        raise ValidationError('Extrato não reconhecido: use o "Extrato de Aplicações" do C6 Bank')
    return client, titles


def _key(name: str) -> str:
    """"O HENRIQUECEDOR LTDA" and "OHenriquecedor LTDA" are the same company."""
    plain = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode()
    return re.sub(r'[^A-Z0-9]', '', plain.upper())


def _import_title(company, title: str, rows: list[dict]) -> dict:
    inv, created = Investment.objects.get_or_create(
        company=company, institution=INSTITUTION, description=title,
        defaults={'kind': InvestmentKind.CDB if 'CDB' in title.upper() or 'CBO' in title.upper() else InvestmentKind.OTHER},
    )
    last = inv.movements.aggregate(last=Max('date'))['last']  # type:ignore
    new = [r for r in rows if last is None or r['date'] > last]
    warning = None
    movements: list[Movement] = []

    def add(day, kind, amount, notes=''):
        movements.append(Movement(investment=inv, date=day, kind=kind, amount=amount, notes=notes))

    if new:
        first = new[0]
        if last is None:
            if first['previous'] > 0:
                add(first['date'] - dt.timedelta(days=1), MovementKind.APPLICATION, first['previous'], 'Saldo anterior ao extrato')
        elif abs(position(inv)['balance'] - first['previous']) > Decimal('0.05'):
            warning = f'{title}: saldo anterior do extrato ({first["previous"]}) diferente do saldo no sistema'
        for r in new:
            if r['applied'] > 0:
                add(r['date'], MovementKind.APPLICATION, r['applied'])
            if r['redeemed'] > 0:  # balance right before it, so the redemption never exceeds the position
                add(r['date'], MovementKind.BALANCE, r['previous'] + r['applied'] + r['yield'])
                add(r['date'], MovementKind.REDEMPTION, r['redeemed'], f'IR R$ {r["ir"]} · IOF R$ {r["iof"]}')
        add(new[-1]['date'], MovementKind.BALANCE, new[-1]['final'])
        Movement.objects.bulk_create(movements)
    return {'title': title, 'investment_id': inv.pk, 'created': created, 'movements': len(movements),
            'balance': rows[-1]['final'], 'warning': warning}


def import_statements_service(*, user: User, files: list) -> list[dict]:
    """Each file on its own: a bad file reports its error and the others still import."""
    companies = {_key(c.name): c for c in list_companies_service(user=user)}
    results = []
    for file in files:
        result = {'file': file.name, 'company': None, 'titles': [], 'error': None}
        try:
            client, titles = _read(file)
            company = companies.get(_key(client))
            if company is None:
                raise ValidationError(f'Empresa "{client}" não encontrada entre as suas empresas')
            result['company'] = company.name
            with transaction.atomic(), pghistory.context(user=user.pk, source='investment_statement'):
                result['titles'] = [_import_title(company, title, rows) for title, rows in titles.items()]
        except ValidationError as e:
            result['error'] = '; '.join(e.messages)
        results.append(result)
    return results
