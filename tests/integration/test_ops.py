"""Step 9: observability and resilience — reaper, healthz, schedules, logging."""
import json
import logging
from datetime import timedelta

import pytest
from django.db import OperationalError
from django.utils import timezone

from execution.models import Run, RunStep
from execution.services import fire_due_schedules, reap_stale_runs
from pipelines.models import Schedule
from tests.factories import linear_workflow

pytestmark = pytest.mark.django_db


def _running(user, started_ago, step_progress_ago=None, status="running"):
    run = Run.objects.create(user=user, workflow_name="w", status=status, graph={},
                             started_at=timezone.now() - started_ago)
    if step_progress_ago is not None:
        RunStep.objects.create(run=run, node_uid="a", node_type="x", status="running",
                               started_at=timezone.now() - step_progress_ago)
    return run


def test_reaper_fails_only_stale_runs(user, settings):
    settings.AIFLOW = {**settings.AIFLOW, "RUN_STALE_AFTER": 600}
    stale = _running(user, timedelta(hours=2))
    stale_cancel = _running(user, timedelta(hours=2), status="cancel_requested")
    fresh = _running(user, timedelta(minutes=1))
    busy = _running(user, timedelta(hours=2), step_progress_ago=timedelta(minutes=2))
    stuck_step = _running(user, timedelta(hours=3), step_progress_ago=timedelta(hours=2))
    done = Run.objects.create(user=user, workflow_name="w", status="succeeded", graph={},
                              started_at=timezone.now() - timedelta(days=1))
    assert reap_stale_runs() == 3
    for run, expected in ((stale, "failed"), (stale_cancel, "failed"), (fresh, "running"), (busy, "running"),
                          (stuck_step, "failed"), (done, "succeeded")):
        run.refresh_from_db()
        assert run.status == expected, run
    assert "stalled" in stale.error and stale.finished_at is not None
    assert stuck_step.steps.get().status == "failed"


def test_reaper_never_overwrites_a_run_that_just_finished(user, settings, monkeypatch):
    settings.AIFLOW = {**settings.AIFLOW, "RUN_STALE_AFTER": 600}
    run = _running(user, timedelta(hours=2))
    from execution import services

    real = services._stale_candidates

    def finish_first(*a, **k):
        ids = list(real(*a, **k))
        Run.objects.filter(pk=run.pk).update(status="succeeded")  # worker wins the race
        return ids

    monkeypatch.setattr(services, "_stale_candidates", finish_first)
    assert reap_stale_runs() == 0
    run.refresh_from_db()
    assert run.status == "succeeded"


def test_healthz_ok_and_db_down(client, monkeypatch):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["db"] == "ok" and "queue_depth" in body and body["eager"] is True

    def broken(*a, **k):
        raise OperationalError("db gone")

    monkeypatch.setattr("config.health._db_ping", broken)
    resp = client.get("/healthz")
    assert resp.status_code == 503 and resp.json()["db"] == "error"


def test_schedules_fire_once_per_minute_and_survive_bad_rows(user, caplog):
    wf = linear_workflow(user)
    good = Schedule.objects.create(workflow=wf, cron="* * * * *", inputs={"value": "tick"})
    Schedule.objects.create(workflow=wf, cron="61 * * * *")  # invalid, must not stop the tick
    Schedule.objects.create(workflow=wf, cron="* * * * *", enabled=False)
    now = timezone.now().replace(second=5)
    with caplog.at_level(logging.WARNING, logger="aiflow.schedules"):
        assert fire_due_schedules(now) == 1
        assert fire_due_schedules(now) == 0  # same minute: deduped
    assert "61 * * * *" in caplog.text
    run = Run.objects.get(mode="schedule")
    assert run.outputs == {"result": "tick"} and run.triggered_by == f"schedule:{good.name}"
    assert fire_due_schedules(now + timedelta(minutes=1)) == 1


def test_request_id_header_round_trip(client):
    resp = client.get("/healthz", HTTP_X_REQUEST_ID="abc-123")
    assert resp["X-Request-ID"] == "abc-123"
    generated = client.get("/healthz")["X-Request-ID"]
    assert len(generated) == 32
    assert client.get("/healthz", HTTP_X_REQUEST_ID="bad id\nwith newline")["X-Request-ID"] != "bad id\nwith newline"


def test_json_log_formatter_includes_request_id():
    from config.logging import JsonFormatter, request_id_var

    token = request_id_var.set("rid-1")
    try:
        record = logging.LogRecord("aiflow.engine", logging.INFO, __file__, 1, "run %s finished", (7,), None)
        record.run_id = 7
        payload = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert payload["msg"] == "run 7 finished" and payload["request_id"] == "rid-1"
    assert payload["level"] == "INFO" and payload["logger"] == "aiflow.engine" and payload["run_id"] == 7


def test_engine_logs_lifecycle(user, caplog):
    from tests.factories import run_sync

    with caplog.at_level(logging.INFO, logger="aiflow.engine"):
        run = run_sync(user, linear_workflow(user), {"value": "x"})
    assert f"run {run.id} succeeded" in caplog.text
