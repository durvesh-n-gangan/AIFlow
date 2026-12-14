from rest_framework import serializers

from .models import Run, RunStep


class RunStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = RunStep
        fields = [
            "id", "node_uid", "node_type", "name", "status", "attempt",
            "input", "output", "logs", "error", "pause_kind", "pause_payload",
            "approval", "prompt_tokens", "completion_tokens", "cost",
            "started_at", "finished_at",
        ]


class RunListSerializer(serializers.ModelSerializer):
    workflow = serializers.PrimaryKeyRelatedField(read_only=True, allow_null=True)
    duration = serializers.SerializerMethodField()

    class Meta:
        model = Run
        fields = [
            "id", "uuid", "workflow", "workflow_name", "status", "mode",
            "triggered_by", "error", "total_prompt_tokens",
            "total_completion_tokens", "total_cost", "duration",
            "created_at", "started_at", "finished_at",
        ]

    def get_duration(self, obj) -> float | None:
        return obj.duration()


class RunDetailSerializer(RunListSerializer):
    steps = RunStepSerializer(many=True, read_only=True)
    parent_run = serializers.PrimaryKeyRelatedField(read_only=True, allow_null=True)

    class Meta(RunListSerializer.Meta):
        fields = RunListSerializer.Meta.fields + [
            "inputs", "outputs", "budget_override", "parent_run", "steps",
        ]
