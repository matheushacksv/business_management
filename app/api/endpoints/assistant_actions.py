from ninja import Router, Schema

from apps.assistant.actions import cancel_action_service, confirm_action_service

router = Router(tags=['Assistant'])


class ActionOut(Schema):
    id: int
    kind: str
    title: str
    lines: list[str]
    link: str
    status: str
    result: str


@router.post('/assistant/actions/{action_id}/confirm', response=ActionOut)
def confirm_action_endpoint(request, action_id: int):
    """Admin only, own conversation. Runs the proposed change; a refused one comes back as status 'failed'."""
    return confirm_action_service(user=request.user, action_id=action_id)


@router.post('/assistant/actions/{action_id}/cancel', response=ActionOut)
def cancel_action_endpoint(request, action_id: int):
    return cancel_action_service(user=request.user, action_id=action_id)
