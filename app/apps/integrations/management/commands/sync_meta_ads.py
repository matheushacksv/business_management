from django.core.management.base import BaseCommand, CommandError
from django.core.exceptions import ValidationError

from apps.integrations import meta_ads
from apps.integrations.models import MetaAdsConfig


class Command(BaseCommand):
    help = 'Imports the Meta Ads card charges as realized outflows (host cron, hourly).'

    def handle(self, *args, **options):
        if not meta_ads.is_configured(MetaAdsConfig.get()):
            self.stdout.write('Meta Ads not configured: nothing to do')
            return
        try:
            result = meta_ads.sync_meta_charges_service()
        except ValidationError as e:
            raise CommandError(' '.join(e.messages))
        self.stdout.write(f'created: {result["created"]}')
