"""Monthly commission statement as PDF (WeasyPrint). Layout: templates/sales/statement.html."""
import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from django.template.loader import render_to_string
from django.utils import timezone
from weasyprint import HTML
from weasyprint.urls import URLFetchingError

from apps.sales.services import commission_amount, tax_rate_for

MONTHS = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
          'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro']
ZERO = Decimal('0')
CENT = Decimal('0.01')
THOUSANDTH = Decimal('0.001')


def _pt(text: str) -> str:
    # en-US separators to pt-BR: 1,234.56 -> 1.234,56
    return text.translate(str.maketrans(',.', '.,'))


def money(value: Decimal) -> str:
    cents = value.quantize(CENT, ROUND_HALF_UP)
    sign = '-' if cents < 0 else ''
    return f'{sign}R$ {_pt(f"{abs(cents):,.2f}")}'


def number(value: Decimal) -> str:
    # like Number(x).toLocaleString('pt-BR'): up to 3 decimals, no trailing zeros
    return _pt(f'{value.quantize(THOUSANDTH, ROUND_HALF_UP):,.3f}'.rstrip('0').rstrip('.'))


def _date(day: dt.date) -> str:
    return f'{day:%d/%m/%Y}'


def _month(day: dt.date) -> str:
    return f'{day:%m/%Y}'


def _rule(c) -> str:
    if c.percent is None:
        return 'valor fixo'
    return f'{number(c.percent)}% de {money(c.sale.amount)} − {number(tax_rate_for(c))}% imp.'


def _row(c, amount: Decimal) -> dict:
    contact = c.sale.contact
    title = contact.name if contact else None
    if title is None:
        title = f'Venda #{c.sale_id}'
    if c.description:
        title += f' · {c.description}'
    return {'title': title, 'company_name': c.sale.company.name, 'sale_date': _date(c.sale.date),
            'rule': _rule(c), 'amount': money(amount)}


def _context(statement: dict) -> dict:
    today = timezone.localdate()
    salary = statement['salary'] or ZERO
    adjustments_total = sum((a.amount for a in statement['adjustments']), ZERO)

    # same grouping as StatementSheet.vue: kinds in the order they first appear
    by_kind: dict[str, list] = {}
    for c in statement['commissions']:
        by_kind.setdefault(c.kind, []).append(c)
    groups, commissions_total = [], ZERO
    for rows in by_kind.values():
        amounts = [commission_amount(c) for c in rows]
        total = sum(amounts, ZERO)
        commissions_total += total
        groups.append({'label': rows[0].get_kind_display(),
                       'rows': [_row(c, amount) for c, amount in zip(rows, amounts)],
                       'total': money(total)})

    name = statement['salesperson'].name
    sales_month = statement['sales_month']
    return {
        'name': name,
        'name_upper': name.upper(),
        'month_label': _month(statement['month']),
        'sales_month_label': _month(sales_month),
        'long_sales_month': f'{MONTHS[sales_month.month - 1]} de {sales_month.year}',
        'today': f'{today:%d} de {MONTHS[today.month - 1]} de {today.year}',
        'salary': money(salary),
        'adjustments': [{'description': a.description, 'amount': money(a.amount)} for a in statement['adjustments']],
        'adjustments_total': money(adjustments_total),
        'groups': groups,
        'commissions_total': money(commissions_total),
        'total': money(salary + adjustments_total + commissions_total),
    }


def _refuse_fetch(url, *args, **kwargs):
    # ponytail: the template is self-contained (inline CSS, no images); nothing may be loaded from outside
    raise URLFetchingError(f'external resource blocked: {url}')


def statement_pdf(statement: dict) -> bytes:
    html = render_to_string('sales/statement.html', _context(statement))
    return HTML(string=html, url_fetcher=_refuse_fetch).write_pdf()
