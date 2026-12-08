"""Group-wide monthly paid-traffic budgets and threshold alerts."""

import calendar
import datetime as dt
import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.finance.models import SubGroup, Transaction, TransactionType
from apps.integrations import meta_ads
from apps.integrations.traffic import _insights
from apps.integrations.models import (
    MetaAdsConfig, TrafficBudget, TrafficBudgetAlert, TrafficBudgetConfig, TrafficPlatform,
)
from apps.notifications.services import notify_admins_service

logger = logging.getLogger(__name__)

MONTH_NAMES = (
    'janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho',
    'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro',
)


def _month_start(value: dt.date) -> dt.date:
    return value.replace(day=1)


def _month_end(month: dt.date) -> dt.date:
    return month.replace(day=calendar.monthrange(month.year, month.month)[1])


def _effective_budget(platform: TrafficPlatform, month: dt.date) -> TrafficBudget | None:
    return TrafficBudget.objects.filter(platform=platform, month__lte=month).order_by('-month').first()


def month_spend(platform: TrafficPlatform | str, month: dt.date, today: dt.date, fresh: bool = True) -> Decimal | None:
    """Spend of a calendar month; None means its source is unavailable or not configured.
    `fresh=False` reuses the traffic dashboard's Meta insights cache (screens); the alert check reads it fresh."""
    platform = TrafficPlatform(platform)
    month = _month_start(month)
    end = _month_end(month)

    if platform == TrafficPlatform.META:
        config = MetaAdsConfig.get()
        if not meta_ads.has_credentials(config):
            return None
        if today < month:
            return Decimal(0)
        try:
            until = min(end, today)
            rows = meta_ads.fetch_insights(month, until, config=config) if fresh else _insights(config, month, until, False)
        except ValidationError as exc:
            logger.warning('Could not read Meta Ads budget spend: %s', '; '.join(exc.messages))
            return None
        return sum((row['spend'] for row in rows), Decimal(0))

    config = TrafficBudgetConfig.get()
    if not config.google_subgroup_id:
        return None
    totals = {
        row['type']: row['total'] or Decimal(0)
        for row in Transaction.objects.filter(
            subgroup_id=config.google_subgroup_id, date__range=(month, end),
        ).values('type').annotate(total=Sum('amount'))
    }
    return totals.get(TransactionType.OUTFLOW, Decimal(0)) - totals.get(TransactionType.INFLOW, Decimal(0))


def budget_status_service(*, month: dt.date | None = None) -> list[dict]:
    today = timezone.localdate()
    month = _month_start(month or today)
    alerted = {}
    for row in TrafficBudgetAlert.objects.filter(month=month):
        alerted.setdefault(row.platform, []).append(row.threshold)

    status = []
    for platform in TrafficPlatform:
        row = _effective_budget(platform, month)
        spent = month_spend(platform, month, today, fresh=False)
        budget = row.amount if row else None
        percent = ((spent / budget) * 100).quantize(Decimal('0.01')) if budget and spent is not None else None
        status.append({
            'platform': platform,
            'label': platform.label,
            'budget': budget,
            'budget_from': row.month if row else None,
            'spent': spent,
            'percent': percent,
            'alerted': sorted(alerted.get(platform, [])),
        })
    return status


def list_budgets_service():
    return TrafficBudget.objects.all()


def set_budget_service(*, platform: TrafficPlatform | str, month: dt.date, amount: Decimal) -> TrafficBudget:
    platform = TrafficPlatform(platform)
    if amount < 0:
        raise ValidationError('O valor do orçamento não pode ser negativo.')
    budget, _ = TrafficBudget.objects.update_or_create(
        platform=platform, month=_month_start(month), defaults={'amount': amount},
    )
    return budget


def delete_budget_service(*, budget_id: int) -> None:
    TrafficBudget.objects.get(pk=budget_id).delete()


def update_budget_config_service(*, thresholds: list[int], google_subgroup_id: int | None) -> TrafficBudgetConfig:
    if any(type(value) is not int or not 1 <= value <= 1000 for value in thresholds):
        raise ValidationError('Os limiares devem ser números inteiros entre 1 e 1000.')
    subgroup = None
    if google_subgroup_id is not None:
        subgroup = SubGroup.objects.filter(pk=google_subgroup_id).first()
        if subgroup is None:
            raise ValidationError('Plano de contas do Google Ads não encontrado.')
    config = TrafficBudgetConfig.get()
    config.thresholds = sorted(set(thresholds))
    config.google_subgroup = subgroup
    config.save()
    return config


def _number_br(value: Decimal, decimal_places: int) -> str:
    formatted = f'{value:,.{decimal_places}f}'
    return formatted.replace(',', '|').replace('.', ',').replace('|', '.')


def _money_br(value: Decimal) -> str:
    return f'R$ {_number_br(value, 2)}'


def check_traffic_budgets_service(*, today: dt.date | None = None) -> int:
    today = today or timezone.localdate()
    month = _month_start(today)
    config = TrafficBudgetConfig.get()
    notifications_sent = 0

    for platform in TrafficPlatform:
        row = _effective_budget(platform, month)
        if row is None or row.amount <= 0:
            continue
        spent = month_spend(platform, month, today)
        if spent is None:
            continue
        percent = (spent / row.amount) * 100
        crossed = sorted({threshold for threshold in config.thresholds if Decimal(threshold) <= percent})
        if not crossed:
            continue

        new_thresholds = []
        already = max(TrafficBudgetAlert.objects.filter(platform=platform, month=month)
                      .values_list('threshold', flat=True), default=0)
        with transaction.atomic():
            for threshold in crossed:
                _, created = TrafficBudgetAlert.objects.get_or_create(
                    platform=platform, month=month, threshold=threshold,
                    defaults={'spent': spent, 'budget': row.amount},
                )
                if created:
                    new_thresholds.append(threshold)
            # a threshold added below one already alerted is only recorded: its notice would be stale
            if new_thresholds and max(new_thresholds) > already:
                highest = max(new_thresholds)
                notifications_sent += notify_admins_service(
                    kind='traffic_budget',
                    title=f'{platform.label}: {highest}% do orçamento de {MONTH_NAMES[month.month - 1]}/{month.year}',
                    body=f'Gasto de {_money_br(spent)} de {_money_br(row.amount)} ({_number_br(percent, 1)}%).',
                    link='/traffic',
                )
    return notifications_sent
