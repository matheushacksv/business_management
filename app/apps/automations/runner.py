import logging
from collections import defaultdict
from datetime import timedelta

import pghistory
from django.core.exceptions import ValidationError
from django.db import transaction
from django.tasks import task
from django.utils import timezone

from apps.automations.actions import WhatsAppStickerRetry, execute_action
from apps.automations.graph import condition_matches
from apps.automations.models import AutomationRun, AutomationRunStep, NodeType, RunStatus
from apps.integrations.errors import RetryableIntegrationError


logger = logging.getLogger(__name__)
RETRY_MINUTES = (1, 5, 15)
TERMINAL = (RunStatus.SUCCEEDED, RunStatus.SKIPPED, RunStatus.FAILED)


def _schedule(run, delay):
    run.status = RunStatus.WAITING
    run.run_after = timezone.now() + delay
    run.save(update_fields=['status', 'run_after', 'pending_nodes'])
    backend = 'default' if run_automation.get_backend().supports_defer else 'deferred'
    run_automation.using(backend=backend, run_after=run.run_after).enqueue(run.pk)


def _finish(run, status, error=''):
    run.status = status
    run.finished_at = timezone.now()
    run.error = error
    run.run_after = None
    run.save(update_fields=['status', 'finished_at', 'error', 'run_after', 'pending_nodes'])


def _graph_index(graph):
    nodes = {node['id']: node for node in graph['nodes']}
    edges = defaultdict(list)
    for edge in graph['edges']:
        edges[edge['source']].append(edge)
    for outgoing in edges.values():
        outgoing.sort(key=lambda edge: nodes[edge['target']]['position']['y'])
    return nodes, edges


def _failure(run, node, exc):
    retryable = isinstance(exc, RetryableIntegrationError)
    if isinstance(exc, ValidationError):
        message = ' '.join(exc.messages)
    else:
        logger.exception('Automation run %s failed at node %s', run.pk, node['id'])
        message = 'Falha inesperada ao executar o nó.'
    output = {'whatsapp_text_destination': exc.destination, **exc.sent} if isinstance(exc, WhatsAppStickerRetry) else {}
    step = AutomationRunStep.objects.create(
        run=run, node_id=node['id'], type=node['type'], status=RunStatus.FAILED, error=message, output=output,
    )
    if retryable:
        attempt = run.steps.filter(node_id=step.node_id, status=RunStatus.FAILED).count()
        if attempt <= len(RETRY_MINUTES):
            _schedule(run, timedelta(minutes=RETRY_MINUTES[attempt - 1]))
            return
    _finish(run, RunStatus.FAILED, message)


def _execute_node(run, node, outgoing):
    node_id, kind, data = node['id'], node['type'], node['data']
    done = (RunStatus.SUCCEEDED, RunStatus.SKIPPED)
    if run.steps.filter(node_id=node_id, status__in=done).exists():
        run.pending_nodes.pop(0)
        run.save(update_fields=['pending_nodes'])
        return True

    status, output, delay = RunStatus.SUCCEEDED, {}, None
    try:
        with transaction.atomic():
            if kind == NodeType.ACTION:
                with pghistory.context(source='automation', user=run.automation.created_by_id):
                    status, output = execute_action(run=run, node_id=node_id, data=data)
            elif kind == NodeType.CONDITION:
                branch = 'yes' if condition_matches(run.context, data) else 'no'
                output = {'branch': branch}
                outgoing = [edge for edge in outgoing if edge['sourceHandle'] == branch]
            elif kind == NodeType.WAIT:
                delay = timedelta(**{data['unit']: data['amount']})
    except Exception as exc:
        _failure(run, node, exc)
        return False

    run.pending_nodes[:1] = [edge['target'] for edge in outgoing]
    if delay is not None:
        _schedule(run, delay)
        output = {'run_after': run.run_after.isoformat()}
    AutomationRunStep.objects.create(run=run, node_id=node_id, type=kind, status=status, output=output)
    run.save(update_fields=['pending_nodes'])
    return delay is None


@task
def run_automation(run_id: int):
    """Process one node per transaction. The run lock serializes duplicate deliveries."""
    index = None
    while True:
        with transaction.atomic():
            run = AutomationRun.objects.select_for_update(of=('self',)).select_related('automation__created_by').filter(
                pk=run_id,
            ).first()
            if run is None or run.status in TERMINAL:
                return
            now = timezone.now()
            if run.run_after and run.run_after > now:
                return
            if run.status != RunStatus.RUNNING:
                run.status = RunStatus.RUNNING
                run.started_at = run.started_at or now
                run.run_after = None
                run.save(update_fields=['status', 'started_at', 'run_after'])
            if not run.pending_nodes:
                _finish(run, RunStatus.SUCCEEDED)
                return
            if index is None:
                index = _graph_index(run.graph)
            nodes, edges = index
            node_id = run.pending_nodes[0]
            if not _execute_node(run, nodes[node_id], edges[node_id]):
                return
