import datetime as dt

from ninja import Query, Router

from api.schemas.traffic_dto import (
    TrafficBudgetConfigIn, TrafficBudgetConfigOut, TrafficBudgetIn, TrafficBudgetOut, TrafficBudgetOverviewOut,
    TrafficParams, TrafficSummaryOut,
)
from apps.integrations import traffic, traffic_budget
from apps.integrations.models import TrafficBudgetConfig
from apps.users.permissions import CHANGE, VIEW, require_permission

router = Router(tags=['Traffic'])


@router.get('/traffic/summary', response=TrafficSummaryOut)
@require_permission('traffic', VIEW)
def traffic_summary_endpoint(request, params: Query[TrafficParams]):
    return traffic.traffic_summary_service(user=request.user, start=params.start, end=params.end, company_id=params.company_id)


@router.get('/traffic/budget', response=TrafficBudgetOverviewOut)
@require_permission('traffic', VIEW)
def traffic_budget_endpoint(request, month: dt.date | None = None):
    config = TrafficBudgetConfig.get()
    return {
        'thresholds': config.thresholds,
        'google_subgroup_id': config.google_subgroup_id,
        'status': traffic_budget.budget_status_service(month=month),
        'budgets': traffic_budget.list_budgets_service(),
    }


@router.put('/traffic/budget/config', response=TrafficBudgetConfigOut)
@require_permission('users', CHANGE)
def update_traffic_budget_config_endpoint(request, data: TrafficBudgetConfigIn):
    return traffic_budget.update_budget_config_service(
        thresholds=data.thresholds, google_subgroup_id=data.google_subgroup_id,
    )


@router.put('/traffic/budget', response=TrafficBudgetOut)
@require_permission('users', CHANGE)
def set_traffic_budget_endpoint(request, data: TrafficBudgetIn):
    return traffic_budget.set_budget_service(platform=data.platform, month=data.month, amount=data.amount)


@router.delete('/traffic/budget/{budget_id}', response={204: None})
@require_permission('users', CHANGE)
def delete_traffic_budget_endpoint(request, budget_id: int):
    traffic_budget.delete_budget_service(budget_id=budget_id)
    return 204, None
