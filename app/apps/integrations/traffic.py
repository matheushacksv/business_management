"""Tráfego: Meta Ads campaign metrics crossed with the system's sales."""

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db.models import BooleanField, ExpressionWrapper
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
    # one list feeds the counts and the drill-down, so they always match
    sale_list = [
        {'id': s['id'], 'date': s['date'], 'contact_name': s['contact__name'] or '', 'amount': s['amount'],
         'is_traffic': s['is_traffic'], 'ad_id': s['ad_id'], 'month': f'{s["date"]:%Y-%m}'}
        for s in sales.annotate(is_traffic=ExpressionWrapper(TRAFFIC_SALE, output_field=BooleanField()))  # came from a Meta ad click
        .order_by('-date', '-id').values('id', 'date', 'contact__name', 'amount', 'is_traffic', 'ad_id')
    ]
    charges = list(Transaction.objects.filter(company__in=companies, date__range=(start, end)).exclude(meta_charge_id='')
                   .order_by('-date', '-id').values('id', 'date', 'amount'))

    totals = _sum(rows)
    traffic_list = [s for s in sale_list if s['is_traffic']]
    all_count, all_amount = len(sale_list), sum((s['amount'] for s in sale_list), Decimal(0))
    sales_count, sales_amount = len(traffic_list), sum((s['amount'] for s in traffic_list), Decimal(0))

    # traffic sales per campaign through their ad (''/NO_AD = the ad is not known: only the fbclid, or Meta did not return it)
    ad_campaigns = meta_ads.fetch_ad_campaigns({s['ad_id'] for s in traffic_list if s['ad_id']}, config)
    sold = defaultdict(lambda: {'sales_count': 0, 'sales_amount': Decimal(0)})
    by_month = defaultdict(lambda: {'count': 0, 'amount': Decimal(0)})
    for s in sale_list:
        campaign = ad_campaigns.get(s['ad_id'], {'id': '', 'name': NO_AD}) if s['is_traffic'] else {'id': '', 'name': ''}
        s['campaign_id'], s['campaign_name'] = campaign['id'], campaign['name']
        if s['is_traffic']:
            sold[campaign['id']]['sales_count'] += 1
            sold[campaign['id']]['sales_amount'] += s['amount']
            by_month[s['month']]['count'] += 1
            by_month[s['month']]['amount'] += s['amount']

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
        month_sales = by_month.get(month, {})
        month_list.append({
            'month': month, 'spend': metrics['spend'], 'leads': metrics['leads'], 'conversations': metrics['conversations'],
            'sales_count': month_sales.get('count', 0), 'sales_amount': month_sales.get('amount', Decimal(0)),
            'roas': _ratio(month_sales.get('amount', 0), metrics['spend']),
        })

    return {
        'totals': {
            **totals, 'cost_per_lead': _ratio(totals['spend'], totals['leads']),
            'sales_count': sales_count, 'sales_amount': sales_amount, 'roas': _ratio(sales_amount, totals['spend']),
            'cost_per_sale': _ratio(totals['spend'], sales_count), 'charged': sum((c['amount'] for c in charges), Decimal(0)),
            'all_sales_count': all_count, 'all_sales_amount': all_amount, 'all_roas': _ratio(all_amount, totals['spend']),
        },
        'campaigns': campaign_list,
        'months': month_list,
        'sales': [{k: v for k, v in s.items() if k != 'ad_id'} for s in sale_list],
        'charges': charges,
    }
