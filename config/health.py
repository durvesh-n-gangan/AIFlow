"""GET /healthz — liveness/readiness for systemd, compose and uptime checks.

Unauthenticated on purpose and reveals nothing sensitive: DB reachability,
task-queue depth and whether tasks run inline (eager mode).
"""
from django.conf import settings
from django.db import DatabaseError, connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET


def _db_ping():
    with connection.cursor() as cur:
        cur.execute("SELECT 1")
        cur.fetchone()


def _queue_depth():
    try:
        from huey.contrib.djhuey import HUEY

        return HUEY.pending_count()
    except Exception:  # noqa: BLE001 — queue stats are best-effort
        return None


@require_GET
def healthz(request):
    body = {"db": "ok", "queue_depth": _queue_depth(), "eager": bool(settings.TASKS_EAGER)}
    try:
        _db_ping()
    except DatabaseError:
        body["db"] = "error"
        return JsonResponse(body, status=503)
    return JsonResponse(body)
