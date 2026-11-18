from django.conf import settings
from django.db import models


class UsageRecord(models.Model):
    """One row per provider call (chat / embed / image)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="usage_records", db_index=True)
    run = models.ForeignKey("execution.Run", on_delete=models.SET_NULL,
                            null=True, blank=True, related_name="usage_records")
    workflow = models.ForeignKey("pipelines.Workflow", on_delete=models.SET_NULL,
                                 null=True, blank=True, related_name="usage_records")
    credential = models.ForeignKey("connectors.Credential", on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="usage_records")
    provider = models.CharField(max_length=60, blank=True, default="")
    model = models.CharField(max_length=120, blank=True, default="")
    node_uid = models.CharField(max_length=64, blank=True, default="")
    prompt_tokens = models.IntegerField(default=0)
    completion_tokens = models.IntegerField(default=0)
    cost = models.FloatField(null=True, blank=True)  # None = unknown pricing
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [  # month_spend / dashboard: user (+ workflow) over a created_at range
            models.Index(fields=["user", "created_at"], name="usage_user_created_idx"),
            models.Index(fields=["workflow", "created_at"], name="usage_wf_created_idx"),
        ]


class BudgetLimit(models.Model):
    """Monthly USD cap. ``workflow=None`` = account-wide. When the month's
    estimated spend reaches the cap, runs pause for approval instead of
    silently burning keys."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="budget_limits")
    workflow = models.ForeignKey("pipelines.Workflow", on_delete=models.CASCADE,
                                 null=True, blank=True, related_name="budget_limits")
    monthly_limit_usd = models.FloatField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "workflow"], name="uniq_workflow_budget"),
            models.UniqueConstraint(fields=["user"], condition=models.Q(workflow__isnull=True),
                                    name="uniq_account_budget"),
        ]

    def __str__(self):
        scope = self.workflow.name if self.workflow else "account"
        return f"{scope}: ${self.monthly_limit_usd}/mo"
