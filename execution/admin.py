from django.contrib import admin

from .models import MemoryStore, Run, RunStep


class RunStepInline(admin.TabularInline):
    model = RunStep
    extra = 0
    fields = ["node_uid", "node_type", "name", "status", "attempt",
              "prompt_tokens", "completion_tokens", "cost", "error"]
    readonly_fields = fields
    can_delete = False


@admin.register(Run)
class RunAdmin(admin.ModelAdmin):
    list_display = ["id", "uuid", "workflow_name", "user", "status", "mode",
                    "total_cost", "created_at"]
    list_filter = ["status", "mode"]
    search_fields = ["uuid", "workflow_name", "triggered_by"]
    readonly_fields = ["uuid", "graph", "inputs", "outputs", "created_at",
                       "started_at", "finished_at"]
    inlines = [RunStepInline]


@admin.register(MemoryStore)
class MemoryStoreAdmin(admin.ModelAdmin):
    list_display = ["id", "user", "key", "updated_at"]
    search_fields = ["key"]
