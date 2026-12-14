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
    """Once a minute (worker mode only): fire due schedules."""
    from .services import fire_due_schedules

    fire_due_schedules()


@db_periodic_task(crontab(minute="*/5"))
def reap_stale_runs_tick():
    """Every 5 minutes (worker mode only): fail runs whose worker died."""
    from .services import reap_stale_runs

    reap_stale_runs()
