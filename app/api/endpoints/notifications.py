from ninja import Router

from api.schemas.notifications_dto import NotificationListOut
from apps.notifications import services

router = Router(tags=['Notifications'])


@router.get('/notification', response=NotificationListOut)
def list_notifications_endpoint(request):
    return {
        'unread_count': services.unread_count_service(user=request.user),
        'items': list(services.list_notifications_service(user=request.user)),
    }


@router.post('/notification/{notification_id}/read', response={204: None})
def mark_notification_read_endpoint(request, notification_id: int):
    services.mark_read_service(user=request.user, notification_id=notification_id)
    return 204, None


@router.post('/notification/read-all', response={204: None})
def mark_all_notifications_read_endpoint(request):
    services.mark_all_read_service(user=request.user)
    return 204, None
