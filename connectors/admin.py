from django.contrib import admin

from .models import Credential


@admin.register(Credential)
class CredentialAdmin(admin.ModelAdmin):
    list_display = ("name", "provider", "user", "hint", "updated_at")
    exclude = ("secret",)  # never render the secret in admin forms
    readonly_fields = ("hint",)
