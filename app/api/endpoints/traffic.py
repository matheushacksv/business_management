from ninja import Query, Router

from api.schemas.traffic_dto import TrafficParams, TrafficSummaryOut
from apps.integrations import traffic
from apps.users.permissions import VIEW, require_permission

router = Router(tags=['Traffic'])


@router.get('/traffic/summary', response=TrafficSummaryOut)
@require_permission('traffic', VIEW)
def traffic_summary_endpoint(request, params: Query[TrafficParams]):
    return traffic.traffic_summary_service(user=request.user, start=params.start, end=params.end, company_id=params.company_id)
