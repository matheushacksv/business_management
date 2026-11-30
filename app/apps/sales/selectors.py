import datetime as dt
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Count, DecimalField, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth

from apps.finance.models import Group, Transaction, TransactionStatus, TransactionType
from apps.finance.selectors import IN_COLLECTION, SIGNED_AMOUNT, _periods
from apps.finance.services import list_transactions_service
from apps.sales.services import _received, filter_sales
from apps.users.models import User

ZERO = Decimal('0')
MONEY = DecimalField(max_digits=16, decimal_places=2)


def sales_report_selector(*, user: User, start: dt.date, end: dt.date, **filters) -> dict:
    """Sold (by sale date) vs received (by payment date of the sale's receivables), per month; the contracts
    sold in the period with what each one has collected so far; and the operating revenue of the period
    (realized / planned, like the DRE)."""
    if start > end:
        raise ValidationError('start must be before end')
    filters.pop('date_from', None)
    filters.pop('date_to', None)
    filters.pop('ordering', None)
    sales = filter_sales(user=user, **filters).order_by()  # no receivables join: sums stay exact

    sold = {
        row['period']: row for row in sales.filter(date__range=(start, end))
        .values(period=TruncMonth('date'))
        .annotate(sold=Coalesce(Sum('amount'), Value(ZERO), output_field=MONEY), count=Count('id'))
    }
    received = {
        row['period']: row['received'] for row in Transaction.objects.filter(
            sale__in=sales.values('pk'), status=TransactionStatus.REALIZED,
            type=TransactionType.INFLOW, date__range=(start, end),
        ).values(period=TruncMonth('date'))
        .annotate(received=Coalesce(Sum('amount'), Value(ZERO), output_field=MONEY))
    }

    periods = [
        {
            'period': p,
            'sold': sold.get(p, {}).get('sold', ZERO),
            'sales_count': sold.get(p, {}).get('count', 0),
            'received': received.get(p, ZERO),
        }
        for p in _periods(start, end, 'month')
    ]
    contracts = list(
        sales.filter(date__range=(start, end)).select_related('contact', 'company')
        .annotate(collected=_received()).order_by('date', 'id')
    )
    # Product/salesperson filters narrow the revenue to those sales' receivables; otherwise all of the companies'
    revenue = list_transactions_service(user=user, company_id=filters.get('company_id'), date_from=start, date_to=end) \
        .filter(subgroup__group=Group.OPERATING_REVENUE).exclude(IN_COLLECTION).order_by()
    if filters.get('product_id') or filters.get('salesperson_id'):
        revenue = revenue.filter(sale__in=sales.values('pk'))
    by_status = dict(revenue.values_list('status').annotate(total=Sum(SIGNED_AMOUNT)))
    return {
        'start': start, 'end': end, 'periods': periods, 'contracts': contracts,
        'total_collected': sum((c.collected for c in contracts), ZERO),
        'revenue_realized': by_status.get(TransactionStatus.REALIZED, ZERO),
        'revenue_planned': by_status.get(TransactionStatus.PLANNED, ZERO),
        'total_sold': sum((p['sold'] for p in periods), ZERO),
        'total_received': sum((p['received'] for p in periods), ZERO),
        'sales_count': sum(p['sales_count'] for p in periods),
    }
