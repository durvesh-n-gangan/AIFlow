from django.contrib import admin

from .models import Edge, Node, PipelineApiKey, Schedule, Variable, WebhookTrigger, Workflow, WorkflowVersion


class NodeInline(admin.TabularInline):
    model = Node
    extra = 0


class EdgeInline(admin.TabularInline):
    model = Edge
    extra = 0


@admin.register(Workflow)
class WorkflowAdmin(admin.ModelAdmin):
    list_display = ["name", "user", "uuid", "is_archived", "updated_at"]
    search_fields = ["name", "uuid"]
    inlines = [NodeInline, EdgeInline]


@admin.register(Variable)
class VariableAdmin(admin.ModelAdmin):
    list_display = ["key", "user", "workflow", "is_json", "updated_at"]


@admin.register(WorkflowVersion)
class WorkflowVersionAdmin(admin.ModelAdmin):
    list_display = ["workflow", "number", "created_at"]


@admin.register(PipelineApiKey)
class PipelineApiKeyAdmin(admin.ModelAdmin):
    list_display = ["workflow", "name", "prefix", "created_at", "last_used"]


@admin.register(WebhookTrigger)
class WebhookTriggerAdmin(admin.ModelAdmin):
    list_display = ["workflow", "enabled", "created_at"]


@admin.register(Schedule)
class ScheduleAdmin(admin.ModelAdmin):
    list_display = ["workflow", "name", "cron", "enabled", "last_fired"]
