from django.core.management.base import BaseCommand

from apps.sales import services
from apps.sales.models import ContractSignature, SignatureStatus


class Command(BaseCommand):
    help = 'Checks every pending sale contract on ZapSign and signs sales whose clients have all signed.'

    def handle(self, *args, **options):
        checked = signed = 0
        pending = ContractSignature.objects.filter(status=SignatureStatus.PENDING)
        for signature in pending.iterator():
            checked += 1
            refreshed = services._refresh_contract_signature(signature=signature, force=True)
            signed += refreshed.status == SignatureStatus.SIGNED
        self.stdout.write(f'Contract signatures checked: {checked}; signed: {signed}')
