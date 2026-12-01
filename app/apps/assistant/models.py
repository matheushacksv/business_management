from django.db import models


class Conversation(models.Model):
    """One chat with the admin assistant. `messages` is the Messages API history as sent (content blocks
    included, thinking too): it is replayed as is on the next turn, never edited."""

    user = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='assistant_conversations')
    title = models.CharField(max_length=120, blank=True)  # first question
    messages = models.JSONField(default=list)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']


class ActionStatus(models.TextChoices):
    PENDING = 'pending', 'Pendente'
    CONFIRMED = 'confirmed', 'Confirmada'
    CANCELLED = 'cancelled', 'Cancelada'
    FAILED = 'failed', 'Falhou'


class Action(models.Model):
    """Change proposed by the assistant (a `propose_*` tool call). It runs only when the user confirms it."""

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='actions')
    tool_use_id = models.CharField(max_length=64, db_index=True)
    kind = models.CharField(max_length=40)
    params = models.JSONField()  # validated arguments, replayed on confirm
    title = models.CharField(max_length=120)
    lines = models.JSONField(default=list)  # what the card shows, list[str]
    link = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=10, choices=ActionStatus.choices, default=ActionStatus.PENDING)
    result = models.TextField(blank=True)
    reported = models.BooleanField(default=False)  # outcome already told to the model
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
