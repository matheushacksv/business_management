from django.conf import settings
from django.db import models
import pghistory


class Trigger(models.TextChoices):
    SALE_CREATED = 'sale_created', 'Venda criada'
    CONTRACT_SIGNED = 'contract_signed', 'Contrato assinado'


class NodeType(models.TextChoices):
    TRIGGER = 'trigger', 'Gatilho'
    CONDITION = 'condition', 'Condição'
    WAIT = 'wait', 'Espera'
    ACTION = 'action', 'Ação'


class RunStatus(models.TextChoices):
    PENDING = 'pending', 'Pendente'
    RUNNING = 'running', 'Em execução'
    WAITING = 'waiting', 'Em espera'
    SUCCEEDED = 'succeeded', 'Concluído'
    FAILED = 'failed', 'Falhou'
    SKIPPED = 'skipped', 'Ignorado'


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class Automation(models.Model):
    name = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    active = models.BooleanField(default=False)
    trigger = models.CharField(max_length=20, choices=Trigger.choices)
    company = models.ForeignKey('companies.Company', on_delete=models.PROTECT, null=True, blank=True)
    graph = models.JSONField(default=dict)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name', 'id']
        indexes = [models.Index(fields=['trigger', 'company'], condition=models.Q(active=True),
                                name='automation_active_trigger_idx')]

    def __str__(self):
        return self.name


@pghistory.track(pghistory.InsertEvent(), pghistory.UpdateEvent(), pghistory.DeleteEvent())
class AutomationSticker(models.Model):
    name = models.CharField(max_length=160)
    file = models.FileField(upload_to='automation-stickers/')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name', 'id']

    def __str__(self):
        return self.name


class AutomationRun(models.Model):
    automation = models.ForeignKey(Automation, on_delete=models.CASCADE, related_name='runs')
    trigger = models.CharField(max_length=20, choices=Trigger.choices)
    sale = models.ForeignKey('sales.Sale', on_delete=models.SET_NULL, null=True, related_name='+')
    context = models.JSONField()
    graph = models.JSONField()  # immutable execution snapshot
    status = models.CharField(max_length=12, choices=RunStatus.choices, default=RunStatus.PENDING)
    test = models.BooleanField(default=False)
    pending_nodes = models.JSONField(default=list)
    run_after = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['automation', '-id'])]
        constraints = [
            models.UniqueConstraint(fields=['automation', 'sale', 'trigger'],
                                    condition=models.Q(test=False, sale__isnull=False),
                                    name='automation_run_once_per_sale_trigger'),
        ]


class AutomationRunStep(models.Model):
    run = models.ForeignKey(AutomationRun, on_delete=models.CASCADE, related_name='steps')
    node_id = models.CharField(max_length=255)
    type = models.CharField(max_length=10, choices=NodeType.choices)
    status = models.CharField(max_length=12, choices=RunStatus.choices)
    output = models.JSONField(default=dict)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
        indexes = [models.Index(fields=['run', 'node_id'])]
        constraints = [
            models.UniqueConstraint(fields=['run', 'node_id'],
                                    condition=models.Q(status=RunStatus.SUCCEEDED),
                                    name='automation_step_succeeded_once'),
        ]
