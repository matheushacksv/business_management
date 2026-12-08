from django.db.models import Q
from django.utils import timezone

from apps.notifications.models import Notification
from apps.users.models import Role, User


def notify_admins_service(*, kind: str, title: str, body: str = '', link: str = '') -> int:
    admins = list(User.objects.filter(is_active=True).filter(Q(is_superuser=True) | Q(role=Role.ADMIN)))
    Notification.objects.bulk_create([
        Notification(user=admin, kind=kind, title=title, body=body, link=link)
        for admin in admins
    ])
    return len(admins)


def list_notifications_service(*, user: User, limit: int = 50):
    return Notification.objects.filter(user=user)[:limit]


def unread_count_service(*, user: User) -> int:
    return Notification.objects.filter(user=user, read_at__isnull=True).count()


def mark_read_service(*, user: User, notification_id: int) -> Notification:
    notification = Notification.objects.get(pk=notification_id, user=user)
    if notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=['read_at'])
    return notification


def mark_all_read_service(*, user: User) -> int:
    return Notification.objects.filter(user=user, read_at__isnull=True).update(read_at=timezone.now())
