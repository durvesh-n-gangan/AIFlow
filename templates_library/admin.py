from django.contrib import admin

from .models import Template


@admin.register(Template)
class TemplateAdmin(admin.ModelAdmin):
    list_display = ["id", "name", "category", "is_builtin", "user", "created_at"]
    list_filter = ["is_builtin", "category"]
