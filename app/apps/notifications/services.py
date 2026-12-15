from django.db.models import Q
from django.utils import timezone

from apps.notifications.models import Notification
from apps.users.models import Role, User


def _notify(recipients, *, kind, title, body, link):
    return len(Notification.objects.bulk_create([
        Notification(user_id=user_id, kind=kind, title=title, body=body, link=link)
        for user_id in recipients.values_list('pk', flat=True)
    ]))


def notify_admins_service(*, kind: str, title: str, body: str = '', link: str = '') -> int:
    admins = User.objects.filter(is_active=True).filter(Q(is_superuser=True) | Q(role=Role.ADMIN))
    return _notify(admins, kind=kind, title=title, body=body, link=link)


def notify_users_service(*, user_ids: list[int], kind: str, title: str, body: str = '', link: str = '') -> int:
    users = User.objects.filter(pk__in=user_ids, is_active=True)
    return _notify(users, kind=kind, title=title, body=body, link=link)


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
