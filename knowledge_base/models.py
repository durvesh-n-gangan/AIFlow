"""RAG storage. Vectors live as float32 bytes on Chunk rows; similarity is
numpy cosine over an in-memory matrix. Plenty for the tens-of-thousands of
chunks a personal instance sees — swap in pgvector/FAISS if you outgrow it.
"""
import uuid
from pathlib import Path

from django.conf import settings
from django.db import models


class KnowledgeBase(models.Model):
    EMBEDDERS = [("builtin", "Built-in (offline hash vectors)"),
                 ("api", "Provider API (via credential)")]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="knowledge_bases")
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    embedder = models.CharField(max_length=20, choices=EMBEDDERS, default="builtin")
    credential = models.ForeignKey("connectors.Credential", on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name="knowledge_bases")
    embed_model = models.CharField(max_length=120, blank=True, default="")
    dim = models.IntegerField(default=512)  # set on first API embed
    chunk_size = models.IntegerField(default=1200)
    chunk_overlap = models.IntegerField(default=150)
    # Bumped whenever the KB's chunks change; part of the vector-cache key.
    index_version = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        unique_together = [("user", "name")]

    def __str__(self):
        return self.name


def kb_upload_path(document, filename):
    """Random name: the original one (kept as the title) can be guessed."""
    return f"kb_docs/{uuid.uuid4().hex}{Path(filename).suffix[:10]}"


class Document(models.Model):
    SOURCES = [("upload", "Upload"), ("url", "URL"), ("text", "Pasted text")]
    STATUSES = [("pending", "Pending"), ("processing", "Processing"),
                ("ready", "Ready"), ("error", "Error")]

    kb = models.ForeignKey(KnowledgeBase, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(max_length=255, blank=True, default="")
    source_type = models.CharField(max_length=10, choices=SOURCES, default="upload")
    file = models.FileField(upload_to=kb_upload_path, blank=True, null=True)
    url = models.URLField(blank=True, default="")
    text = models.TextField(blank=True, default="")  # for source_type="text"
    status = models.CharField(max_length=12, choices=STATUSES, default="pending")
    error = models.TextField(blank=True, default="")
    chunk_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["kb", "-created_at"], name="doc_kb_created_idx")]

    def __str__(self):
        return self.title or f"Document {self.pk}"


def bump_index_version(kb_id):
    KnowledgeBase.objects.filter(pk=kb_id).update(index_version=models.F("index_version") + 1)


class Chunk(models.Model):
    kb = models.ForeignKey(KnowledgeBase, on_delete=models.CASCADE, related_name="chunks")
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="chunks")
    index = models.IntegerField()
    text = models.TextField()
    vector = models.BinaryField()  # float32 bytes, L2-normalised
    char_len = models.IntegerField(default=0)

    class Meta:
        ordering = ["document_id", "index"]
        indexes = [models.Index(fields=["kb"])]
