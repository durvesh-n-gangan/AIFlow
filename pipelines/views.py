import json

from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view, inline_serializer
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action, api_view
from rest_framework.response import Response

from blocks import registry as block_registry
from config.api import ErrorSerializer, ValidationReportSerializer, int_query_param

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
from .validation import validate_workflow  # noqa: F401 (re-exported)

_WEBHOOK = inline_serializer("Webhook", {
    "enabled": serializers.BooleanField(),
    "token": serializers.CharField(allow_null=True),
    "url": serializers.CharField(required=False, help_text="Absent when no webhook exists."),
})


@extend_schema(responses=OpenApiTypes.OBJECT)
@api_view(["GET"])
def blocks_spec(request):
    """Block palette + config schemas for the editor."""
    return Response(block_registry.all_specs())


@extend_schema_view(list=extend_schema(parameters=[
    OpenApiParameter("archived", str, enum=["1"], description="Include archived pipelines."),
]))
class WorkflowViewSet(viewsets.ModelViewSet):
    queryset = Workflow.objects.none()  # model hint for the API schema; see get_queryset

    def get_queryset(self):
        qs = Workflow.objects.filter(user=self.request.user)
        if self.action == "list":
            if self.request.query_params.get("archived") != "1":
                qs = qs.filter(is_archived=False)
            qs = qs.annotate(node_total=Count("nodes"))
        return qs

    def get_serializer_class(self):
        return WorkflowListSerializer if self.action == "list" else WorkflowDetailSerializer

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    # ---- graph save -------------------------------------------------------
    @extend_schema(request=GraphSaveSerializer, responses=WorkflowDetailSerializer)
    @action(detail=True, methods=["put"])
    def graph(self, request, pk=None):
        workflow = self.get_object()
        ser = GraphSaveSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ser.save(workflow)
        return Response(WorkflowDetailSerializer(workflow).data)

    # ---- validation -------------------------------------------------------
    @extend_schema(responses=ValidationReportSerializer)
    @action(detail=True, methods=["get"])
    def validate(self, request, pk=None):
        workflow = self.get_object()
        return Response(validate_workflow(workflow))

    # ---- run --------------------------------------------------------------
    @extend_schema(
        request=inline_serializer("RunRequest", {
            "inputs": serializers.DictField(required=False),
            "mode": serializers.ChoiceField(["manual", "test"], required=False),
        }),
        responses={201: inline_serializer("RunStarted", {
            "run_id": serializers.IntegerField(), "status": serializers.CharField(),
        }), 400: ErrorSerializer})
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
        run.refresh_from_db(fields=["status"])  # eager mode has already finished it
        return Response({"run_id": run.id, "status": run.status}, status=status.HTTP_201_CREATED)

    # ---- duplicate / export / import --------------------------------------
    @extend_schema(request=None, responses={201: WorkflowListSerializer})
    @action(detail=True, methods=["post"])
    def duplicate(self, request, pk=None):
        src = self.get_object()
        payload = services.export_workflow(src)
        wf = services.import_workflow(request.user, payload, name=f"{src.name} (copy)")
        # duplicates keep credentials — restore configs verbatim
        services.replace_graph(wf, [n.as_dict() for n in src.nodes.all()], [e.as_dict() for e in src.edges.all()])
        for v in src.variables.filter(user=request.user):
            Variable.objects.create(user=request.user, workflow=wf, key=v.key, value=v.value, is_json=v.is_json)
        return Response(WorkflowListSerializer(wf).data, status=status.HTTP_201_CREATED)

    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"])
    def export(self, request, pk=None):
        return Response(services.export_workflow(self.get_object()))

    @extend_schema(
        request=inline_serializer("WorkflowImport", {
            "payload": serializers.DictField(help_text="An export, as an object or a JSON string."),
            "name": serializers.CharField(required=False),
        }),
        responses={201: WorkflowListSerializer, 400: ErrorSerializer})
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
    @extend_schema(responses=VersionSerializer(many=True))
    @action(detail=True, methods=["get"])
    def versions(self, request, pk=None):
        qs = self.get_object().versions.all()[:25]
        return Response(VersionSerializer(qs, many=True).data)

    @extend_schema(request=None, responses=WorkflowDetailSerializer,
                   parameters=[OpenApiParameter("number", int, "path")])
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
    @extend_schema(methods=["GET"], responses=ApiKeySerializer(many=True))
    @extend_schema(
        methods=["POST"], request=inline_serializer("ApiKeyCreate", {"name": serializers.CharField(required=False)}),
        responses={201: inline_serializer("ApiKeyCreated", {
            "id": serializers.IntegerField(), "name": serializers.CharField(), "prefix": serializers.CharField(),
            "created_at": serializers.DateTimeField(), "last_used": serializers.DateTimeField(allow_null=True),
            "key": serializers.CharField(help_text="The full key. Shown only in this reply."),
        })})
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

    @extend_schema(responses={204: None}, parameters=[OpenApiParameter("key_id", int, "path")])
    @action(detail=True, methods=["delete"], url_path="apikeys/(?P<key_id>[0-9]+)")
    def delete_apikey(self, request, pk=None, key_id=None):
        self.get_object().api_keys.filter(id=key_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    # ---- webhook deployment mode -------------------------------------------
    @extend_schema(methods=["GET"], responses=_WEBHOOK)
    @extend_schema(
        methods=["POST"], responses=_WEBHOOK, request=inline_serializer("WebhookUpdate", {
            "enabled": serializers.BooleanField(required=False),
            "rotate": serializers.BooleanField(required=False, help_text="Issue a new secret URL."),
        }))
    @extend_schema(methods=["DELETE"], responses={204: None})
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
    @extend_schema(methods=["GET"], responses=ScheduleSerializer(many=True))
    @extend_schema(methods=["POST"], request=ScheduleSerializer, responses={201: ScheduleSerializer})
    @action(detail=True, methods=["get", "post"])
    def schedules(self, request, pk=None):
        workflow = self.get_object()
        if request.method == "GET":
            return Response(ScheduleSerializer(workflow.schedules.all(), many=True).data)
        ser = ScheduleSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ser.save(workflow=workflow)
        return Response(ser.data, status=status.HTTP_201_CREATED)

    @extend_schema(parameters=[OpenApiParameter("sched_id", int, "path")])
    @extend_schema(methods=["PUT"], request=ScheduleSerializer(partial=True), responses=ScheduleSerializer)
    @extend_schema(methods=["DELETE"], responses={204: None})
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


@extend_schema_view(list=extend_schema(parameters=[
    OpenApiParameter("workflow", str, description="`global` for global variables only, or a pipeline id "
                                                  "for that pipeline's variables plus the globals."),
]))
class VariableViewSet(viewsets.ModelViewSet):
    queryset = Variable.objects.none()  # model hint for the API schema; see get_queryset
    serializer_class = VariableSerializer

    def get_queryset(self):
        qs = Variable.objects.filter(user=self.request.user)
        if self.request.query_params.get("workflow") == "global":
            return qs.filter(workflow__isnull=True)
        wf = int_query_param(self.request, "workflow")
        if wf is not None:
            qs = qs.filter(Q(workflow_id=wf) | Q(workflow__isnull=True))
        return qs

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)
