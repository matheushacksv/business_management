from django.conf import settings
from django.db import models


# ponytail: not pghistory-tracked: the state is large and autosaved every few seconds,
# so an event row per save would bloat the database. Add a snapshot-on-demand if undo across sessions is needed.
class Presentation(models.Model):
    """A sales presentation shown full screen in meetings. `state` = {meta, pool, tabs}; pool values are media URLs."""

    title = models.CharField(max_length=120)
    state = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )

    class Meta:
        ordering = ['title']

    def __str__(self):
        return self.title


class PresentationMedia(models.Model):
    """Image/video of a presentation. Shared by duplicates, so never deleted with a presentation."""

    file = models.FileField(upload_to='proposals/', max_length=255)
    content_type = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.file.name
