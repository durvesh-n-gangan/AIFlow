"""Starting runs.

A Run always executes against a *snapshot* of the workflow graph taken at
start time, so edits made while a run is queued/paused never corrupt it.
"""
from __future__ import annotations

from .models import Run


def snapshot_workflow(workflow) -> dict:
    return workflow.graph()


def start_run(user, workflow, *, mode="manual", inputs=None, triggered_by="",
              parent_run=None) -> Run:
    """Create a Run and hand it to the task layer."""
    from .engine import _jsonable  # local import to avoid cycles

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
    enqueue_run(run.id)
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


def enqueue_run(run_id: int):
    """Queue a run. With ``TASKS_EAGER`` (Huey immediate mode) this executes
    synchronously in-process; with a worker it lands on the queue. The call is
    identical either way — Huey decides based on its ``immediate`` flag."""
    from .tasks import run_pipeline_task

    run_pipeline_task(run_id)
