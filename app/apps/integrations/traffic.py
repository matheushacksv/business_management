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
from apps.sales.models import TRAFFIC_SALE, Sale, SaleStatus
from apps.users.models import User

CACHE_SECONDS = 15 * 60
METRICS = ('spend', 'impressions', 'clicks', 'leads', 'conversations')
NO_AD = 'Sem anúncio identificado'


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
    traffic_sales = sales.filter(TRAFFIC_SALE)  # the ones that came from a Meta ad click
    by_month = {f'{r["month"]:%Y-%m}': r for r in traffic_sales.annotate(month=TruncMonth('date')).values('month')
                .annotate(count=Count('id'), amount=Sum('amount'))}
    charged = Transaction.objects.filter(company__in=companies, date__range=(start, end)).exclude(meta_charge_id='') \
        .aggregate(total=Sum('amount'))['total'] or Decimal(0)

    totals = _sum(rows)
    all_total, traffic_total = (q.aggregate(count=Count('id'), amount=Sum('amount')) for q in (sales, traffic_sales))
    all_count, all_amount = all_total['count'], all_total['amount'] or Decimal(0)
    sales_count, sales_amount = traffic_total['count'], traffic_total['amount'] or Decimal(0)

    # traffic sales per campaign through their ad ('' = the ad is not known: only the fbclid, or Meta did not return it)
    per_ad = list(traffic_sales.values('ad_id').annotate(count=Count('id'), amount=Sum('amount')))
    ad_campaigns = meta_ads.fetch_ad_campaigns([r['ad_id'] for r in per_ad if r['ad_id']], config)
    sold = defaultdict(lambda: {'sales_count': 0, 'sales_amount': Decimal(0)})
    for r in per_ad:
        campaign = ad_campaigns.get(r['ad_id'], {'id': ''})
        sold[campaign['id']]['sales_count'] += r['count']
        sold[campaign['id']]['sales_amount'] += r['amount']

    campaigns = {}
    for row in rows:
        campaign = campaigns.setdefault(row['campaign_id'], {'id': row['campaign_id'], 'name': row['campaign_name'], 'rows': []})
        campaign['rows'].append(row)
    for campaign in ad_campaigns.values():  # a campaign with sales but no spend in the period
        if campaign['id'] in sold:
            campaigns.setdefault(campaign['id'], {**campaign, 'rows': []})
    campaign_list = []
    for c in campaigns.values():
        metrics = _sum(c.pop('rows'))
        campaign_list.append({**c, **metrics, 'cost_per_lead': _ratio(metrics['spend'], metrics['leads']),
                              **sold.get(c['id'], {'sales_count': 0, 'sales_amount': Decimal(0)})})
    campaign_list.sort(key=lambda c: c['spend'], reverse=True)
    if '' in sold:
        campaign_list.append({'id': '', 'name': NO_AD, **_sum([]), 'cost_per_lead': None, **sold['']})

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
            'all_sales_count': all_count, 'all_sales_amount': all_amount, 'all_roas': _ratio(all_amount, totals['spend']),
        },
        'campaigns': campaign_list,
        'months': month_list,
    }
