from __future__ import annotations

from django.db.models import Q, Sum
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


def month_bounds(now=None):
    """[start, end) of the current UTC calendar month — index-friendly range."""
    now = now or timezone.now()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return start, end


def month_spend(user, workflow=None) -> float:
    start, end = month_bounds()
    qs = UsageRecord.objects.filter(user=user, created_at__gte=start, created_at__lt=end)
    if workflow is not None:
        qs = qs.filter(workflow=workflow)
    return qs.aggregate(total=Sum("cost"))["total"] or 0.0


def month_spend_by_scope(user) -> dict:
    """This month's spend for every scope in one grouped query:
    ``{workflow_id: total, ..., None: account_total}``."""
    start, end = month_bounds()
    rows = list(UsageRecord.objects.filter(user=user, created_at__gte=start, created_at__lt=end)
                .order_by().values("workflow_id").annotate(total=Sum("cost")))
    spend = {r["workflow_id"]: r["total"] or 0.0 for r in rows if r["workflow_id"] is not None}
    spend[None] = sum(r["total"] or 0.0 for r in rows)
    return spend


def applicable_limits(user, workflow=None):
    scope = Q(workflow__isnull=True)
    if workflow is not None:
        scope |= Q(workflow=workflow)
    return list(BudgetLimit.objects.filter(user=user).filter(scope).select_related("workflow"))


def _pause(limit, spend):
    from blocks.context import PauseExecution

    scope = limit.workflow.name if limit.workflow else "account"
    raise PauseExecution("budget", {
        "scope": scope,
        "limit": limit.monthly_limit_usd,
        "spend": round(spend, 4),
        "message": (f"Monthly budget for {scope} "
                    f"(${limit.monthly_limit_usd:.2f}) is exhausted — "
                    f"approve to continue this run anyway."),
    })


class BudgetGate:
    """Budget check for one run. Each limit's month-to-date spend is read once,
    then kept current in memory as this run records usage — so an agent loop
    making 20 calls costs 1 aggregate query per limit instead of 20.
    ``run.budget_override`` (set by an approval) bypasses the gate."""

    def __init__(self, run):
        self.run = run
        self._state = None  # [[limit, spend], ...]

    def check(self):
        if self.run is None or getattr(self.run, "budget_override", False):
            return
        if self._state is None:
            self._state = [[limit, month_spend(self.run.user, workflow=limit.workflow)]
                           for limit in applicable_limits(self.run.user, self.run.workflow)]
        for limit, spend in self._state:
            if spend >= limit.monthly_limit_usd:
                _pause(limit, spend)

    def add(self, cost):
        if cost and self._state is not None:
            for entry in self._state:
                entry[1] += cost


def check_budget(run):
    """One-shot gate (no memo) — kept for callers outside a run's lifetime."""
    BudgetGate(run).check()


def account_budget_exhausted(user) -> bool:
    """True when an account-wide cap is reached (used to pause KB ingestion)."""
    spend = None
    for limit in BudgetLimit.objects.filter(user=user, workflow__isnull=True):
        spend = month_spend(user) if spend is None else spend
        if spend >= limit.monthly_limit_usd:
            return True
    return False
