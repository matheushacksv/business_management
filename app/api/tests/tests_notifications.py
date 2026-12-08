from django.test import TestCase
from ninja_jwt.tokens import AccessToken

from apps.notifications.models import Notification
from apps.notifications.services import notify_admins_service
from apps.users.models import Role, User


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


class NotificationApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='user@test.com', password='Str@ngPassw8rd2026', role=Role.SELLER)
        self.other = User.objects.create_user(email='other@test.com', password='Str@ngPassw8rd2026', role=Role.SELLER)
        self.mine = Notification.objects.create(user=self.user, kind='test', title='Minha notificação', body='Corpo', link='/traffic')
        self.other_notification = Notification.objects.create(user=self.other, kind='test', title='De outro usuário')

    def api(self, method, path, user=None):
        return getattr(self.client, method)(f'/api{path}', content_type='application/json', headers=auth_for(user or self.user))

    def test_listing_and_unread_count_are_own_only(self):
        Notification.objects.create(user=self.user, kind='test', title='Lida', read_at='2026-12-08T12:00:00Z')

        response = self.api('get', '/notification')

        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data['unread_count'], 1)
        self.assertEqual({item['id'] for item in data['items']}, {self.mine.id, Notification.objects.get(title='Lida').id})
        self.assertNotIn(self.other_notification.id, [item['id'] for item in data['items']])
        self.assertEqual(next(item for item in data['items'] if item['id'] == self.mine.id)['link'], '/traffic')
        self.assertEqual(self.api('get', '/notification', user=self.other).json()['unread_count'], 1)

    def test_mark_read_is_own_only(self):
        response = self.api('post', f'/notification/{self.other_notification.id}/read')
        self.assertEqual(response.status_code, 404)
        self.other_notification.refresh_from_db()
        self.assertIsNone(self.other_notification.read_at)

        response = self.api('post', f'/notification/{self.mine.id}/read')
        self.assertEqual(response.status_code, 204, response.content)
        self.mine.refresh_from_db()
        self.assertIsNotNone(self.mine.read_at)
        self.assertEqual(self.api('get', '/notification').json()['unread_count'], 0)

    def test_read_all_changes_only_own_notifications(self):
        response = self.api('post', '/notification/read-all')

        self.assertEqual(response.status_code, 204, response.content)
        self.mine.refresh_from_db()
        self.other_notification.refresh_from_db()
        self.assertIsNotNone(self.mine.read_at)
        self.assertIsNone(self.other_notification.read_at)


class NotifyAdminsTests(TestCase):
    def test_targets_only_active_admins_and_superusers(self):
        admin = User.objects.create_user(email='admin@test.com', password='Str@ngPassw8rd2026', role=Role.ADMIN)
        superuser = User.objects.create_superuser(email='super@test.com', password='Str@ngPassw8rd2026', role=Role.MANAGER)
        inactive = User.objects.create_user(
            email='inactive@test.com', password='Str@ngPassw8rd2026', role=Role.ADMIN, is_active=False,
        )
        regular = User.objects.create_user(email='finance@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)

        created = notify_admins_service(kind='traffic_budget', title='Alerta', body='Corpo', link='/traffic')

        self.assertEqual(created, 2)
        self.assertEqual(Notification.objects.count(), 2)
        self.assertEqual(set(Notification.objects.values_list('user_id', flat=True)), {admin.id, superuser.id})
        self.assertEqual(Notification.objects.filter(user__in=[inactive, regular]).count(), 0)
