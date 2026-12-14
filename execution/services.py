"""Starting runs.

A Run always executes against a *snapshot* of the workflow graph taken at
start time, so edits made while a run is queued/paused never corrupt it.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone

from .models import Run

log = logging.getLogger("aiflow.engine")
sched_log = logging.getLogger("aiflow.schedules")


ACTIVE = ["queued", "running", "cancel_requested"]  # waiting runs hold no worker
EXTERNAL_MODES = ("api", "webhook")


class RunLimitReached(Exception):
    """The pipeline already has as many active runs as the server allows."""


def snapshot_workflow(workflow) -> dict:
    return workflow.graph()


def start_run(user, workflow, *, mode="manual", inputs=None, triggered_by="",
              parent_run=None) -> Run:
    """Create a Run and hand it to the task layer. Raises RunLimitReached when
    an API or webhook caller would exceed MAX_CONCURRENT_RUNS."""
    from .engine import _jsonable  # local import to avoid cycles

    with transaction.atomic():
        if mode in EXTERNAL_MODES:
            # Lock the pipeline so two callers can't both take the last slot
            # (SQLite has no row locks, but its transactions already take turns).
            type(workflow).objects.select_for_update().get(pk=workflow.pk)
            if Run.objects.filter(workflow=workflow, status__in=ACTIVE).count() >= \
                    settings.AIFLOW["MAX_CONCURRENT_RUNS"]:
                raise RunLimitReached
        run = Run.objects.create(
            workflow=workflow,
            workflow_name=workflow.name,
            user=user,
            status="queued",
            mode=mode,
            triggered_by=triggered_by[:200],
            parent_run=parent_run,
            graph=snapshot_workflow(workflow),
            inputs=_jsonable(inputs or {}),
        )
    enqueue_run(run.id)  # outside the transaction: in eager mode this executes the whole run
    return run


def cancel_run(run) -> bool:
    """Cancel a run. Queued/waiting runs end immediately (and their open steps
    are closed); a running run gets ``cancel_requested`` and the engine stops
    before its next node. Returns False if the run had already finished."""
    from django.utils import timezone

    from .engine import _close_open_steps, _transition

    if _transition(run, "cancelled", ["queued", "waiting"], finished_at=timezone.now()):
        _close_open_steps(run, "Run cancelled.")
        return True
    return _transition(run, "cancel_requested", ["running"])


def resolve_waiting_step(run, decision, *, step_id=None, value=None, has_value=False):
    """Apply a reviewer decision to a paused run and requeue it.

    * human approval: the decision (and optional edited value) is stored on the
      step; the Approval block consumes it on resume (reject → ``rejected`` port).
    * budget gate: approve sets ``budget_override`` and retries the step;
      reject cancels the run.
    Raises ValueError with a user-facing message on invalid input.
    """
    from django.utils import timezone

    from .engine import _close_open_steps, _transition

    if run.status != "waiting":
        raise ValueError("Run is not waiting.")
    if decision not in ("approve", "reject"):
        raise ValueError("decision must be approve or reject.")
    step = run.steps.filter(id=step_id, status="waiting").first() if step_id else None
    step = step or run.steps.filter(status="waiting").first()
    if step is None:
        raise ValueError("No waiting step found.")

    if step.pause_kind == "budget":
        if decision == "reject":
            if _transition(run, "cancelled", ["waiting"], finished_at=timezone.now(),
                           error="Budget gate rejected."):
                _close_open_steps(run, "Budget gate rejected.")
            return run
        step.status = "pending"
        step.pause_kind = ""
        step.pause_payload = {}
        step.approval = {}
        step.save()
        fields = {"budget_override": True}
    else:
        approval = {"decision": decision, "at": timezone.now().isoformat()}
        if has_value:
            approval["value"] = value
        step.approval = approval
        step.save(update_fields=["approval"])
        fields = {}
    if _transition(run, "queued", ["waiting"], **fields):
        enqueue_run(run.id)
    return run


def enqueue_run(run_id: int):
    """Queue a run. With ``TASKS_EAGER`` (Huey immediate mode) this executes
    synchronously in-process; with a worker it lands on the queue. The call is
    identical either way — Huey decides based on its ``immediate`` flag."""
    from .tasks import run_pipeline_task

    run_pipeline_task(run_id)


# ---- resilience ---------------------------------------------------------------

def _stale_candidates(cutoff):
    """Ids of running/cancel_requested runs whose last sign of life (start or
    any step start/finish) is older than ``cutoff``."""
    return (Run.objects.filter(status__in=["running", "cancel_requested"], started_at__lt=cutoff)
            .annotate(last_step=Max(Greatest(Coalesce("steps__finished_at", "steps__started_at"),
                                              Coalesce("steps__started_at", "steps__finished_at"))))
            .annotate(last_seen=Coalesce("last_step", "started_at"))
            .filter(last_seen__lt=cutoff)
            .values_list("id", flat=True))


def reap_stale_runs(now=None) -> int:
    """Mark runs stuck in ``running`` as failed (worker crash, gunicorn timeout
    in eager mode). Compare-and-set: a run a live worker just finished is never
    overwritten. Returns the number of runs reaped."""
    from .engine import _close_open_steps, _transition

    now = now or timezone.now()
    cutoff = now - timedelta(seconds=settings.AIFLOW.get("RUN_STALE_AFTER", 1800))
    reaped = 0
    for run in Run.objects.filter(id__in=list(_stale_candidates(cutoff))):
        if _transition(run, "failed", ["running", "cancel_requested"], finished_at=now,
                       error="Run stalled (worker stopped or timed out) — marked failed by the reaper."):
            _close_open_steps(run, "Run stalled.")
            log.warning("reaped stale run %s", run.id, extra={"run_id": run.id})
            reaped += 1
    return reaped


def fire_due_schedules(now=None) -> int:
    """Start every enabled schedule whose cron matches ``now`` (UTC minute).
    ``last_fired`` stores the minute stamp so a restarted/overlapping worker
    never double-fires; a bad row is logged and skipped. Returns runs started."""
    from core import cronlite
    from pipelines.models import Schedule

    now = now or timezone.now()
    stamp = now.strftime("%Y-%m-%dT%H:%M")
    fired = 0
    for sched in Schedule.objects.filter(enabled=True).select_related("workflow", "workflow__user"):
        try:
            if sched.last_fired == stamp or not cronlite.matches(sched.cron, now):
                continue
            # claim the minute atomically before starting the run
            if not Schedule.objects.filter(pk=sched.pk).exclude(last_fired=stamp).update(last_fired=stamp):
                continue
            start_run(sched.workflow.user, sched.workflow, mode="schedule", inputs=sched.inputs or {},
                      triggered_by=f"schedule:{sched.name}")
            fired += 1
        except Exception:  # noqa: BLE001 — one bad schedule must not kill the tick
            sched_log.warning("schedule %s (%r) failed to fire", sched.pk, sched.cron, exc_info=True)
    return fired
