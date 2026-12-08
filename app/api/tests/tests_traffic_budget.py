from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from ninja_jwt.tokens import AccessToken

from apps.companies.models import Company
from apps.finance.models import Group, SubGroup, Transaction, TransactionStatus, TransactionType
from apps.integrations.models import MetaAdsConfig, TrafficBudget, TrafficBudgetAlert, TrafficBudgetConfig, TrafficPlatform
from apps.integrations.traffic_budget import (
    budget_status_service, check_traffic_budgets_service, month_spend, set_budget_service, update_budget_config_service,
)
from apps.notifications.models import Notification
from apps.users.models import Role, User


def auth_for(user):
    return {'Authorization': f'Bearer {AccessToken.for_user(user)}'}  # type:ignore


class TrafficBudgetBase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email='admin@test.com', password='Str@ngPassw8rd2026')
        self.other_admin = User.objects.create_user(email='other-admin@test.com', password='Str@ngPassw8rd2026', role=Role.ADMIN)
        self.finance = User.objects.create_user(email='finance@test.com', password='Str@ngPassw8rd2026', role=Role.FINANCE)
        self.company = Company.objects.create(name='A', cnpj='81585365000127')
        self.other_company = Company.objects.create(name='B', cnpj='11222333000181')
        self.finance.companies.add(self.company)
        self.google = SubGroup.objects.create(name='Google Ads', group=Group.FIXED_COSTS)
        self.other_subgroup = SubGroup.objects.create(name='Marketing', group=Group.FIXED_COSTS)
        self.config = TrafficBudgetConfig.objects.create(pk=1, google_subgroup=self.google)
        self.meta_config = MetaAdsConfig.objects.create(pk=1)

    def transaction(self, amount, kind=TransactionType.OUTFLOW, day=date(2026, 12, 5), subgroup=None, company=None,
                    status=TransactionStatus.REALIZED):
        return Transaction.objects.create(
            company=company or self.company, subgroup=subgroup or self.google, date=day, amount=Decimal(amount),
            type=kind, status=status,
        )

    def api(self, method, path, body=None, user=None):
        return getattr(self.client, method)(
            f'/api{path}', data=body, content_type='application/json', headers=auth_for(user or self.admin),
        )


class EffectiveBudgetTests(TrafficBudgetBase):
    def test_latest_previous_budget_carries_over(self):
        set_budget_service(platform=TrafficPlatform.META, month=date(2026, 1, 15), amount=Decimal('1000'))
        set_budget_service(platform=TrafficPlatform.META, month=date(2026, 3, 1), amount=Decimal('2000'))

        february = next(row for row in budget_status_service(month=date(2026, 2, 20)) if row['platform'] == TrafficPlatform.META)
        april = next(row for row in budget_status_service(month=date(2026, 4, 1)) if row['platform'] == TrafficPlatform.META)

        self.assertEqual((february['budget'], february['budget_from']), (Decimal('1000.00'), date(2026, 1, 1)))
        self.assertEqual((april['budget'], april['budget_from']), (Decimal('2000.00'), date(2026, 3, 1)))
        self.assertEqual(TrafficBudget.objects.count(), 2)

    def test_google_spend_is_outflow_minus_inflow_across_all_companies(self):
        self.transaction('1000')
        self.transaction('200', kind=TransactionType.INFLOW)
        self.transaction('50', day=date(2026, 12, 20), status=TransactionStatus.PLANNED)
        self.transaction('100', company=self.other_company)
        self.transaction('999', subgroup=self.other_subgroup)
        self.transaction('500', day=date(2026, 11, 30))

        spent = month_spend(TrafficPlatform.GOOGLE, date(2026, 12, 1), date(2026, 12, 8))

        self.assertEqual(spent, Decimal('950.00'))

    def test_google_spend_is_unavailable_without_a_subgroup(self):
        self.config.google_subgroup = None
        self.config.save()
        self.transaction('1000')

        self.assertIsNone(month_spend(TrafficPlatform.GOOGLE, date(2026, 12, 1), date(2026, 12, 8)))


class MetaSpendTests(TrafficBudgetBase):
    def setUp(self):
        super().setUp()
        self.meta_config.access_token = 'token'
        self.meta_config.ad_account_id = '1234'
        self.meta_config.save()

    @patch('apps.integrations.traffic_budget.meta_ads.fetch_insights')
    def test_sums_fresh_insights_until_today(self, fetch):
        fetch.return_value = [{'spend': Decimal('100.25')}, {'spend': Decimal('50.50')}]

        spent = month_spend(TrafficPlatform.META, date(2026, 12, 15), date(2026, 12, 8))

        self.assertEqual(spent, Decimal('150.75'))
        fetch.assert_called_once_with(date(2026, 12, 1), date(2026, 12, 8), config=self.meta_config)

    @patch('apps.integrations.traffic_budget.meta_ads.fetch_insights')
    def test_meta_errors_and_missing_credentials_mean_no_spend_data(self, fetch):
        fetch.side_effect = ValidationError('Meta indisponível')
        self.assertIsNone(month_spend(TrafficPlatform.META, date(2026, 12, 1), date(2026, 12, 8)))

        self.meta_config.access_token = ''
        self.meta_config.save()
        fetch.reset_mock()
        self.assertIsNone(month_spend(TrafficPlatform.META, date(2026, 12, 1), date(2026, 12, 8)))
        fetch.assert_not_called()


class BudgetAlertTests(TrafficBudgetBase):
    def test_crossing_fifty_notifies_each_admin_once(self):
        set_budget_service(platform=TrafficPlatform.GOOGLE, month=date(2026, 12, 1), amount=Decimal('10000'))
        self.transaction('5000')

        first = check_traffic_budgets_service(today=date(2026, 12, 8))
        second = check_traffic_budgets_service(today=date(2026, 12, 8))

        self.assertEqual((first, second), (2, 0))
        self.assertEqual(Notification.objects.count(), 2)
        self.assertEqual(set(Notification.objects.values_list('user_id', flat=True)), {self.admin.id, self.other_admin.id})
        notification = Notification.objects.first()
        self.assertEqual(notification.kind, 'traffic_budget')
        self.assertEqual(notification.title, 'Google Ads: 50% do orçamento de dezembro/2026')
        self.assertEqual(notification.body, 'Gasto de R$ 5.000,00 de R$ 10.000,00 (50,0%).')
        self.assertEqual(notification.link, '/traffic')
        self.assertEqual(TrafficBudgetAlert.objects.filter(threshold=50).count(), 1)

    def test_jump_to_ninety_five_records_all_crossed_but_notifies_only_highest(self):
        set_budget_service(platform=TrafficPlatform.GOOGLE, month=date(2026, 12, 1), amount=Decimal('10000'))
        self.transaction('9500')

        sent = check_traffic_budgets_service(today=date(2026, 12, 8))

        self.assertEqual(sent, 2)
        self.assertEqual(Notification.objects.count(), 2)
        self.assertEqual(set(Notification.objects.values_list('title', flat=True)), {'Google Ads: 90% do orçamento de dezembro/2026'})
        self.assertEqual(set(Notification.objects.values_list('body', flat=True)), {'Gasto de R$ 9.500,00 de R$ 10.000,00 (95,0%).'})
        self.assertEqual(list(TrafficBudgetAlert.objects.order_by('threshold').values_list('threshold', flat=True)), [50, 90])

    def test_threshold_added_below_an_alerted_one_is_recorded_without_notice(self):
        set_budget_service(platform=TrafficPlatform.GOOGLE, month=date(2026, 12, 1), amount=Decimal('10000'))
        update_budget_config_service(thresholds=[90], google_subgroup_id=self.google.id)
        self.transaction('9500')
        self.assertEqual(check_traffic_budgets_service(today=date(2026, 12, 8)), 2)

        update_budget_config_service(thresholds=[50, 90], google_subgroup_id=self.google.id)
        self.assertEqual(check_traffic_budgets_service(today=date(2026, 12, 8)), 0)
        self.assertEqual(Notification.objects.count(), 2)
        self.assertTrue(TrafficBudgetAlert.objects.filter(threshold=50).exists())

    def test_zero_or_missing_budget_does_nothing(self):
        self.transaction('10000')
        self.assertEqual(check_traffic_budgets_service(today=date(2026, 12, 8)), 0)

        set_budget_service(platform=TrafficPlatform.GOOGLE, month=date(2026, 12, 1), amount=Decimal('0'))
        self.assertEqual(check_traffic_budgets_service(today=date(2026, 12, 8)), 0)
        self.assertEqual((TrafficBudgetAlert.objects.count(), Notification.objects.count()), (0, 0))


class BudgetConfigAndPermissionTests(TrafficBudgetBase):
    def test_thresholds_are_validated_deduplicated_and_sorted(self):
        for thresholds in ([0], [1001], [-1], [1.5], ['50']):
            with self.subTest(thresholds=thresholds), self.assertRaises(ValidationError):
                update_budget_config_service(thresholds=thresholds, google_subgroup_id=None)

        config = update_budget_config_service(thresholds=[100, 50, 90, 50], google_subgroup_id=self.google.id)
        self.assertEqual(config.thresholds, [50, 90, 100])
        with self.assertRaises(ValidationError):
            update_budget_config_service(thresholds=[50], google_subgroup_id=999999)

    def test_finance_can_read_but_only_admin_can_change_budgets(self):
        response = self.api('get', '/traffic/budget?month=2026-12-01', user=self.finance)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(set(response.json()), {'thresholds', 'google_subgroup_id', 'status', 'budgets'})

        config_body = {'thresholds': [50, 90, 100], 'google_subgroup_id': self.google.id}
        budget_body = {'platform': 'google', 'month': '2026-12-18', 'amount': '5000'}
        self.assertEqual(self.api('put', '/traffic/budget/config', config_body, user=self.finance).status_code, 403)
        self.assertEqual(self.api('put', '/traffic/budget', budget_body, user=self.finance).status_code, 403)

        self.assertEqual(self.api('put', '/traffic/budget/config', config_body).status_code, 200)
        response = self.api('put', '/traffic/budget', budget_body)
        self.assertEqual(response.status_code, 200, response.content)
        budget_id = response.json()['id']
        self.assertEqual(response.json()['month'], '2026-12-01')
        self.assertEqual(self.api('delete', f'/traffic/budget/{budget_id}', user=self.finance).status_code, 403)
        self.assertEqual(self.api('delete', f'/traffic/budget/{budget_id}').status_code, 204)
