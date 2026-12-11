"""Read-only tools of the admin assistant. Each one calls the same services/selectors the screens use, scoped by the
user's companies, and returns plain data plus `link`s to the screen showing it. Nothing here writes."""

import calendar
import datetime as dt
from decimal import Decimal
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import TARGETS as AUDIT_TARGETS, activity_feed_service, object_history_service, serialize_events
from apps.dunning.history import customer_timeline_service
from apps.dunning.services import _cards_for
from apps.finance.models import Contact, InvoiceKind, Transaction, TransactionStatus, TransactionType
from apps.finance.selectors import cash_flow_selector, dre_selector
from apps.finance.services import get_transaction_service, list_transactions_service, pending_invoices_service
from apps.integrations.asaas import _label
from apps.integrations.models import WebhookEvent
from apps.investments.models import Holder
from apps.investments.services import list_investments_service
from apps.legal.models import CollectionCase
from apps.legal.services import checklist_service, list_cases_service
from apps.sales.services import commission_amount, list_commissions_service, list_sales_service
from apps.tasks.models import Priority
from apps.tasks.services import list_tasks_service
from apps.users.models import User

LIMIT = 50  # rows per answer: the link opens the full list
INVOICE_REASONS = ('pending', 'all', 'issued', 'missing_invoice', 'missing_attachment', 'done', 'error')
COMMISSION_STATUSES = ('planned', 'pending', 'paid')


def _money(v) -> str:
    return f'{Decimal(v or 0):.2f}'


def _parse_date(value: str | None, field: str) -> dt.date | None:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError as e:
        raise ValidationError(f'{field} inválida: use o formato AAAA-MM-DD') from e


def _parse_month(value: str) -> dt.date:
    raw = value.strip()
    try:
        return dt.date.fromisoformat(f'{raw}-01' if len(raw) == 7 else raw).replace(day=1)
    except ValueError as e:
        raise ValidationError('Mês inválido: use o formato AAAA-MM') from e


def _plain(value):
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _url(path: str, **params) -> str:
    query = urlencode({k: v for k, v in params.items() if v is not None and v != ''})
    return f'{path}?{query}' if query else path


def search_customers(user: User, text: str) -> dict:
    words = text.strip()
    qs = Contact.objects.filter(Q(name__icontains=words) | Q(company_name__icontains=words) | Q(document__icontains=words)
                                | Q(email__icontains=words))[:15]
    return {'customers': [{'id': c.pk, 'name': c.name, 'company_name': c.company_name, 'document': c.document,
                           'kind': c.kind, 'link': f'/registers/contacts/{c.pk}'} for c in qs]}


def list_transactions(user: User, contact_id: int | None = None, status: list[str] | None = None,
                      type: str | None = None, date_from: str | None = None, date_to: str | None = None,
                      search: str | None = None, invoice: list[str] | None = None) -> dict:
    filters = {'contact_id': [contact_id] if contact_id else None, 'status': status or None, 'type': [type] if type else None,
               'date_from': date_from, 'date_to': date_to, 'search': search, 'invoice': invoice or None}
    qs = list_transactions_service(user=user, ordering='date', **filters)
    rows = list(qs[:LIMIT + 1])
    legal = lambda t: t.status == 'planned' and t.collection_case_id and not t.agreement_installment  # noqa: E731
    query = '&'.join(f'{k}={v}' for k, v in (('date_from', date_from), ('date_to', date_to), ('type', type),
                                               ('search', search)) if v) + ''.join(f'&status={s}' for s in status or []) \
        + ''.join(f'&invoice={i}' for i in invoice or [])
    return {
        'total_count': qs.count(),
        'shown': min(len(rows), LIMIT),
        'transactions': [{
            'id': t.pk, 'date': t.date.isoformat(), 'amount': _money(t.amount), 'type': t.type,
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
        'overdue_amount': _money(c.overdue_amount), 'overdue_installments': c.overdue_count,
        'late_since': c.overdue_since.isoformat(),
        'next_activity': c.next_activity.isoformat() if c.next_activity else None,
        'next_activity_title': c.next_activity_title, 'court_agreement': c.agreement,
        'outcome': c.outcome, 'assignee': c.assignee.name if c.assignee else None, 'link': f'/dunning?card={c.pk}',
    } for c in qs[:LIMIT]]}


def customer_sales(user: User, contact_id: int) -> dict:
    sales = list_sales_service(user=user, contact_id=[contact_id]).order_by('-date')[:LIMIT]
    return {'sales': [{
        'id': s.pk, 'date': s.date.isoformat(), 'amount': _money(s.amount), 'received': _money(s.received_amount),
        'scheduled': _money(s.scheduled_amount), 'status': s.status, 'company': s.company.name,
        'product': s.product.name if s.product else None, 'seller': s.salesperson.name if s.salesperson else None,
        'link': f'/sales?sale={s.pk}',
    } for s in sales]}


def _case_due_amount(case: CollectionCase) -> Decimal:
    if case.closed_at or case.stage.requires_agreement or case.open_amount:
        return case.open_amount
    if case.received_amount:
        return case.defaulted_amount
    if case.proposal_amount is not None and case.paid_amount is not None:
        return max(case.proposal_amount - case.paid_amount, Decimal('0'))
    return case.defaulted_amount


def legal_cases(user: User, contact_id: int | None = None, only_open: bool = True) -> dict:
    qs = list_cases_service(user=user, contact_id=contact_id)
    if only_open:
        qs = qs.filter(closed_at__isnull=True)
    cases = list(qs[:LIMIT])
    next_due: dict[int, Transaction] = {}
    if cases:
        upcoming = Transaction.objects.filter(
            collection_case_id__in=[c.pk for c in cases], type=TransactionType.INFLOW,
            status=TransactionStatus.PLANNED, agreement_installment=True,
        ).order_by('date', 'id')
        for tx in upcoming:
            next_due.setdefault(tx.collection_case_id, tx)  # type:ignore[arg-type]
    rows = []
    for c in cases:
        nxt = next_due.get(c.pk)
        items = checklist_service(user=user, case_id=c.pk, case=c)
        rows.append({
            'id': c.pk, 'customer': c.contact.name, 'company': c.company.name, 'stage': c.stage.name,
            'due_amount': _money(_case_due_amount(c)), 'open_amount': _money(c.open_amount),
            'received_amount': _money(c.received_amount), 'defaulted_amount': _money(c.defaulted_amount),
            'process_number': c.process_number or None,
            'responsible': (c.responsible.name or c.responsible.email) if c.responsible else None,
            'closed_at': c.closed_at.isoformat() if c.closed_at else None,
            'unrecoverable_at': c.unrecoverable_at.isoformat() if c.unrecoverable_at else None,
            'next_installment_date': nxt.date.isoformat() if nxt else None,
            'next_installment_amount': _money(nxt.amount) if nxt else None,
            'checklist_done': sum(1 for i in items if i['done']),
            'checklist_total': len(items),
            'checklist_pending': [i['label'] for i in items if not i['done']],
            'link': f'/legal?case={c.pk}',
        })
    return {'total_count': qs.count(), 'shown': len(rows), 'cases': rows, 'list_link': '/legal'}


def commissions(user: User, month: str, salesperson_id: int | None = None, status: str | None = None) -> dict:
    month_date = _parse_month(month)
    if status is not None and status not in COMMISSION_STATUSES:
        raise ValidationError('status inválido: use planned, pending ou paid')
    items = list(list_commissions_service(
        user=user, month=month_date, salesperson_id=[salesperson_id] if salesperson_id else None, status=status,
    ))
    by_person: dict[int, dict] = {}
    rows = []
    grand_total = Decimal('0')
    for c in items:
        amt = commission_amount(c)
        grand_total += amt
        entry = by_person.setdefault(c.salesperson_id, {  # type:ignore[attr-defined]
            'salesperson_id': c.salesperson_id, 'salesperson': c.salesperson.name, 'count': 0, 'total': Decimal('0'),
        })
        entry['count'] += 1
        entry['total'] += amt
        if len(rows) < LIMIT:
            c_status = 'paid' if c.payment_id is not None else ('planned' if c.first_payment is None else 'pending')  # type:ignore[attr-defined]
            rows.append({
                'id': c.pk, 'salesperson_id': c.salesperson_id, 'salesperson': c.salesperson.name,  # type:ignore[attr-defined]
                'sale_id': c.sale_id, 'sale_date': c.ref_date.isoformat(),  # type:ignore[attr-defined]
                'customer': (c.sale.contact.name if c.sale.contact else None) if c.sale_id else c.description,  # type:ignore[attr-defined]
                'company': c.owner.name,  # type:ignore[attr-defined]
                'kind': c.kind, 'amount': _money(amt), 'status': c_status,
                'paid_on': c.payment.date.isoformat() if c.payment else None,
                'link': f'/sales?sale={c.sale_id}' if c.sale_id else '/sales/commissions',  # type:ignore[attr-defined]
            })
    return {
        'month': month_date.strftime('%Y-%m'),
        'total_count': len(items),
        'shown': len(rows),
        'grand_total': _money(grand_total),
        'totals_by_professional': [
            {**v, 'total': _money(v['total'])} for v in by_person.values()
        ],
        'commissions': rows,
        'link': _url('/sales/commissions', month=month_date.strftime('%Y-%m'),
                     salesperson_id=salesperson_id, status=status),
    }


def invoices_pending(user: User, company_id: int | None = None, date_from: str | None = None,
                     date_to: str | None = None, reason: str | None = None, direction: str | None = None,
                     kind: str | None = None, transaction_status: str | None = None) -> dict:
    if reason is not None and reason not in INVOICE_REASONS:
        raise ValidationError(f'reason inválido: use {", ".join(INVOICE_REASONS)}')
    if direction not in (None, 'issue', 'receive') or kind not in (None, *InvoiceKind.values):
        raise ValidationError('direction: issue|receive; kind: service|product')
    if transaction_status not in (None, 'realized', 'planned', 'all'):
        raise ValidationError('transaction_status: realized|planned|all')
    df = _parse_date(date_from, 'date_from')
    dt_ = _parse_date(date_to, 'date_to')
    qs = pending_invoices_service(
        user=user, company_id=[company_id] if company_id else None, date_from=df, date_to=dt_, reason=reason,
        direction=direction, kind=kind, transaction_status=transaction_status,
    )
    rows = list(qs.select_related('transaction__series')[:LIMIT])
    return {
        'total_count': qs.count(),
        'shown': len(rows),
        'missing_invoice_count': qs.filter(pending_reason='missing_invoice').count(),
        'missing_attachment_count': qs.filter(pending_reason='missing_attachment').count(),
        'invoices': [{
            'id': inv.pk, 'transaction_id': inv.transaction_id, 'kind': inv.kind, 'direction': inv.direction,  # type:ignore[attr-defined]
            'pending_reason': inv.pending_reason, 'done': inv.done, 'number': inv.number or None,  # type:ignore[attr-defined]
            'sent': bool(inv.asaas_id or inv.bling_id) and not inv.error,  # already sent to Asaas/Bling, awaiting authorization
            'error': inv.error or None,  # the last issuing failed: fix the cause and issue again
            'transaction_ref': _label(inv.transaction),
            'transaction_status': inv.transaction.status,
            'issue_date': inv.issue_date.isoformat() if inv.issue_date else None,
            'transaction_date': inv.transaction.date.isoformat(),
            'transaction_amount': _money(inv.transaction.amount),
            'customer': inv.transaction.contact.name if inv.transaction.contact else None,
            'company': inv.transaction.company.name,
            'link': f'/transactions?transaction={inv.transaction_id}',  # type:ignore[attr-defined]
        } for inv in rows],
        'list_link': _url('/invoices', reason=reason or 'pending', company_id=company_id, direction=direction, kind=kind,
                          transaction_status=transaction_status,
                          date_from=df.isoformat() if df else None, date_to=dt_.isoformat() if dt_ else None),
    }


def cash_projection(user: User, days: int = 30, granularity: str = 'week', company_id: int | None = None) -> dict:
    if not 1 <= days <= 365:
        raise ValidationError('days deve estar entre 1 e 365')
    if granularity not in ('week', 'month'):
        raise ValidationError('granularity inválida: use week ou month')
    today = timezone.localdate()
    end = today + dt.timedelta(days=days)
    selector_granularity = 'day' if granularity == 'week' else 'month'
    flow = cash_flow_selector(
        user=user, start=today, end=end, granularity=selector_granularity,
        status=[TransactionStatus.PLANNED, TransactionStatus.REALIZED],
        company_id=[company_id] if company_id else None,
    )
    raw = flow['periods']
    if granularity == 'week':
        periods = []
        for i in range(0, len(raw), 7):
            chunk = raw[i:i + 7]
            periods.append({
                'period': chunk[0]['period'].isoformat(),
                'period_end': chunk[-1]['period'].isoformat(),
                'opening': _money(chunk[0]['opening']),
                'inflow': _money(sum((d['inflow'] for d in chunk), Decimal('0'))),
                'outflow': _money(sum((d['outflow'] for d in chunk), Decimal('0'))),
                'closing': _money(chunk[-1]['closing']),
            })
        periods = periods[:LIMIT]
    else:
        periods = [{
            'period': p['period'].isoformat(),
            'opening': _money(p['opening']),
            'inflow': _money(p['inflow']),
            'outflow': _money(p['outflow']),
            'closing': _money(p['closing']),
        } for p in raw[:LIMIT]]
    return {
        'start': today.isoformat(),
        'end': end.isoformat(),
        'days': days,
        'granularity': granularity,
        'opening': _money(flow['opening']),
        'closing': _money(flow['closing']),
        'total_inflow': _money(sum((p['inflow'] for p in raw), Decimal('0'))),
        'total_outflow': _money(sum((p['outflow'] for p in raw), Decimal('0'))),
        'periods': periods,
        'link': '/reports/cash-flow',
    }


def asaas_charge(user: User, transaction_id: int) -> dict:
    tx = get_transaction_service(user=user, transaction_id=transaction_id)
    if not tx.asaas_id:
        local_status = 'none'
    elif tx.status == TransactionStatus.REALIZED:
        local_status = 'paid'
    elif tx.date < timezone.localdate():
        local_status = 'overdue'
    else:
        local_status = 'pending'
    event = WebhookEvent.objects.filter(source='asaas', key=tx.asaas_id).order_by('-received_at', '-id').first() \
        if tx.asaas_id else None
    nfse = tx.invoices.filter(kind=InvoiceKind.SERVICE).first()
    return {
        'transaction_id': tx.pk,
        'customer': tx.contact.name if tx.contact else None,
        'company': tx.company.name,
        'date': tx.date.isoformat(),
        'amount': _money(tx.amount),
        'transaction_status': tx.status,
        'has_charge': bool(tx.asaas_id),
        'asaas_id': tx.asaas_id or None,
        'asaas_url': tx.asaas_url or None,
        'local_status': local_status,
        'last_webhook_event': event.payload.get('event') if event else None,
        'last_webhook_status': (event.payload.get('payment') or {}).get('status') if event else None,
        'last_webhook_at': event.received_at.isoformat() if event else None,
        'nfse_asaas_id': nfse.asaas_id or None if nfse else None,
        'nfse_done': nfse.done if nfse else None,
        'nfse_number': nfse.number or None if nfse else None,
        'link': f'/transactions?transaction={tx.pk}',
    }


def customer_history(user: User, contact_id: int) -> dict:
    contact = Contact.objects.get(pk=contact_id)
    items = customer_timeline_service(user=user, contact_id=contact_id)
    rows = []
    for item in items[:LIMIT]:
        row = {
            'at': item['at'].isoformat(),
            'kind': item['kind'],
            'title': item['title'],
            'text': (item.get('text') or '')[:300],
            'user': item.get('user_name'),
            'company': item.get('company_name'),
        }
        if item.get('promise_date'):
            row['promise_date'] = item['promise_date'].isoformat()
        if item.get('promise_amount') is not None:
            row['promise_amount'] = _money(item['promise_amount'])
        if 'answered' in item:
            row['answered'] = item['answered']
            row['duration'] = item.get('duration')
            if item.get('record_url'):
                row['record_url'] = item['record_url']
        rows.append(row)
    return {
        'contact_id': contact.pk,
        'customer': contact.name,
        'total_count': len(items),
        'shown': len(rows),
        'events': rows,
        'link': f'/registers/contacts/{contact.pk}',
    }


def _audit_link(target: str | None, target_id: int | None) -> str:
    if target == 'transaction' and target_id:
        return f'/transactions?transaction={target_id}'
    if target == 'contact' and target_id:
        return f'/registers/contacts/{target_id}'
    if target == 'sale' and target_id:
        return f'/sales?sale={target_id}'
    return '/admin/audit'


def audit_log(user: User, target: str | None = None, target_id: int | None = None,
              date_from: str | None = None, date_to: str | None = None) -> dict:
    if target_id is not None:
        if not target:
            raise ValidationError('Informe target junto com target_id')
        events = list(reversed(object_history_service(user=user, target=target, target_id=target_id)))[:LIMIT]
    else:
        df = _parse_date(date_from, 'date_from')
        dt_ = _parse_date(date_to, 'date_to')
        qs = activity_feed_service(user=user, target=target, date_from=df, date_to=dt_)
        events = serialize_events(qs[:LIMIT])
    return {
        'shown': len(events),
        'events': [{
            'action': ev['action'],
            'date': ev['created_at'].isoformat(),
            'target': ev['target'],
            'target_id': ev['target_id'],
            'user': ev['user_email'],
            'source': ev['source'],
            'changes': {
                k: {'old': _plain(v[0]), 'new': _plain(v[1])}
                for k, v in (ev['changes'] or {}).items()
            },
            'link': _audit_link(ev['target'], ev['target_id']),
        } for ev in events],
        'link': _audit_link(target, target_id),
        'list_link': '/admin/audit',
    }


def compare_months(user: User, year: int, month: int, compare_year: int | None = None,
                   compare_month: int | None = None, company_id: int | None = None) -> dict:
    if not 1 <= month <= 12:
        raise ValidationError('month deve estar entre 1 e 12')
    if compare_year is None and compare_month is None:
        compare_year, compare_month = year - 1, month
    else:
        compare_year = year if compare_year is None else compare_year
        compare_month = month if compare_month is None else compare_month
    if not 1 <= compare_month <= 12:
        raise ValidationError('compare_month deve estar entre 1 e 12')
    filters = {'company_id': [company_id]} if company_id else {}
    current_dre = dre_selector(user=user, year=year, **filters)
    other_dre = current_dre if compare_year == year else dre_selector(user=user, year=compare_year, **filters)
    other_by_key = {line['key']: line for line in other_dre['lines']}
    rows = []
    for line in current_dre['lines']:
        cur = line['months'][month - 1]
        prev = other_by_key.get(line['key'], {}).get('months', [Decimal('0')] * 12)[compare_month - 1]
        if line['kind'] == 'subgroup' and cur == 0 and prev == 0:
            continue
        diff = cur - prev
        pct = f'{(diff / abs(prev) * 100):.2f}' if prev else None
        rows.append({
            'key': line['key'], 'label': line['label'], 'kind': line['kind'],
            'current': _money(cur), 'previous': _money(prev), 'diff': _money(diff), 'diff_percent': pct,
        })
        if len(rows) >= LIMIT:
            break
    return {
        'period': f'{year:04d}-{month:02d}',
        'compare_period': f'{compare_year:04d}-{compare_month:02d}',
        'lines': rows,
        'link': f'/reports/dre?year={year}',
    }


def investments_summary(user: User, holder: str | None = None, company_id: int | None = None,
                        only_active: bool = True) -> dict:
    if holder is not None and holder not in Holder.values:
        raise ValidationError(f'holder inválido: use {", ".join(Holder.values)}')
    items = list_investments_service(
        user=user, holder=holder, company_id=[company_id] if company_id else None,
        active=True if only_active else None,
    )
    grouped: dict[tuple[int, str], dict] = {}
    totals = {'applied': Decimal('0'), 'redeemed': Decimal('0'), 'balance': Decimal('0'), 'yield_amount': Decimal('0')}
    for inv in items:
        key = (inv.company_id, inv.holder)  # type:ignore[attr-defined]
        g = grouped.setdefault(key, {
            'company_id': inv.company_id, 'company': inv.company.name, 'holder': inv.holder,  # type:ignore[attr-defined]
            'holder_label': inv.get_holder_display(), 'count': 0,  # type:ignore[attr-defined]
            'applied': Decimal('0'), 'redeemed': Decimal('0'), 'balance': Decimal('0'), 'yield_amount': Decimal('0'),
        })
        g['count'] += 1
        for k in ('applied', 'redeemed', 'balance', 'yield_amount'):
            val = getattr(inv, k)
            g[k] += val
            totals[k] += val
    return {
        'total_count': len(items),
        'shown': min(len(items), LIMIT),
        'totals': {k: _money(v) for k, v in totals.items()},
        'by_company_holder': [
            {**{k: v for k, v in g.items() if k not in totals}, **{k: _money(g[k]) for k in totals}}
            for g in grouped.values()
        ],
        'investments': [{
            'id': inv.pk, 'company': inv.company.name, 'holder': inv.holder,
            'holder_label': inv.get_holder_display(), 'institution': inv.institution, 'kind': inv.kind,  # type:ignore[attr-defined]
            'description': inv.description or None,
            'applied': _money(inv.applied), 'redeemed': _money(inv.redeemed),  # type:ignore[attr-defined]
            'balance': _money(inv.balance), 'yield_amount': _money(inv.yield_amount),  # type:ignore[attr-defined]
            'yield_percent': str(inv.yield_percent) if inv.yield_percent is not None else None,  # type:ignore[attr-defined]
            'balance_date': inv.balance_date.isoformat() if inv.balance_date else None,  # type:ignore[attr-defined]
            'active': inv.active,
        } for inv in items[:LIMIT]],
        'link': '/investments',
    }


def tasks(user: User, search: str = '', sector: str | None = None, priority: list[str] | None = None,
          status: str = 'open', due_to: str | None = None) -> dict:
    qs = list_tasks_service(search=search, priority=priority, status=status, due_to=_parse_date(due_to, 'due_to'))
    if sector:
        qs = qs.filter(sector__name__iexact=sector.strip())
    return {'tasks': [{
        'id': t.pk, 'title': t.title, 'description': t.description[:300], 'priority': t.get_priority_display(),
        'due_date': t.due_date.isoformat() if t.due_date else None, 'sector': t.sector.name if t.sector else None,
        'done': t.done, 'checklist': f'{t.checklist_done}/{t.checklist_total}' if t.checklist_total else None,  # type:ignore[attr-defined]
        'link': f'/tasks?task={t.pk}',
    } for t in qs[:LIMIT]], 'link': '/tasks'}


HANDLERS = {
    'search_customers': search_customers,
    'list_transactions': list_transactions,
    'month_summary': month_summary,
    'dunning_cards': dunning_cards,
    'customer_sales': customer_sales,
    'legal_cases': legal_cases,
    'commissions': commissions,
    'invoices_pending': invoices_pending,
    'cash_projection': cash_projection,
    'asaas_charge': asaas_charge,
    'customer_history': customer_history,
    'audit_log': audit_log,
    'compare_months': compare_months,
    'investments_summary': investments_summary,
    'tasks': tasks,
}

LABELS: dict[str, str] = {
    'search_customers': 'Buscando clientes…',
    'list_transactions': 'Consultando lançamentos…',
    'month_summary': 'Calculando resumo do mês…',
    'dunning_cards': 'Consultando funil de cobrança…',
    'customer_sales': 'Consultando vendas do cliente…',
    'legal_cases': 'Lendo funil jurídico…',
    'commissions': 'Consultando comissões…',
    'invoices_pending': 'Verificando notas fiscais…',
    'cash_projection': 'Projetando fluxo de caixa…',
    'asaas_charge': 'Consultando cobrança Asaas…',
    'customer_history': 'Consultando histórico do cliente…',
    'audit_log': 'Consultando histórico de alterações…',
    'compare_months': 'Comparando meses no DRE…',
    'investments_summary': 'Consultando investimentos…',
    'tasks': 'Consultando tarefas…',
}

DEFINITIONS = [
    {'name': 'search_customers', 'description': 'Busca clientes/fornecedores por nome, razão social, CPF/CNPJ ou e-mail. '
     'Use antes das outras ferramentas quando o usuário citar um cliente pelo nome.',
     'input_schema': {'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text']}},
    {'name': 'list_transactions', 'description': 'Lista lançamentos (parcelas a receber, contas a pagar, recebimentos e '
     'pagamentos), em ordem de data. status: planned = previsto, realized = realizado/pago, legal = suspenso no jurídico. '
     'type: inflow = entrada, outflow = saída. invoice (NF): pending = pendente, done = emitida/recebida, '
     'missing_attachment = emitida/recebida sem arquivo, none = sem NF. Datas no formato AAAA-MM-DD.',
     'input_schema': {'type': 'object', 'properties': {
         'contact_id': {'type': 'integer'},
         'status': {'type': 'array', 'items': {'type': 'string', 'enum': ['planned', 'realized', 'legal']}},
         'type': {'type': 'string', 'enum': ['inflow', 'outflow']},
         'date_from': {'type': 'string'}, 'date_to': {'type': 'string'}, 'search': {'type': 'string'},
         'invoice': {'type': 'array', 'items': {'type': 'string', 'enum': ['pending', 'done', 'missing_attachment', 'none']}}}}},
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
    {'name': 'legal_cases', 'description': 'Casos do funil jurídico: cliente, etapa, valores em aberto/recebido/suspenso, '
     'próxima parcela de acordo e pendências do checklist. Sem contact_id lista todos os abertos.',
     'input_schema': {'type': 'object', 'properties': {
         'contact_id': {'type': 'integer'}, 'only_open': {'type': 'boolean'}}}},
    {'name': 'commissions', 'description': 'Comissões de um mês (AAAA-MM) e totais por profissional. '
     'status: planned = aguardando 1º pagamento do cliente, pending = liberada a pagar, paid = paga.',
     'input_schema': {'type': 'object', 'properties': {
         'month': {'type': 'string'}, 'salesperson_id': {'type': 'integer'},
         'status': {'type': 'string', 'enum': list(COMMISSION_STATUSES)}},
         'required': ['month']}},
    {'name': 'invoices_pending', 'description': 'Notas fiscais pendentes ou emitidas: recebimentos sem NF emitida '
     '(missing_invoice), NFs sem arquivo anexado (missing_attachment), com erro na última emissão (error, motivo em error), '
     'todas pendentes (pending) ou tudo (all). '
     'direction: issue = a emitir para clientes, receive = a receber de fornecedores. kind: service|product. '
     'transaction_status: realized|planned|all; NF de cliente só pode ser emitida com lançamento realized. '
     'sent = já enviada ao Asaas/Bling, aguardando autorização. Datas no formato AAAA-MM-DD.',
     'input_schema': {'type': 'object', 'properties': {
         'company_id': {'type': 'integer'}, 'date_from': {'type': 'string'}, 'date_to': {'type': 'string'},
         'reason': {'type': 'string', 'enum': list(INVOICE_REASONS)},
         'direction': {'type': 'string', 'enum': ['issue', 'receive']},
         'kind': {'type': 'string', 'enum': list(InvoiceKind.values)},
          'transaction_status': {'type': 'string', 'enum': ['realized', 'planned', 'all']}}}},
    {'name': 'cash_projection', 'description': 'Projeção de entradas, saídas e saldo em caixa para os próximos N dias '
     '(30, 60 ou 90) por semana ou mês, considerando previsto e realizado.',
     'input_schema': {'type': 'object', 'properties': {
         'days': {'type': 'integer', 'enum': [30, 60, 90]},
         'granularity': {'type': 'string', 'enum': ['week', 'month']},
         'company_id': {'type': 'integer'}}}},
    {'name': 'asaas_charge', 'description': 'Consulta os dados locais da cobrança Asaas (ID, link de pagamento, status '
     'local e último webhook registrado) e NFS-e de um lançamento.',
     'input_schema': {'type': 'object', 'properties': {'transaction_id': {'type': 'integer'}},
                      'required': ['transaction_id']}},
    {'name': 'customer_history', 'description': 'Histórico recente de um cliente: ligações API4COM, atividades e '
     'interações de cobrança e comentários jurídicos, do mais recente ao mais antigo.',
     'input_schema': {'type': 'object', 'properties': {'contact_id': {'type': 'integer'}},
                      'required': ['contact_id']}},
    {'name': 'audit_log', 'description': 'Auditoria de alterações (quem mudou o quê, quando e por qual origem): '
     'informe target (transaction, contact, sale etc.) e target_id para um registro, ou omita target_id para o feed recente.',
     'input_schema': {'type': 'object', 'properties': {
         'target': {'type': 'string', 'enum': list(AUDIT_TARGETS)}, 'target_id': {'type': 'integer'},
         'date_from': {'type': 'string'}, 'date_to': {'type': 'string'}}}},
    {'name': 'compare_months', 'description': 'Compara as linhas do DRE entre dois meses (padrão: mesmo mês do ano '
     'anterior), mostrando valor atual, anterior e diferença em R$ e %.',
     'input_schema': {'type': 'object', 'properties': {
         'year': {'type': 'integer'}, 'month': {'type': 'integer'},
         'compare_year': {'type': 'integer'}, 'compare_month': {'type': 'integer'},
         'company_id': {'type': 'integer'}},
         'required': ['year', 'month']}},
    {'name': 'investments_summary', 'description': 'Resumo de investimentos por empresa e titular (empresa, distribuição '
     'de lucros ou pessoal): valor aplicado, resgatado, saldo atual e rendimento.',
     'input_schema': {'type': 'object', 'properties': {
         'holder': {'type': 'string', 'enum': list(Holder.values)},
         'company_id': {'type': 'integer'}, 'only_active': {'type': 'boolean'}}}},
    {'name': 'tasks', 'description': 'Tarefas avulsas da equipe (bloco de notas): título, descrição, prioridade, prazo, '
     'setor e progresso do checklist. Ordem: prioridade alta primeiro, depois prazo. status: open = abertas (padrão), '
     'done = concluídas, all = todas. sector = nome do setor (Adm, Financeiro, Mkt, RH...). due_to = prazo até (AAAA-MM-DD).',
     'input_schema': {'type': 'object', 'properties': {
         'search': {'type': 'string'}, 'sector': {'type': 'string'},
         'priority': {'type': 'array', 'items': {'type': 'string', 'enum': list(Priority.values)}},
         'status': {'type': 'string', 'enum': ['open', 'done', 'all']}, 'due_to': {'type': 'string'}}}},
]
