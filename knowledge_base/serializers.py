from rest_framework import serializers

from .models import Document, KnowledgeBase


class KnowledgeBaseSerializer(serializers.ModelSerializer):
    document_count = serializers.SerializerMethodField()
    chunk_total = serializers.SerializerMethodField()

    class Meta:
        model = KnowledgeBase
        fields = ["id", "name", "description", "embedder", "credential",
                  "embed_model", "dim", "chunk_size", "chunk_overlap",
                  "document_count", "chunk_total", "created_at"]
        read_only_fields = ["dim", "created_at"]

    def get_document_count(self, obj):
        return obj.documents.count()

    def get_chunk_total(self, obj):
        return obj.chunks.count()

    def validate_credential(self, value):
        if value is not None and value.user_id != self.context["request"].user.id:
            raise serializers.ValidationError("Not your credential.")
        return value

    def validate(self, attrs):
        embedder = attrs.get("embedder", getattr(self.instance, "embedder", "builtin"))
        credential = attrs.get("credential", getattr(self.instance, "credential", None))
        if embedder == "api" and credential is None:
            raise serializers.ValidationError(
                {"credential": "API embedding needs a credential."})
        return attrs


class DocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Document
        fields = ["id", "title", "source_type", "url", "status", "error",
                  "chunk_count", "created_at"]
