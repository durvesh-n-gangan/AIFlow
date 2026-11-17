"""Run management API + the two public entry points (API mode, webhooks)."""
from __future__ import annotations

import json
import time
import uuid as uuid_mod

from django.conf import settings
from django.core.files.storage import default_storage
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from rest_framework import mixins, viewsets
from rest_framework.decorators import action, api_view
from rest_framework.response import Response

from .models import Run
from .serializers import RunDetailSerializer, RunListSerializer
from .services import enqueue_run, start_run

TERMINAL = {"succeeded", "failed", "cancelled"}


class RunViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin,
                 viewsets.GenericViewSet):
    """Read + control runs. Creation happens via workflow ``run`` action,
    schedules, webhooks or the public API — never directly here."""

    def get_queryset(self):
        qs = Run.objects.filter(user=self.request.user).order_by("-created_at")
        wf = self.request.query_params.get("workflow")
        status_f = self.request.query_params.get("status")
        if wf:
            qs = qs.filter(workflow_id=wf)
        if status_f:
            qs = qs.filter(status=status_f)
        return qs

    def get_serializer_class(self):
        return RunListSerializer if self.action == "list" else RunDetailSerializer

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset()[:200]
        return Response(self.get_serializer(qs, many=True).data)

    # ---- controls -----------------------------------------------------------

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        """Resolve a waiting step (human approval or budget gate), then requeue.

        Body: {"step_id": int, "decision": "approve"|"reject", "value": optional}
        """
        run = self.get_object()
        if run.status != "waiting":
            return Response({"detail": "Run is not waiting."}, status=400)
        decision = (request.data or {}).get("decision")
        if decision not in ("approve", "reject"):
            return Response({"detail": "decision must be approve or reject."}, status=400)
        step = run.steps.filter(id=(request.data or {}).get("step_id"), status="waiting").first()
        if step is None:
            step = run.steps.filter(status="waiting").first()
        if step is None:
            return Response({"detail": "No waiting step found."}, status=400)

        if step.pause_kind == "budget":
            if decision == "reject":
                run.status = "cancelled"
                run.error = "Budget gate rejected."
                run.finished_at = timezone.now()
                run.save(update_fields=["status", "error", "finished_at"])
                step.status = "failed"
                step.error = "Budget gate rejected."
                step.finished_at = timezone.now()
                step.save()
                return Response(RunDetailSerializer(run).data)
            run.budget_override = True
            step.status = "pending"
            step.pause_kind = ""
            step.pause_payload = {}
            step.approval = {}
            step.save()
        else:  # human approval — engine consumes step.approval on resume
            approval = {"decision": decision, "at": timezone.now().isoformat()}
            if "value" in (request.data or {}):
                approval["value"] = request.data.get("value")
            step.approval = approval
            step.save(update_fields=["approval"])

        run.status = "queued"
        run.save(update_fields=["status", "budget_override"])
        enqueue_run(run.id)
        run.refresh_from_db()
        return Response(RunDetailSerializer(run).data)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        run = self.get_object()
        if run.status in TERMINAL:
            return Response({"detail": "Run already finished."}, status=400)
        if run.status in ("queued", "waiting"):
            run.status = "cancelled"
            run.finished_at = timezone.now()
            run.save(update_fields=["status", "finished_at"])
        else:  # running — engine polls for this between steps
            run.status = "cancel_requested"
            run.save(update_fields=["status"])
        return Response(RunDetailSerializer(run).data)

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

@api_view(["POST"])
def upload_run_file(request):
    """Accept one multipart file; store under MEDIA_ROOT/run_uploads/.
    Returns the {path, name, mime, url} dict that ``file``-type ports expect."""
    f = request.FILES.get("file")
    if not f:
        return Response({"detail": "No file provided."}, status=400)
    safe_name = f.name.replace("/", "_").replace("\\", "_")[-100:]
    rel = f"run_uploads/{uuid_mod.uuid4().hex[:10]}_{safe_name}"
    saved = default_storage.save(rel, f)
    return Response({
        "path": saved,
        "name": safe_name,
        "mime": f.content_type or "application/octet-stream",
        "url": settings.MEDIA_URL + saved,
    }, status=201)


# ---- public endpoints (token-authenticated, csrf-exempt) ---------------------

def _authed_workflow(request, workflow_uuid):
    """Resolve workflow + validate X-API-Key. Returns (workflow, key) or
    (None, JsonResponse error)."""
    from pipelines.models import PipelineApiKey, Workflow

    workflow = Workflow.objects.filter(uuid=workflow_uuid).first()
    if workflow is None:
        return None, JsonResponse({"detail": "Unknown pipeline."}, status=404)
    raw = request.headers.get("X-API-Key") or request.GET.get("api_key") or ""
    if not raw:
        return None, JsonResponse({"detail": "Missing X-API-Key header."}, status=401)
    key = PipelineApiKey.objects.filter(workflow=workflow, prefix=raw[:12]).first()
    if key is None or key.key_hash != PipelineApiKey.hash_key(raw):
        return None, JsonResponse({"detail": "Invalid API key."}, status=403)
    key.last_used = timezone.now()
    key.save(update_fields=["last_used"])
    return (workflow, key), None


def _input_schema(graph):
    """Describe the pipeline contract from its Input/Output blocks."""
    from blocks.builtin.io import InputBlock, OutputBlock

    fields, outputs = [], []
    for node in graph.get("nodes", []):
        if node.get("type") == "input":
            fields.extend(InputBlock.runtime_fields(node.get("config") or {}))
        elif node.get("type") == "output":
            outputs.append(OutputBlock.output_key(node))
    return {"inputs": fields, "outputs": outputs}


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

    if request.method == "GET":
        return JsonResponse({
            "pipeline": workflow.name,
            "uuid": str(workflow.uuid),
            **_input_schema(workflow.graph()),
        })

    try:
        body = json.loads(request.body or b"{}")
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        return JsonResponse({"detail": "Body must be a JSON object."}, status=400)

    run = start_run(workflow.user, workflow, mode="api", inputs=body,
                    triggered_by=f"api:{key.prefix}")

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

    if (request.content_type or "").startswith("application/json"):
        try:
            payload = json.loads(request.body or b"{}")
            if not isinstance(payload, dict):
                payload = {"value": payload}
        except ValueError:
            return JsonResponse({"detail": "Invalid JSON body."}, status=400)
    else:
        payload = request.POST.dict()

    run = start_run(hook.workflow.user, hook.workflow, mode="webhook",
                    inputs=payload, triggered_by="webhook")
    return JsonResponse(
        {"run_id": run.id, "uuid": str(run.uuid), "status": run.status}, status=202)
