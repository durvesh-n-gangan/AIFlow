from __future__ import annotations

from django.db.models import Sum
from django.utils import timezone

from .models import BudgetLimit, UsageRecord
from .pricing import estimate


def record_usage(user, run, workflow, credential_id, provider, model,
                 node_uid, usage) -> float | None:
    """Persist one provider call; return its estimated cost (None=unknown)."""
    prompt = int((usage or {}).get("prompt_tokens") or 0)
    completion = int((usage or {}).get("completion_tokens") or 0)
    cost = estimate(model, prompt, completion)
    UsageRecord.objects.create(
        user=user, run=run, workflow=workflow, credential_id=credential_id,
        provider=provider or "", model=model or "", node_uid=node_uid or "",
        prompt_tokens=prompt, completion_tokens=completion, cost=cost,
    )
    return cost


def month_spend(user, workflow=None) -> float:
    now = timezone.now()
    qs = UsageRecord.objects.filter(
        user=user, created_at__year=now.year, created_at__month=now.month)
    if workflow is not None:
        qs = qs.filter(workflow=workflow)
    return qs.aggregate(total=Sum("cost"))["total"] or 0.0


def check_budget(run):
    """Raise PauseExecution("budget", …) if any applicable monthly cap is hit.
    ``run.budget_override`` (set by an approval) bypasses the gate."""
    from blocks.context import PauseExecution

    if getattr(run, "budget_override", False):
        return
    limits = BudgetLimit.objects.filter(user=run.user).filter(
        workflow__isnull=True) | BudgetLimit.objects.filter(
        user=run.user, workflow=run.workflow)
    for limit in limits:
        spend = month_spend(run.user, workflow=limit.workflow)
        if spend >= limit.monthly_limit_usd:
            scope = limit.workflow.name if limit.workflow else "account"
            raise PauseExecution("budget", {
                "scope": scope,
                "limit": limit.monthly_limit_usd,
                "spend": round(spend, 4),
                "message": (f"Monthly budget for {scope} "
                            f"(${limit.monthly_limit_usd:.2f}) is exhausted — "
                            f"approve to continue this run anyway."),
            })
