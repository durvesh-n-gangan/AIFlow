from django.conf import settings
from django.db import models

from .fields import EncryptedTextField
from .registry import get_provider


class Credential(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="credentials")
    name = models.CharField(max_length=120)
    provider = models.CharField(max_length=60)
    secret = EncryptedTextField(blank=True, default="")
    # Non-secret extras: base_url, auth_type, header_name, organization, ...
    config = models.JSONField(default=dict, blank=True)
    hint = models.CharField(max_length=12, blank=True, default="")  # last 4 chars for display
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("user", "name")]
        ordering = ["provider", "name"]

    def __str__(self):
        return f"{self.name} ({self.provider})"

    @property
    def provider_obj(self):
        return get_provider(self.provider)

    def set_secret(self, raw):
        self.secret = raw or ""
        self.hint = ("…" + raw[-4:]) if raw and len(raw) >= 4 else ""
