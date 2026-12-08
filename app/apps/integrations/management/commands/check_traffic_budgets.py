from django.core.management.base import BaseCommand

from apps.integrations.traffic_budget import check_traffic_budgets_service


class Command(BaseCommand):
    help = 'Checks monthly paid-traffic budgets and notifies admins (host cron, hourly).'

    def handle(self, *args, **options):
        sent = check_traffic_budgets_service()
        self.stdout.write(f'notifications sent: {sent}')
