import logging

from django.db import transaction
from django.db.models import Q

from apps.automations.graph import snapshot_sale, validate_graph
from apps.automations.models import Automation, AutomationRun, Trigger
from apps.automations.runner import run_automation
from apps.sales.models import Sale


logger = logging.getLogger(__name__)


def run_defaults(*, automation, context):
    root = validate_graph(graph=automation.graph, trigger=automation.trigger, active=True)
    return {'context': context, 'graph': automation.graph, 'pending_nodes': [root]}


def fire_trigger(trigger: str, *, sale_id: int) -> None:
    """Create and enqueue runs after a sale transaction commits, without affecting the caller."""
    try:
        if trigger not in Trigger.values:
            raise ValueError(f'Unknown automation trigger: {trigger}')
        sale = Sale.objects.select_related('company', 'contact', 'plan', 'product', 'salesperson').filter(pk=sale_id).first()
        if sale is None:
            return
        automations = list(Automation.objects.filter(active=True, trigger=trigger).filter(
            Q(company_id=sale.company_id) | Q(company_id__isnull=True),
        ))
        if not automations:
            return
        context = snapshot_sale(sale=sale)
        for automation in automations:
            try:
                with transaction.atomic():
                    run, created = AutomationRun.objects.get_or_create(
                        automation=automation, sale=sale, trigger=trigger, test=False,
                        defaults=run_defaults(automation=automation, context=context),
                    )
                    if created:
                        run_automation.enqueue(run.pk)
            except Exception:
                logger.exception('Unable to enqueue automation %s for sale %s (%s)', automation.pk, sale_id, trigger)
    except Exception:
        logger.exception('Unable to fire %s automations for sale %s', trigger, sale_id)


def fire_after_commit(trigger: Trigger, *, sale_id: int) -> None:
    transaction.on_commit(lambda: fire_trigger(trigger, sale_id=sale_id))
