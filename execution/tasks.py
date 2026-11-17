"""Huey tasks.

With TASKS_EAGER=true (default) Huey runs in "immediate" mode and these
execute synchronously in-process — no worker needed. For real background
processing and schedules, set TASKS_EAGER=false and run:

    python manage.py run_huey
"""
from __future__ import annotations

from huey import crontab
from huey.contrib.djhuey import db_periodic_task, db_task


@db_task()
def run_pipeline_task(run_id: int):
    from .engine import execute_run

    execute_run(run_id)


@db_task()
def ingest_document_task(doc_id: int):
    from knowledge_base.ingest import process_document

    process_document(doc_id)


@db_periodic_task(crontab(minute="*"))
def schedules_tick():
    """Once a minute (worker mode only): fire any enabled Schedule whose cron
    matches the current UTC minute. ``last_fired`` stores the minute-stamp so
    a restarted/overlapping worker never double-fires the same minute."""
    from django.utils import timezone

    from core import cronlite
    from pipelines.models import Schedule

    from .services import start_run

    now = timezone.now()
    stamp = now.strftime("%Y-%m-%dT%H:%M")
    for sched in Schedule.objects.filter(enabled=True).select_related("workflow", "workflow__user"):
        try:
            if sched.last_fired == stamp or not cronlite.matches(sched.cron, now):
                continue
            sched.last_fired = stamp
            sched.save(update_fields=["last_fired"])
            start_run(
                sched.workflow.user,
                sched.workflow,
                mode="schedule",
                inputs=sched.inputs or {},
                triggered_by=f"schedule:{sched.name}",
            )
        except Exception:  # noqa: BLE001 — one bad schedule must not kill the tick
            continue
