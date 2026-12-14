import hashlib
import secrets
import uuid

from django.conf import settings
from django.db import models


class Workflow(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workflows")
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        indexes = [models.Index(fields=["user", "is_archived", "-updated_at"], name="wf_user_archived_idx")]

    def __str__(self):
        return self.name

    def graph(self):
        """Plain-dict snapshot of nodes + edges, the shape the engine consumes."""
        return {
            "nodes": [n.as_dict() for n in self.nodes.all()],
            "edges": [e.as_dict() for e in self.edges.all()],
        }


class Node(models.Model):
    workflow = models.ForeignKey(Workflow, on_delete=models.CASCADE, related_name="nodes")
    uid = models.CharField(max_length=40)  # client-generated id, stable across saves
    type = models.CharField(max_length=60)  # block registry key
    name = models.CharField(max_length=200, blank=True, default="")
    x = models.FloatField(default=0)
    y = models.FloatField(default=0)
    config = models.JSONField(default=dict, blank=True)

    class Meta:
        unique_together = [("workflow", "uid")]
        ordering = ["id"]

    def as_dict(self):
        return {
            "uid": self.uid,
            "type": self.type,
            "name": self.name,
            "x": self.x,
            "y": self.y,
            "config": self.config or {},
        }


class Edge(models.Model):
    workflow = models.ForeignKey(Workflow, on_delete=models.CASCADE, related_name="edges")
    uid = models.CharField(max_length=40)
    source = models.CharField(max_length=40)
    source_port = models.CharField(max_length=60, default="out")
    target = models.CharField(max_length=40)
    target_port = models.CharField(max_length=60, default="in")

    class Meta:
        unique_together = [("workflow", "uid")]
        ordering = ["id"]

    def as_dict(self):
        return {
            "uid": self.uid,
            "source": self.source,
            "source_port": self.source_port,
            "target": self.target,
            "target_port": self.target_port,
        }


class Variable(models.Model):
    """Reusable {{var}} values. workflow=None -> global (per user).
    Workflow-level values shadow globals with the same key."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="variables")
    workflow = models.ForeignKey(Workflow, on_delete=models.CASCADE, null=True, blank=True, related_name="variables")
    key = models.CharField(max_length=100)
    value = models.TextField(blank=True, default="")
    is_json = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["key"]
        constraints = [
            models.UniqueConstraint(fields=["user", "workflow", "key"], name="uniq_workflow_variable_key"),
            # NULLs are distinct in a plain unique index, so globals need their own (D9)
            models.UniqueConstraint(fields=["user", "key"], condition=models.Q(workflow__isnull=True),
                                    name="uniq_global_variable_key"),
        ]

    def parsed(self):
        if self.is_json:
            import json

            try:
                return json.loads(self.value)
            except Exception:
                return self.value
        return self.value


class WorkflowVersion(models.Model):
    workflow = models.ForeignKey(Workflow, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    snapshot = models.JSONField()  # {name, description, nodes, edges}
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("workflow", "number")]
        ordering = ["-number"]


class PipelineApiKey(models.Model):
    """Per-pipeline key for API deployment mode. Full key shown once on create;
    only a sha256 hash is stored."""

    workflow = models.ForeignKey(Workflow, on_delete=models.CASCADE, related_name="api_keys")
    name = models.CharField(max_length=100, default="default")
    prefix = models.CharField(max_length=12, db_index=True)
    key_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @staticmethod
    def generate():
        raw = "pk_" + secrets.token_urlsafe(32)
        return raw, raw[:12], hashlib.sha256(raw.encode()).hexdigest()

    @staticmethod
    def hash_key(raw):
        return hashlib.sha256(raw.encode()).hexdigest()


class WebhookTrigger(models.Model):
    workflow = models.OneToOneField(Workflow, on_delete=models.CASCADE, related_name="webhook")
    token = models.CharField(max_length=64, unique=True, db_index=True)
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @staticmethod
    def new_token():
        return secrets.token_urlsafe(24)


class Schedule(models.Model):
    workflow = models.ForeignKey(Workflow, on_delete=models.CASCADE, related_name="schedules")
    name = models.CharField(max_length=100, default="schedule")
    cron = models.CharField(max_length=100)  # 5-field cron, UTC
    inputs = models.JSONField(default=dict, blank=True)
    enabled = models.BooleanField(default=True)
    # Minute-stamp ("YYYY-MM-DDTHH:MM") of the last fire, to dedupe the
    # once-a-minute scheduler tick.
    last_fired = models.CharField(max_length=16, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
