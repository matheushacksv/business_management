"""Read-only tools of the admin assistant (phase 1). Each one calls the same services the screens use, scoped by the
user's companies, and returns plain data plus `link`s to the screen showing it. Nothing here writes."""

import calendar
import datetime as dt
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from apps.dunning.services import _cards_for
from apps.finance.models import Contact
from apps.finance.selectors import cash_flow_selector, dre_selector
from apps.finance.services import list_transactions_service
from apps.sales.services import list_sales_service
from apps.users.models import User

LIMIT = 50  # rows per answer: the link opens the full list


def _money(v) -> str:
    return f'{Decimal(v or 0):.2f}'


def search_customers(user: User, text: str) -> dict:
    words = text.strip()
    qs = Contact.objects.filter(Q(name__icontains=words) | Q(company_name__icontains=words) | Q(document__icontains=words)
                                | Q(email__icontains=words))[:15]
    return {'customers': [{'id': c.pk, 'name': c.name, 'company_name': c.company_name, 'document': c.document,
                           'kind': c.kind, 'link': f'/registers/contacts/{c.pk}'} for c in qs]}


def list_transactions(user: User, contact_id: int | None = None, status: list[str] | None = None,
                      type: str | None = None, date_from: str | None = None, date_to: str | None = None,
                      search: str | None = None) -> dict:
    filters = {'contact_id': [contact_id] if contact_id else None, 'status': status or None, 'type': [type] if type else None,
               'date_from': date_from, 'date_to': date_to, 'search': search}
    qs = list_transactions_service(user=user, ordering='date', **filters)
    rows = list(qs[:LIMIT + 1])
    legal = lambda t: t.status == 'planned' and t.collection_case_id and not t.agreement_installment  # noqa: E731
    query = '&'.join(f'{k}={v}' for k, v in (('date_from', date_from), ('date_to', date_to), ('type', type),
                                               ('search', search)) if v) + ''.join(f'&status={s}' for s in status or [])
    return {
        'total_count': qs.count(),
        'shown': min(len(rows), LIMIT),
        'transactions': [{
            'id': t.pk, 'date': t.date, 'amount': _money(t.amount), 'type': t.type,
            'status': 'legal' if legal(t) else t.status, 'customer': t.contact.name if t.contact else None,
            'company': t.company.name, 'subgroup': t.subgroup.name, 'reference': t.reference,
            'payment_method': t.account.name if t.account else None, 'notes': t.notes[:200],
            'link': f'/transactions?transaction={t.pk}',
        } for t in rows[:LIMIT]],
        'list_link': f'/transactions?{query.lstrip("&")}' if not contact_id else f'/registers/contacts/{contact_id}',
    }


def month_summary(user: User, year: int, month: int) -> dict:
    """DRE of the month (realized + planned, legal-suspended installments out) and the cash balance at its end."""
    lines = {line['key']: line['months'][month - 1] for line in dre_selector(user=user, year=year)['lines']}
    last = dt.date(year, month, calendar.monthrange(year, month)[1])
    cash = cash_flow_selector(user=user, start=dt.date(year, month, 1), end=min(last, timezone.localdate()),
                              granularity='month', status=['realized'])
    costs = sum(Decimal(lines.get(k, 0)) for k in ('group:variable_costs', 'group:fixed_costs', 'group:non_operating_expenses'))
    return {
        'operating_revenue': _money(lines.get('group:operating_revenue')), 'variable_costs': _money(lines.get('group:variable_costs')),
        'fixed_costs': _money(lines.get('group:fixed_costs')), 'non_operating_expenses': _money(lines.get('group:non_operating_expenses')),
        'costs_total': _money(costs), 'net_result': _money(lines.get('net_result')), 'cash_balance_now': _money(cash['closing']),
        'link': f'/reports/dre?year={year}',
    }


def dunning_cards(user: User, contact_id: int | None = None, only_open: bool = True) -> dict:
    qs = _cards_for(user, timezone.localdate()).select_related('stage')
    if only_open:
        qs = qs.filter(closed_at__isnull=True)
    if contact_id:
        qs = qs.filter(contact_id=contact_id)
    return {'cards': [{
        'id': c.pk, 'customer': c.contact.name, 'company': c.company.name, 'stage': c.stage.name,
        'overdue_amount': _money(c.overdue_amount), 'overdue_installments': c.overdue_count, 'late_since': c.overdue_since,
        'next_activity': c.next_activity, 'next_activity_title': c.next_activity_title, 'court_agreement': c.agreement,
        'outcome': c.outcome, 'assignee': c.assignee.name if c.assignee else None, 'link': f'/dunning?card={c.pk}',
    } for c in qs[:LIMIT]]}


def customer_sales(user: User, contact_id: int) -> dict:
    sales = list_sales_service(user=user, contact_id=[contact_id]).order_by('-date')[:LIMIT]
    return {'sales': [{
        'id': s.pk, 'date': s.date, 'amount': _money(s.amount), 'received': _money(s.received_amount),
        'scheduled': _money(s.scheduled_amount), 'status': s.status, 'company': s.company.name,
        'product': s.product.name if s.product else None, 'seller': s.salesperson.name if s.salesperson else None,
        'link': f'/sales?sale={s.pk}',
    } for s in sales]}


HANDLERS = {
    'search_customers': search_customers, 'list_transactions': list_transactions, 'month_summary': month_summary,
    'dunning_cards': dunning_cards, 'customer_sales': customer_sales,
}

DEFINITIONS = [
    {'name': 'search_customers', 'description': 'Busca clientes/fornecedores por nome, razão social, CPF/CNPJ ou e-mail. '
     'Use antes das outras ferramentas quando o usuário citar um cliente pelo nome.',
     'input_schema': {'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text']}},
    {'name': 'list_transactions', 'description': 'Lista lançamentos (parcelas a receber, contas a pagar, recebimentos e '
     'pagamentos), em ordem de data. status: planned = previsto, realized = realizado/pago, legal = suspenso no jurídico. '
     'type: inflow = entrada, outflow = saída. Datas no formato AAAA-MM-DD.',
     'input_schema': {'type': 'object', 'properties': {
         'contact_id': {'type': 'integer'},
         'status': {'type': 'array', 'items': {'type': 'string', 'enum': ['planned', 'realized', 'legal']}},
         'type': {'type': 'string', 'enum': ['inflow', 'outflow']},
         'date_from': {'type': 'string'}, 'date_to': {'type': 'string'}, 'search': {'type': 'string'}}}},
    {'name': 'month_summary', 'description': 'Resumo de um mês: receita operacional, custos (variáveis, fixos, despesas não '
     'operacionais), resultado líquido (realizado + previsto, como o DRE) e saldo em caixa atual.',
     'input_schema': {'type': 'object', 'properties': {'year': {'type': 'integer'}, 'month': {'type': 'integer'}},
                      'required': ['year', 'month']}},
    {'name': 'dunning_cards', 'description': 'Cards do funil de cobrança (clientes em atraso): etapa, valor em atraso, '
     'próxima atividade, acordo judicial. Sem contact_id lista todos os abertos.',
     'input_schema': {'type': 'object', 'properties': {'contact_id': {'type': 'integer'}, 'only_open': {'type': 'boolean'}}}},
    {'name': 'customer_sales', 'description': 'Vendas (contratos) de um cliente com valor, quanto já recebeu e quanto está '
     'programado.', 'input_schema': {'type': 'object', 'properties': {'contact_id': {'type': 'integer'}},
                                       'required': ['contact_id']}},
]
