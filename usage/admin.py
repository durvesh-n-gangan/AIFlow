from django.contrib import admin

from .models import BudgetLimit, UsageRecord


@admin.register(UsageRecord)
class UsageRecordAdmin(admin.ModelAdmin):
    list_display = ["id", "user", "provider", "model", "prompt_tokens",
                    "completion_tokens", "cost", "created_at"]
    list_filter = ["provider"]
    date_hierarchy = "created_at"


@admin.register(BudgetLimit)
class BudgetLimitAdmin(admin.ModelAdmin):
    list_display = ["id", "user", "workflow", "monthly_limit_usd"]
