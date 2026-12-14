import uuid

from django.conf import settings
from django.db import models


class Run(models.Model):
    STATUS = [
        ("queued", "Queued"),
        ("running", "Running"),
        ("waiting", "Waiting for input"),
        ("succeeded", "Succeeded"),
        ("failed", "Failed"),
        ("cancel_requested", "Cancelling"),
        ("cancelled", "Cancelled"),
    ]
    MODE = [
        ("test", "Test"),
        ("manual", "Manual"),
        ("api", "API"),
        ("webhook", "Webhook"),
        ("schedule", "Schedule"),
        ("sub", "Sub-workflow"),
    ]

    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    workflow = models.ForeignKey("pipelines.Workflow", on_delete=models.SET_NULL, null=True,
                                 related_name="runs")
    workflow_name = models.CharField(max_length=200, blank=True, default="")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="runs")
    status = models.CharField(max_length=20, choices=STATUS, default="queued", db_index=True)
    mode = models.CharField(max_length=12, choices=MODE, default="manual")
    triggered_by = models.CharField(max_length=120, blank=True, default="")
    parent_run = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="child_runs")

    graph = models.JSONField(default=dict)    # frozen snapshot of nodes+edges at start
    inputs = models.JSONField(default=dict, blank=True)
    outputs = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    budget_override = models.BooleanField(default=False)

    total_prompt_tokens = models.BigIntegerField(default=0)
    total_completion_tokens = models.BigIntegerField(default=0)
    total_cost = models.FloatField(default=0.0)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-id"], name="run_user_id_idx"),  # runs list (cursor order)
            models.Index(fields=["workflow", "-id"], name="run_wf_id_idx"),  # ?workflow=
            models.Index(fields=["user", "-created_at"], name="run_user_created_idx"),  # usage summary
            models.Index(fields=["status", "started_at"], name="run_status_started_idx"),  # reaper
        ]

    def __str__(self):
        return f"Run #{self.id} {self.workflow_name} [{self.status}]"

    def duration(self):
        if self.started_at and self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return None


class RunStep(models.Model):
    STATUS = [
        ("pending", "Pending"),
        ("running", "Running"),
        ("waiting", "Waiting"),
        ("succeeded", "Succeeded"),
        ("failed", "Failed"),
        ("skipped", "Skipped"),
    ]

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="steps")
    node_uid = models.CharField(max_length=40)
    node_type = models.CharField(max_length=60)
    name = models.CharField(max_length=200, blank=True, default="")
    status = models.CharField(max_length=12, choices=STATUS, default="pending")
    attempt = models.PositiveIntegerField(default=0)

    input = models.JSONField(default=dict, blank=True)
    output = models.JSONField(default=dict, blank=True)
    # Exact copy of ``output`` kept only while the run is in flight and only
    # when ``output`` had to be truncated — resume replays this (D7).
    output_full = models.JSONField(null=True, blank=True)
    logs = models.TextField(blank=True, default="")
    error = models.TextField(blank=True, default="")

    pause_kind = models.CharField(max_length=20, blank=True, default="")
    pause_payload = models.JSONField(default=dict, blank=True)
    approval = models.JSONField(null=True, blank=True)  # {decision, value, at}

    prompt_tokens = models.IntegerField(default=0)
    completion_tokens = models.IntegerField(default=0)
    cost = models.FloatField(default=0.0)

    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [("run", "node_uid")]
        ordering = ["id"]

    def duration(self):
        if self.started_at and self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return None


class RunFile(models.Model):
    """A file uploaded for a run, or produced by one. Reached by id, never by path."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="run_files")
    run = models.ForeignKey(Run, on_delete=models.SET_NULL, null=True, blank=True,
                            related_name="files")  # set on files a run produced
    file = models.FileField(upload_to="run_uploads/")
    name = models.CharField(max_length=100)
    mime = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class MemoryStore(models.Model):
    """Backing store for the Memory block (per user, per key)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="memory_buffers")
    key = models.CharField(max_length=100)
    data = models.JSONField(default=dict, blank=True)  # {"items": [...]}
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("user", "key")]
