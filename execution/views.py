"""Run management API + the two public entry points (API mode, webhooks)."""
from __future__ import annotations

import hmac
import json
import time
from urllib.parse import quote

from django.conf import settings
from django.http import FileResponse, HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_safe
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view, inline_serializer
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action, api_view, parser_classes
from rest_framework.pagination import CursorPagination
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from config.api import ErrorSerializer, int_query_param
from config.throttling import throttled, too_many

from .files import confined, save_run_file
from .models import Run, RunFile
from .openapi import input_contract, pipeline_openapi
from .serializers import RunDetailSerializer, RunListSerializer
from .services import RunLimitReached, cancel_run, enqueue_run, resolve_waiting_step, start_run

TERMINAL = {"succeeded", "failed", "cancelled"}


class RunCursorPagination(CursorPagination):
    """Newest first. Ordered by id, not created_at: the cursor needs a unique
    position, or tied rows make it fall back to an offset that new runs shift."""

    ordering = "-id"
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 200

    def get_paginated_response_schema(self, schema):
        link = {"type": ["string", "null"], "format": "uri"}  # DRF's version uses 3.0-only "nullable"
        return {"type": "object", "required": ["next", "previous", "results"],
                "properties": {"next": link, "previous": link, "results": schema}}


@extend_schema_view(list=extend_schema(parameters=[
    OpenApiParameter("workflow", int, description="Only runs of this pipeline (id)."),
    OpenApiParameter("status", str, enum=[value for value, _ in Run.STATUS]),
]))
class RunViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin,
                 viewsets.GenericViewSet):
    """Read + control runs. Creation happens via workflow ``run`` action,
    schedules, webhooks or the public API — never directly here."""

    queryset = Run.objects.none()  # model hint for the API schema; see get_queryset
    pagination_class = RunCursorPagination

    def get_queryset(self):
        qs = Run.objects.filter(user=self.request.user)
        if self.action != "list":
            return qs
        wf = int_query_param(self.request, "workflow")
        status_f = self.request.query_params.get("status")
        if wf is not None:
            qs = qs.filter(workflow_id=wf)
        if status_f:
            qs = qs.filter(status=status_f)
        return qs

    def get_serializer_class(self):
        return RunListSerializer if self.action == "list" else RunDetailSerializer

    # ---- controls -----------------------------------------------------------

    @extend_schema(
        request=inline_serializer("ApprovalDecision", {
            "decision": serializers.ChoiceField(["approve", "reject"]),
            "step_id": serializers.IntegerField(required=False, help_text="Defaults to the waiting step."),
            "value": serializers.JSONField(required=False, help_text="Edited value for a human approval."),
        }),
        responses={200: RunDetailSerializer, 400: ErrorSerializer})
    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        """Resolve a waiting step (human approval or budget gate), then requeue.

        Body: {"step_id": int, "decision": "approve"|"reject", "value": optional}
        """
        run = self.get_object()
        data = request.data or {}
        try:
            resolve_waiting_step(run, data.get("decision"), step_id=data.get("step_id"),
                                 value=data.get("value"), has_value="value" in data)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        run.refresh_from_db()
        return Response(RunDetailSerializer(run).data)

    @extend_schema(request=None, responses={200: RunDetailSerializer, 400: ErrorSerializer})
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        run = self.get_object()
        if run.status in TERMINAL:
            return Response({"detail": "Run already finished."}, status=400)
        cancel_run(run)
        run.refresh_from_db()
        return Response(RunDetailSerializer(run).data)

    @extend_schema(request=None, responses={201: RunDetailSerializer})
    @action(detail=True, methods=["post"])
    def rerun(self, request, pk=None):
        """Re-execute against the original snapshot — works even if the
        workflow was edited or deleted since."""
        old = self.get_object()
        run = Run.objects.create(
            workflow=old.workflow,
            workflow_name=old.workflow_name,
            user=request.user,
            status="queued",
            mode="manual",
            triggered_by=f"rerun:{old.uuid}",
            graph=old.graph,
            inputs=old.inputs,
        )
        enqueue_run(run.id)
        run.refresh_from_db()
        return Response(RunDetailSerializer(run).data, status=201)


# ---- file upload for run forms ----------------------------------------------

@extend_schema(
    request=inline_serializer("RunFileUpload", {"file": serializers.FileField()}),
    responses={201: inline_serializer("RunFile", {
        "id": serializers.UUIDField(), "name": serializers.CharField(),
        "mime": serializers.CharField(), "url": serializers.CharField(),
    }), 400: ErrorSerializer})
@api_view(["POST"])
@parser_classes([MultiPartParser])
def upload_run_file(request):
    """Store one multipart file and return the {id, name, mime, url} value that
    ``file``-type inputs expect."""
    f = request.FILES.get("file")
    if not f:
        return Response({"detail": "No file provided."}, status=400)
    return Response(save_run_file(request.user, f.name, f.content_type, f), status=201)


INLINE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}  # not SVG: it can carry scripts


@require_safe
def serve_file(request, file_id):
    """Download a run file: for its owner's session, or for the API key of the
    pipeline whose run produced it."""
    record = RunFile.objects.filter(id=file_id).select_related("run").first()
    raw_key = request.headers.get("X-API-Key")
    if request.user.is_authenticated:
        allowed = record is not None and record.user_id == request.user.id
    elif raw_key:
        allowed = (record is not None and record.run is not None
                   and _find_key(record.run.workflow_id, raw_key) is not None)
    else:
        return JsonResponse({"detail": "Sign in, or send the X-API-Key of the pipeline that made this file."},
                            status=403)
    if not allowed or not confined(record) or not record.file.storage.exists(record.file.name):
        return JsonResponse({"detail": "Not found."}, status=404)

    inline = record.mime in INLINE_TYPES
    accel = settings.AIFLOW.get("X_ACCEL_PREFIX")
    if accel:  # nginx sends the bytes (see deploy/nginx.conf)
        response = HttpResponse(content_type=record.mime)
        response["X-Accel-Redirect"] = accel + quote(record.file.name)
        response["Content-Disposition"] = content_disposition_header(not inline, record.name)
    else:
        response = FileResponse(record.file.open(), content_type=record.mime, as_attachment=not inline,
                                filename=record.name)
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["Cache-Control"] = "private"
    return response


# ---- public endpoints (token-authenticated, csrf-exempt) ---------------------

def _find_key(workflow_id, raw):
    from pipelines.models import PipelineApiKey

    key = PipelineApiKey.objects.filter(workflow_id=workflow_id, prefix=raw[:12]).first()
    return key if key and hmac.compare_digest(key.key_hash, PipelineApiKey.hash_key(raw)) else None


def _authed_workflow(request, workflow_uuid, allow_query_key=True):
    """Resolve workflow + validate X-API-Key. Returns ((workflow, key), None)
    or (None, JsonResponse error); calls count towards the key's rate limit."""
    from pipelines.models import Workflow

    workflow = Workflow.objects.filter(uuid=workflow_uuid).first()
    if workflow is None:
        return None, JsonResponse({"detail": "Unknown pipeline."}, status=404)
    raw = request.headers.get("X-API-Key") or ""
    via_query = False
    if not raw and allow_query_key and request.GET.get("api_key"):
        # Deprecated: query strings end up in proxy access logs and referrers.
        raw, via_query = request.GET["api_key"], True
    if not raw:
        return None, JsonResponse({"detail": "Missing X-API-Key header."}, status=401)
    key = _find_key(workflow.id, raw)
    if key is None:
        return None, JsonResponse({"detail": "Invalid API key."}, status=403)
    limited = throttled("public_run", key.pk, request)
    if limited:
        return None, limited
    key.via_query = via_query
    key.last_used = timezone.now()
    key.save(update_fields=["last_used"])
    return (workflow, key), None


@csrf_exempt
@require_http_methods(["GET", "POST"])
def public_run(request, workflow_uuid):
    """API deployment mode.

    GET  → input/output schema.
    POST → start a run with the JSON body as inputs.
           ``?sync=1`` waits (up to SYNC_RUN_TIMEOUT s) and returns outputs.
    """
    resolved, err = _authed_workflow(request, workflow_uuid)
    if err:
        return err
    workflow, key = resolved
    response = _public_run(request, workflow, key)
    if getattr(key, "via_query", False):
        response["Deprecation"] = "true"
        response["Link"] = '<X-API-Key header>; rel="alternate"'
    return response


@require_GET
def public_run_openapi(request, workflow_uuid):
    """OpenAPI 3.1 document for one pipeline — feed it to a client generator."""
    resolved, err = _authed_workflow(request, workflow_uuid, allow_query_key=False)
    if err:
        return err
    return JsonResponse(pipeline_openapi(resolved[0], request.build_absolute_uri("/").rstrip("/")))


def _validation_error(workflow):
    from pipelines.validation import validate_workflow

    problems = validate_workflow(workflow)
    if problems["errors"]:
        return JsonResponse({"detail": "Workflow has errors.", "validation": problems}, status=400)
    return None


def _busy():
    return too_many("This pipeline already has its maximum number of active runs. Try again shortly.", 10)


def _public_run(request, workflow, key):
    if request.method == "GET":
        return JsonResponse({
            "pipeline": workflow.name,
            "uuid": str(workflow.uuid),
            **input_contract(workflow.graph()),
        })

    try:
        body = json.loads(request.body or b"{}")
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        return JsonResponse({"detail": "Body must be a JSON object."}, status=400)
    invalid = _validation_error(workflow)
    if invalid:
        return invalid

    try:
        run = start_run(workflow.user, workflow, mode="api", inputs=body,
                        triggered_by=f"api:{key.prefix}")
    except RunLimitReached:
        return _busy()

    if request.GET.get("sync") in ("1", "true", "yes"):
        deadline = time.monotonic() + settings.AIFLOW.get("SYNC_RUN_TIMEOUT", 120)
        while time.monotonic() < deadline:
            run.refresh_from_db()
            if run.status in TERMINAL or run.status == "waiting":
                break
            time.sleep(0.5)
        return JsonResponse({
            "run_id": run.id, "uuid": str(run.uuid), "status": run.status,
            "outputs": run.outputs, "error": run.error,
            "usage": {
                "prompt_tokens": run.total_prompt_tokens,
                "completion_tokens": run.total_completion_tokens,
                "cost": run.total_cost,
            },
        }, status=200 if run.status == "succeeded" else 207)

    run.refresh_from_db(fields=["status"])  # eager mode has already run it
    return JsonResponse(
        {"run_id": run.id, "uuid": str(run.uuid), "status": run.status}, status=202)


@csrf_exempt
@require_http_methods(["POST"])
def webhook_trigger(request, token):
    """Webhook deployment mode. The request body becomes the run's trigger
    payload (available to blocks as {{trigger.*}} and to Input fields)."""
    from pipelines.models import WebhookTrigger

    hook = WebhookTrigger.objects.filter(token=token, enabled=True).select_related(
        "workflow", "workflow__user").first()
    if hook is None:
        return JsonResponse({"detail": "Unknown or disabled webhook."}, status=404)
    limited = throttled("webhook", hook.pk, request)
    if limited:
        return limited

    if (request.content_type or "").startswith("application/json"):
        try:
            payload = json.loads(request.body or b"{}")
            if not isinstance(payload, dict):
                payload = {"value": payload}
        except ValueError:
            return JsonResponse({"detail": "Invalid JSON body."}, status=400)
    else:
        payload = request.POST.dict()
    invalid = _validation_error(hook.workflow)
    if invalid:
        return invalid

    try:
        run = start_run(hook.workflow.user, hook.workflow, mode="webhook",
                        inputs=payload, triggered_by="webhook")
    except RunLimitReached:
        return _busy()
    run.refresh_from_db(fields=["status"])
    return JsonResponse(
        {"run_id": run.id, "uuid": str(run.uuid), "status": run.status}, status=202)
