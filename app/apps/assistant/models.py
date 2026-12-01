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
