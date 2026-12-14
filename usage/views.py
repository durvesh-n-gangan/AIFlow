from datetime import timedelta

from django.db.models import Count, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, viewsets
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import BudgetLimit, UsageRecord
from .services import month_spend, month_spend_by_scope


class UsageSpendSerializer(serializers.Serializer):
    """Schema only. Cost is null when no call in the group has a known price."""

    cost = serializers.FloatField(allow_null=True)
    prompt = serializers.IntegerField()
    completion = serializers.IntegerField()


class UsageRollupSerializer(UsageSpendSerializer):
    label = serializers.CharField()
    calls = serializers.IntegerField()


class UsageDaySerializer(UsageSpendSerializer):
    day = serializers.DateField()


@extend_schema(
    parameters=[OpenApiParameter("days", int, default=30, description="1 to 365.")],
    responses=inline_serializer("UsageSummary", {
        "days": serializers.IntegerField(),
        "totals": inline_serializer("UsageTotals", {
            "prompt_tokens": serializers.IntegerField(), "completion_tokens": serializers.IntegerField(),
            "cost": serializers.FloatField(), "calls": serializers.IntegerField(),
            "unpriced_calls": serializers.IntegerField(help_text="Calls to models with no known price."),
            "runs": serializers.IntegerField(),
        }),
        "by_provider": UsageRollupSerializer(many=True), "by_model": UsageRollupSerializer(many=True),
        "by_workflow": UsageRollupSerializer(many=True), "by_day": UsageDaySerializer(many=True),
    }))
@api_view(["GET"])
def summary(request):
    """Aggregates for the usage dashboard. ?days=30 (1–365)."""
    try:
        days = max(1, min(365, int(request.query_params.get("days") or 30)))
    except ValueError:
        days = 30
    since = timezone.now() - timedelta(days=days)
    qs = UsageRecord.objects.filter(user=request.user, created_at__gte=since)

    totals = qs.aggregate(
        prompt=Sum("prompt_tokens"), completion=Sum("completion_tokens"),
        cost=Sum("cost"), calls=Count("id"))

    from execution.models import Run
    run_count = Run.objects.filter(user=request.user, created_at__gte=since).count()

    def rollup(field, limit=None):
        rows = (qs.values(field)
                  .annotate(cost=Sum("cost"), prompt=Sum("prompt_tokens"),
                            completion=Sum("completion_tokens"), calls=Count("id"))
                  .order_by("-cost"))
        rows = list(rows[:limit] if limit else rows)
        for r in rows:
            r["label"] = r.pop(field) or "—"
        return rows

    by_day = list(
        qs.annotate(day=TruncDate("created_at")).values("day")
          .annotate(cost=Sum("cost"), prompt=Sum("prompt_tokens"),
                    completion=Sum("completion_tokens"))
          .order_by("day"))
    for row in by_day:
        row["day"] = row["day"].isoformat() if row["day"] else ""

    return Response({
        "days": days,
        "totals": {
            "prompt_tokens": totals["prompt"] or 0,
            "completion_tokens": totals["completion"] or 0,
            "cost": totals["cost"] or 0.0,
            "calls": totals["calls"] or 0,
            # calls whose model is missing from usage/pricing.py count as $0 above
            "unpriced_calls": qs.filter(cost__isnull=True).count(),
            "runs": run_count,
        },
        "by_provider": rollup("provider"),
        "by_model": rollup("model", limit=10),
        "by_workflow": rollup("workflow__name", limit=10),
        "by_day": by_day,
    })


class BudgetLimitSerializer(serializers.ModelSerializer):
    workflow_name = serializers.CharField(source="workflow.name", read_only=True, allow_null=True)
    current_spend = serializers.SerializerMethodField()

    class Meta:
        model = BudgetLimit
        fields = ["id", "workflow", "workflow_name", "monthly_limit_usd",
                  "current_spend", "created_at"]

    def get_current_spend(self, obj) -> float:
        by_scope = self.context.get("month_spend")  # precomputed for lists
        if by_scope is not None:
            return round(by_scope.get(obj.workflow_id, 0.0), 4)
        return round(month_spend(obj.user_id, workflow=obj.workflow_id), 4)

    def validate_monthly_limit_usd(self, value):
        if value <= 0:
            raise serializers.ValidationError("Limit must be positive.")
        return value

    def validate_workflow(self, value):
        if value is not None and value.user_id != self.context["request"].user.id:
            raise serializers.ValidationError("Not your workflow.")
        return value

    def validate(self, attrs):
        workflow = attrs["workflow"] if "workflow" in attrs else getattr(self.instance, "workflow", None)
        clash = BudgetLimit.objects.filter(user=self.context["request"].user, workflow=workflow)
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            scope = "this pipeline" if workflow else "the account"
            raise serializers.ValidationError({"workflow": f"A budget for {scope} already exists — edit it instead."})
        return attrs


class BudgetLimitViewSet(viewsets.ModelViewSet):
    serializer_class = BudgetLimitSerializer
    queryset = BudgetLimit.objects.none()  # model hint for the API schema; see get_queryset

    def get_queryset(self):
        return BudgetLimit.objects.filter(user=self.request.user).select_related("workflow")

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        if self.action == "list":
            ctx["month_spend"] = month_spend_by_scope(self.request.user)
        return ctx

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)
