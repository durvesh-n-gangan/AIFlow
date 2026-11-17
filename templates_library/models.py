from django.conf import settings
from django.db import models


class Template(models.Model):
    """A reusable workflow snapshot (export format). ``user=None`` marks the
    seeded built-ins; users can also publish their own from any workflow."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             null=True, blank=True, related_name="templates")
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True, default="")
    category = models.CharField(max_length=60, blank=True, default="General")
    snapshot = models.JSONField(default=dict)  # pipelines.services export format
    required_providers = models.JSONField(default=list, blank=True)
    is_builtin = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_builtin", "category", "name"]

    def __str__(self):
        return self.name
