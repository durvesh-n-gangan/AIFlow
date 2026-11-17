from django.contrib import admin

from .models import Chunk, Document, KnowledgeBase


@admin.register(KnowledgeBase)
class KnowledgeBaseAdmin(admin.ModelAdmin):
    list_display = ["id", "name", "user", "embedder", "dim", "created_at"]


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ["id", "title", "kb", "source_type", "status", "chunk_count"]
    list_filter = ["status", "source_type"]


@admin.register(Chunk)
class ChunkAdmin(admin.ModelAdmin):
    list_display = ["id", "kb", "document", "index", "char_len"]
