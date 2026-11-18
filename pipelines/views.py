import json

from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view
from rest_framework.response import Response

from blocks import registry as block_registry
from connectors.models import Credential
from core.dag import CycleError, topo_sort

from . import services
from .models import PipelineApiKey, Schedule, Variable, Workflow, WorkflowVersion
from .serializers import (
    ApiKeySerializer,
    GraphSaveSerializer,
    ScheduleSerializer,
    VariableSerializer,
    VersionSerializer,
    WorkflowDetailSerializer,
    WorkflowListSerializer,
)


@api_view(["GET"])
def blocks_spec(request):
    """Block palette + config schemas for the editor."""
    return Response(block_registry.all_specs())


class WorkflowViewSet(viewsets.ModelViewSet):
    def get_queryset(self):
        qs = Workflow.objects.filter(user=self.request.user)
        if self.action == "list" and self.request.query_params.get("archived") != "1":
            qs = qs.filter(is_archived=False)
        return qs

    def get_serializer_class(self):
        return WorkflowListSerializer if self.action == "list" else WorkflowDetailSerializer

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    # ---- graph save -------------------------------------------------------
    @action(detail=True, methods=["put"])
    def graph(self, request, pk=None):
        workflow = self.get_object()
        ser = GraphSaveSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ser.save(workflow)
        return Response(WorkflowDetailSerializer(workflow).data)

    # ---- validation -------------------------------------------------------
    @action(detail=True, methods=["get"])
    def validate(self, request, pk=None):
        workflow = self.get_object()
        return Response(validate_workflow(workflow))

    # ---- run --------------------------------------------------------------
    @action(detail=True, methods=["post"])
    def run(self, request, pk=None):
        from execution.services import start_run

        workflow = self.get_object()
        problems = validate_workflow(workflow)
        if problems["errors"]:
            return Response(
                {"detail": "Workflow has errors.", "validation": problems},
                status=status.HTTP_400_BAD_REQUEST,
            )
        inputs = request.data.get("inputs") or {}
        mode = request.data.get("mode") or "manual"
        if mode not in ("manual", "test"):
            mode = "manual"
        run = start_run(request.user, workflow, mode=mode, inputs=inputs, triggered_by="ui")
        return Response({"run_id": run.id, "status": run.status}, status=status.HTTP_201_CREATED)

    # ---- duplicate / export / import --------------------------------------
    @action(detail=True, methods=["post"])
    def duplicate(self, request, pk=None):
        src = self.get_object()
        payload = services.export_workflow(src)
        wf = services.import_workflow(request.user, payload, name=f"{src.name} (copy)")
        # duplicates keep credentials — restore configs verbatim
        services.replace_graph(wf, [n.as_dict() for n in src.nodes.all()], [e.as_dict() for e in src.edges.all()])
        for v in src.variables.all():
            Variable.objects.create(user=request.user, workflow=wf, key=v.key, value=v.value, is_json=v.is_json)
        return Response(WorkflowListSerializer(wf).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def export(self, request, pk=None):
        return Response(services.export_workflow(self.get_object()))

    @action(detail=False, methods=["post"], url_path="import")
    def import_(self, request):
        payload = request.data.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                return Response({"detail": "Invalid JSON."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            wf = services.import_workflow(request.user, payload, name=request.data.get("name"))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(WorkflowListSerializer(wf).data, status=status.HTTP_201_CREATED)

    # ---- versions ----------------------------------------------------------
    @action(detail=True, methods=["get"])
    def versions(self, request, pk=None):
        qs = self.get_object().versions.all()[:25]
        return Response(VersionSerializer(qs, many=True).data)

    @action(detail=True, methods=["post"], url_path="versions/(?P<number>[0-9]+)/restore")
    def restore_version(self, request, pk=None, number=None):
        workflow = self.get_object()
        version = get_object_or_404(WorkflowVersion, workflow=workflow, number=int(number))
        snap = version.snapshot or {}
        ser = GraphSaveSerializer(
            data={
                "nodes": snap.get("nodes") or [],
                "edges": snap.get("edges") or [],
                "name": snap.get("name") or workflow.name,
                "description": snap.get("description") or "",
            }
        )
        ser.is_valid(raise_exception=True)
        ser.save(workflow)
        return Response(WorkflowDetailSerializer(workflow).data)

    # ---- API deployment mode ----------------------------------------------
    @action(detail=True, methods=["get", "post"])
    def apikeys(self, request, pk=None):
        workflow = self.get_object()
        if request.method == "GET":
            return Response(ApiKeySerializer(workflow.api_keys.all(), many=True).data)
        raw, prefix, key_hash = PipelineApiKey.generate()
        key = PipelineApiKey.objects.create(
            workflow=workflow,
            name=(request.data.get("name") or "default")[:100],
            prefix=prefix,
            key_hash=key_hash,
        )
        data = ApiKeySerializer(key).data
        data["key"] = raw  # shown exactly once
        return Response(data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["delete"], url_path="apikeys/(?P<key_id>[0-9]+)")
    def delete_apikey(self, request, pk=None, key_id=None):
        self.get_object().api_keys.filter(id=key_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    # ---- webhook deployment mode -------------------------------------------
    @action(detail=True, methods=["get", "post", "delete"])
    def webhook(self, request, pk=None):
        from .models import WebhookTrigger

        workflow = self.get_object()
        hook = getattr(workflow, "webhook", None)
        if request.method == "GET":
            if not hook:
                return Response({"enabled": False, "token": None})
            return Response({"enabled": hook.enabled, "token": hook.token, "url": f"/hooks/{hook.token}/"})
        if request.method == "DELETE":
            if hook:
                hook.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        if not hook:
            hook = WebhookTrigger.objects.create(workflow=workflow, token=WebhookTrigger.new_token())
        else:
            hook.enabled = bool(request.data.get("enabled", True))
            if request.data.get("rotate"):
                hook.token = WebhookTrigger.new_token()
            hook.save()
        return Response({"enabled": hook.enabled, "token": hook.token, "url": f"/hooks/{hook.token}/"})

    # ---- schedules -----------------------------------------------------------
    @action(detail=True, methods=["get", "post"])
    def schedules(self, request, pk=None):
        workflow = self.get_object()
        if request.method == "GET":
            return Response(ScheduleSerializer(workflow.schedules.all(), many=True).data)
        ser = ScheduleSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ser.save(workflow=workflow)
        return Response(ser.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["put", "delete"], url_path="schedules/(?P<sched_id>[0-9]+)")
    def schedule_detail(self, request, pk=None, sched_id=None):
        workflow = self.get_object()
        sched = get_object_or_404(Schedule, workflow=workflow, id=sched_id)
        if request.method == "DELETE":
            sched.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        ser = ScheduleSerializer(sched, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data)


class VariableViewSet(viewsets.ModelViewSet):
    serializer_class = VariableSerializer

    def get_queryset(self):
        qs = Variable.objects.filter(user=self.request.user)
        wf = self.request.query_params.get("workflow")
        if wf == "global":
            qs = qs.filter(workflow__isnull=True)
        elif wf:
            qs = qs.filter(Q(workflow_id=wf) | Q(workflow__isnull=True))
        return qs

    def perform_create(self, serializer):
        wf = serializer.validated_data.get("workflow")
        if wf and wf.user_id != self.request.user.id:
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("Not your workflow.")
        serializer.save(user=self.request.user)


def validate_workflow(workflow):
    """Pre-run checks surfaced in the editor: unknown blocks, cycles, missing
    credentials, dangling edges."""
    errors, warnings = [], []
    graph = workflow.graph()
    nodes = {n["uid"]: n for n in graph["nodes"]}

    if not nodes:
        errors.append({"code": "empty", "message": "Workflow has no blocks."})
        return {"errors": errors, "warnings": warnings}

    # A blank required credential is fine when Settings provides a default for
    # that capability (the engine falls back to it at run time).
    user_settings = getattr(workflow.user, "aiflow_settings", None)
    defaults = (user_settings.defaults or {}) if user_settings else {}
    default_for = {"chat": defaults.get("default_chat_credential"),
                   "embed": defaults.get("default_embed_credential")}

    for n in graph["nodes"]:
        spec = block_registry.REGISTRY.get(n["type"])
        if not spec:
            errors.append(
                {"code": "unknown_block", "node": n["uid"], "message": f"Unknown block type: {n['type']}"}
            )
            continue
        for field in spec.spec()["config"]:
            if field.get("type") != "credential":
                continue
            cred_id = (n.get("config") or {}).get(field["key"])
            fallback = default_for.get(field.get("capability"))
            if not cred_id and fallback and Credential.objects.filter(id=fallback, user=workflow.user).exists():
                continue
            if field.get("required") and not cred_id:
                errors.append(
                    {
                        "code": "missing_credential",
                        "node": n["uid"],
                        "message": f"{n.get('name') or spec.label}: select a credential for “{field['label']}”.",
                    }
                )
            elif cred_id and not Credential.objects.filter(id=cred_id, user=workflow.user).exists():
                errors.append(
                    {
                        "code": "missing_credential",
                        "node": n["uid"],
                        "message": f"{n.get('name') or spec.label}: credential no longer exists — pick another.",
                    }
                )

    for e in graph["edges"]:
        if e["source"] not in nodes or e["target"] not in nodes:
            warnings.append({"code": "dangling_edge", "message": f"Edge {e['uid']} references a missing block."})

    try:
        topo_sort(list(nodes.keys()), graph["edges"])
    except CycleError:
        errors.append({"code": "cycle", "message": "Workflow contains a cycle — use the Loop block for iteration."})

    has_output = any(n["type"] == "output" for n in graph["nodes"])
    if not has_output:
        warnings.append({"code": "no_output", "message": "No Output block: the run will finish with empty outputs."})

    return {"errors": errors, "warnings": warnings}
