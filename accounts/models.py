from django.conf import settings
from django.db import models


def default_settings():
    return {
        "default_chat_credential": None,   # credential id
        "default_chat_model": "",
        "default_embed_credential": None,
        "default_embed_model": "",
        "notify_email": "",
    }


class UserSettings(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="aiflow_settings")
    defaults = models.JSONField(default=default_settings)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"settings:{self.user_id}"
