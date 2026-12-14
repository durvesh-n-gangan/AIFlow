from django.db.models import Q
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from config.api import ErrorSerializer

from .models import Template


class TemplateSerializer(serializers.ModelSerializer):
    mine = serializers.SerializerMethodField()

    class Meta:
        model = Template
        fields = ["id", "name", "description", "category", "required_providers",
                  "is_builtin", "mine", "created_at"]
        read_only_fields = ["required_providers", "is_builtin", "created_at"]

    def get_mine(self, obj) -> bool:
        request = self.context.get("request")
        return bool(request and obj.user_id == request.user.id)


class TemplateViewSet(viewsets.ModelViewSet):
    serializer_class = TemplateSerializer
    queryset = Template.objects.none()  # model hint for the API schema; see get_queryset

    def get_queryset(self):
        return Template.objects.filter(
            Q(is_builtin=True) | Q(user=self.request.user))

    @extend_schema(
        request=inline_serializer("TemplatePublish", {
            "workflow_id": serializers.IntegerField(required=False),
            "snapshot": serializers.DictField(required=False, help_text="A pipeline export."),
            "name": serializers.CharField(required=False), "description": serializers.CharField(required=False),
            "category": serializers.CharField(required=False),
        }),
        responses={201: TemplateSerializer, 400: ErrorSerializer, 404: ErrorSerializer})
    def create(self, request, *args, **kwargs):
        """Publish a template — either from an existing workflow
        ({"workflow_id": …}) or from a raw export payload ({"snapshot": …})."""
        from pipelines.models import Workflow
        from pipelines.services import export_workflow

        name = (request.data.get("name") or "").strip()
        wf_id = request.data.get("workflow_id")
        if wf_id:
            workflow = Workflow.objects.filter(id=wf_id, user=request.user).first()
            if workflow is None:
                return Response({"detail": "Workflow not found."}, status=404)
            snapshot = export_workflow(workflow)
            name = name or workflow.name
        else:
            snapshot = request.data.get("snapshot")
            if not isinstance(snapshot, dict) or "nodes" not in snapshot:
                return Response(
                    {"detail": "Pass workflow_id or a snapshot payload."}, status=400)
        template = Template.objects.create(
            user=request.user,
            name=name or "Untitled template",
            description=request.data.get("description") or "",
            category=request.data.get("category") or "Mine",
            snapshot=snapshot,
            required_providers=snapshot.get("required_providers", []),
        )
        return Response(TemplateSerializer(template, context={"request": request}).data,
                        status=201)

    def update(self, request, *args, **kwargs):
        template = self.get_object()
        if template.is_builtin or template.user_id != request.user.id:
            return Response({"detail": "Built-in templates can't be changed."}, status=403)
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        template = self.get_object()
        if template.is_builtin or template.user_id != request.user.id:
            return Response({"detail": "Built-ins can't be deleted."}, status=403)
        return super().destroy(request, *args, **kwargs)

    @extend_schema(
        request=inline_serializer("TemplateInstantiate", {"name": serializers.CharField(required=False)}),
        responses={201: inline_serializer("WorkflowRef", {
            "id": serializers.IntegerField(), "uuid": serializers.UUIDField(), "name": serializers.CharField()})})
    @action(detail=True, methods=["post"])
    def instantiate(self, request, pk=None):
        """Copy this template into the user's workspace as a new workflow."""
        from pipelines.services import import_workflow

        template = self.get_object()
        workflow = import_workflow(
            request.user, template.snapshot,
            name=request.data.get("name") or template.name)
        return Response({"id": workflow.id, "uuid": str(workflow.uuid),
                         "name": workflow.name}, status=201)
