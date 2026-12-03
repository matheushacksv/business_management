"""Tráfego: Meta Ads campaign metrics crossed with the system's sales."""

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db.models import Count, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from apps.companies.services import list_companies_service
from apps.finance.models import Transaction
from apps.integrations import meta_ads
from apps.integrations.models import MetaAdsConfig
from apps.sales.models import Sale, SaleStatus
from apps.users.models import User

CACHE_SECONDS = 15 * 60
METRICS = ('spend', 'impressions', 'clicks', 'leads', 'conversations')


def _insights(config: MetaAdsConfig, start: dt.date, end: dt.date, monthly: bool) -> list[dict]:
    key = f'meta_insights:{config.ad_account_id}:{start}:{end}:{monthly}'
    return cache.get_or_set(key, lambda: meta_ads.fetch_insights(start, end, monthly, config), CACHE_SECONDS)


def _ratio(numerator: Decimal | int, denominator: Decimal | int) -> Decimal | None:
    return (Decimal(numerator) / Decimal(denominator)).quantize(Decimal('0.01')) if denominator else None


def _sum(rows: list[dict]) -> dict:
    return {metric: sum((r[metric] for r in rows), Decimal(0) if metric == 'spend' else 0) for metric in METRICS}


def _months(start: dt.date, end: dt.date) -> list[str]:
    months, day = [], start.replace(day=1)
    while day <= end:
        months.append(f'{day:%Y-%m}')
        day = (day + dt.timedelta(days=32)).replace(day=1)
    return months


def traffic_summary_service(*, user: User, start: dt.date | None, end: dt.date | None, company_id: int | None) -> dict:
    config = MetaAdsConfig.get()
    if not meta_ads.has_credentials(config):
        raise ValidationError(meta_ads.NOT_CONFIGURED)
    today = timezone.localdate()
    start, end = start or today.replace(day=1), end or today
    if end < start:
        raise ValidationError('Período inválido')

    rows = _insights(config, start, end, False)
    monthly = defaultdict(list)
    for row in _insights(config, start, end, True):
        monthly[row['month']].append(row)

    companies = list_companies_service(user=user)
    if company_id:
        companies = companies.filter(pk=company_id)
    sales = Sale.objects.filter(company__in=companies, date__range=(start, end)).exclude(status=SaleStatus.CANCELED)
    by_month = {f'{r["month"]:%Y-%m}': r for r in sales.annotate(month=TruncMonth('date')).values('month')
                .annotate(count=Count('id'), amount=Sum('amount'))}
    charged = Transaction.objects.filter(company__in=companies, date__range=(start, end)).exclude(meta_charge_id='') \
        .aggregate(total=Sum('amount'))['total'] or Decimal(0)

    totals = _sum(rows)
    sales_total = sales.aggregate(count=Count('id'), amount=Sum('amount'))
    sales_count, sales_amount = sales_total['count'], sales_total['amount'] or Decimal(0)

    campaigns = {}
    for row in rows:
        campaign = campaigns.setdefault(row['campaign_id'], {'id': row['campaign_id'], 'name': row['campaign_name'], 'rows': []})
        campaign['rows'].append(row)
    campaign_list = []
    for c in campaigns.values():
        metrics = _sum(c.pop('rows'))
        campaign_list.append({**c, **metrics, 'cost_per_lead': _ratio(metrics['spend'], metrics['leads'])})

    month_list = []
    for month in _months(start, end):
        metrics = _sum(monthly[month])
        sold = by_month.get(month, {})
        month_list.append({
            'month': month, 'spend': metrics['spend'], 'leads': metrics['leads'], 'conversations': metrics['conversations'],
            'sales_count': sold.get('count', 0), 'sales_amount': sold.get('amount') or Decimal(0),
            'roas': _ratio(sold.get('amount') or 0, metrics['spend']),
        })

    return {
        'totals': {
            **totals, 'cost_per_lead': _ratio(totals['spend'], totals['leads']),
            'sales_count': sales_count, 'sales_amount': sales_amount, 'roas': _ratio(sales_amount, totals['spend']),
            'cost_per_sale': _ratio(totals['spend'], sales_count), 'charged': charged,
        },
        'campaigns': sorted(campaign_list, key=lambda c: c['spend'], reverse=True),
        'months': month_list,
    }
