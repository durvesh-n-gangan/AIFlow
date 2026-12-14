from django.db import transaction
from rest_framework import serializers

from . import services
from .models import PipelineApiKey, Schedule, Variable, Workflow, WorkflowVersion


class WorkflowListSerializer(serializers.ModelSerializer):
    node_count = serializers.SerializerMethodField()

    class Meta:
        model = Workflow
        fields = ["id", "uuid", "name", "description", "is_archived", "node_count", "created_at", "updated_at"]
        read_only_fields = ["uuid", "created_at", "updated_at"]

    def get_node_count(self, obj) -> int:
        n = getattr(obj, "node_total", None)  # annotated by the list queryset
        return n if n is not None else obj.nodes.count()


class WorkflowDetailSerializer(serializers.ModelSerializer):
    graph = serializers.SerializerMethodField()

    class Meta:
        model = Workflow
        fields = ["id", "uuid", "name", "description", "is_archived", "graph", "created_at", "updated_at"]
        read_only_fields = ["uuid", "created_at", "updated_at"]

    def get_graph(self, obj) -> dict:
        return obj.graph()


class GraphSaveSerializer(serializers.Serializer):
    """PUT /api/workflows/<id>/graph/ — replaces nodes+edges, bumps a version."""

    nodes = serializers.ListField(child=serializers.DictField(), allow_empty=True)
    edges = serializers.ListField(child=serializers.DictField(), allow_empty=True)
    name = serializers.CharField(required=False, allow_blank=True)
    description = serializers.CharField(required=False, allow_blank=True)

    def save(self, workflow):
        data = self.validated_data
        with transaction.atomic():
            if data.get("name"):
                workflow.name = data["name"][:200]
            if "description" in data:
                workflow.description = data.get("description") or ""
            workflow.save()
            services.replace_graph(workflow, data["nodes"], data["edges"])
            last = workflow.versions.first()
            number = (last.number + 1) if last else 1
            WorkflowVersion.objects.create(
                workflow=workflow,
                number=number,
                snapshot={
                    "name": workflow.name,
                    "description": workflow.description,
                    "nodes": data["nodes"],
                    "edges": data["edges"],
                },
            )
            # Keep the last 25 versions.
            stale = workflow.versions.values_list("id", flat=True)[25:]
            if stale:
                WorkflowVersion.objects.filter(id__in=list(stale)).delete()
        return workflow


class VariableSerializer(serializers.ModelSerializer):
    class Meta:
        model = Variable
        fields = ["id", "workflow", "key", "value", "is_json", "updated_at"]
        read_only_fields = ["updated_at"]

    def validate_workflow(self, wf):
        request = self.context.get("request")
        if wf is not None and request is not None and wf.user_id != request.user.id:
            raise serializers.ValidationError("Not your workflow.")
        return wf

    def validate_key(self, v):
        v = v.strip()
        if not v or not v.replace("_", "").replace("-", "").isalnum():
            raise serializers.ValidationError("Keys may contain letters, digits, '_' and '-'.")
        return v

    def validate(self, attrs):
        # `user` is not a serializer field, so DRF can't derive the unique check,
        # and NULL workflows need the conditional constraint anyway (D9).
        workflow = attrs["workflow"] if "workflow" in attrs else getattr(self.instance, "workflow", None)
        key = attrs.get("key", getattr(self.instance, "key", None))
        clash = Variable.objects.filter(user=self.context["request"].user, workflow=workflow, key=key)
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            scope = "this pipeline" if workflow else "global variables"
            raise serializers.ValidationError({"key": f"A variable named '{key}' already exists in {scope}."})
        return attrs


class VersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkflowVersion
        fields = ["id", "number", "created_at"]


class ApiKeySerializer(serializers.ModelSerializer):
    class Meta:
        model = PipelineApiKey
        fields = ["id", "name", "prefix", "created_at", "last_used"]


class ScheduleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Schedule
        fields = ["id", "name", "cron", "inputs", "enabled", "last_fired", "created_at"]
        read_only_fields = ["last_fired", "created_at"]

    def validate_cron(self, v):
        from core import cronlite

        try:
            cronlite.validate(v)
        except Exception as exc:
            raise serializers.ValidationError(f"Invalid cron expression: {exc}")
        return v.strip()
