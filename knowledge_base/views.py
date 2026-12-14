from django.db.models import Count, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from config.api import ErrorSerializer
from execution.tasks import ingest_document_task

from .models import Chunk, Document, KnowledgeBase
from .serializers import DocumentSerializer, KnowledgeBaseSerializer

_DOC_ID = OpenApiParameter("doc_id", int, "path")


def _count(model):
    """Per-KB row count as a scalar subquery (avoids join fan-out)."""
    rows = (model.objects.filter(kb=OuterRef("pk")).order_by().values("kb")
            .annotate(n=Count("pk")).values("n"))
    return Coalesce(Subquery(rows, output_field=IntegerField()), 0)


class KnowledgeBaseViewSet(viewsets.ModelViewSet):
    queryset = KnowledgeBase.objects.none()  # model hint for the API schema; see get_queryset
    serializer_class = KnowledgeBaseSerializer

    def get_queryset(self):
        qs = KnowledgeBase.objects.filter(user=self.request.user)
        if self.action == "list":
            qs = qs.annotate(document_total=_count(Document), chunk_sum=_count(Chunk))
        return qs

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    # ---- documents ----------------------------------------------------------

    @extend_schema(methods=["GET"], responses=DocumentSerializer(many=True))
    @extend_schema(
        methods=["POST"], description="Send exactly one of `file` (multipart), `url` or `text`.",
        request=inline_serializer("DocumentCreate", {
            "title": serializers.CharField(required=False), "file": serializers.FileField(required=False),
            "url": serializers.URLField(required=False), "text": serializers.CharField(required=False),
        }),
        responses={201: DocumentSerializer, 400: ErrorSerializer})
    @action(detail=True, methods=["get", "post"])
    def documents(self, request, pk=None):
        kb = self.get_object()
        if request.method == "GET":
            return Response(DocumentSerializer(kb.documents.all(), many=True).data)

        # POST — exactly one of: multipart file / {"url"} / {"title","text"}
        upload = request.FILES.get("file")
        url = (request.data.get("url") or "").strip()
        text = request.data.get("text") or ""
        if upload:
            doc = Document.objects.create(
                kb=kb, source_type="upload", file=upload,
                title=request.data.get("title") or upload.name)
        elif url:
            doc = Document.objects.create(
                kb=kb, source_type="url", url=url,
                title=request.data.get("title") or url[:200])
        elif text.strip():
            doc = Document.objects.create(
                kb=kb, source_type="text", text=text,
                title=request.data.get("title") or "Pasted text")
        else:
            return Response(
                {"detail": "Provide a file, a url, or text."}, status=400)
        ingest_document_task(doc.id)
        return Response(DocumentSerializer(doc).data, status=201)

    @extend_schema(responses={204: None}, parameters=[_DOC_ID])
    @action(detail=True, methods=["delete"], url_path=r"documents/(?P<doc_id>[0-9]+)")
    def delete_document(self, request, pk=None, doc_id=None):
        kb = self.get_object()
        deleted, _ = kb.documents.filter(id=doc_id).delete()
        if not deleted:
            return Response({"detail": "Not found."}, status=404)
        return Response(status=204)

    @extend_schema(request=None, responses=DocumentSerializer, parameters=[_DOC_ID])
    @action(detail=True, methods=["post"],
            url_path=r"documents/(?P<doc_id>[0-9]+)/reindex")
    def reindex_document(self, request, pk=None, doc_id=None):
        kb = self.get_object()
        doc = kb.documents.filter(id=doc_id).first()
        if doc is None:
            return Response({"detail": "Not found."}, status=404)
        doc.status = "pending"
        doc.save(update_fields=["status"])
        ingest_document_task(doc.id)
        return Response(DocumentSerializer(doc).data)

    # ---- retrieval ----------------------------------------------------------

    @extend_schema(
        parameters=[OpenApiParameter("q", str, required=True), OpenApiParameter("top_k", int, default=4)],
        responses={200: inline_serializer("SearchResults", {
            "query": serializers.CharField(),
            "results": inline_serializer("SearchHit", {
                "text": serializers.CharField(), "score": serializers.FloatField(),
                "document": serializers.CharField(), "document_id": serializers.IntegerField(),
                "index": serializers.IntegerField(),
            }, many=True),
        }), 400: ErrorSerializer})
    @action(detail=True, methods=["get"])
    def search(self, request, pk=None):
        from .ingest import search as kb_search

        kb = self.get_object()
        query = (request.query_params.get("q") or "").strip()
        if not query:
            return Response({"detail": "Pass ?q=your+question"}, status=400)
        try:
            top_k = int(request.query_params.get("top_k") or 4)
        except ValueError:
            top_k = 4
        try:
            hits = kb_search(kb, query, top_k=top_k)
        except Exception as exc:  # noqa: BLE001 — e.g. missing credential
            return Response({"detail": str(exc)}, status=400)
        return Response({"query": query, "results": hits})
