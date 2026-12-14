from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, viewsets
from rest_framework.decorators import action, api_view
from rest_framework.response import Response

from .models import Credential
from .registry import ProviderError, providers_meta
from .serializers import CredentialSerializer


@extend_schema(responses=inline_serializer("Provider", {
    "id": serializers.CharField(), "label": serializers.CharField(), "docs_url": serializers.CharField(),
    "capabilities": serializers.ListField(child=serializers.CharField()),
    "credential_fields": serializers.ListField(child=serializers.DictField()),
    "chat_models": serializers.ListField(child=serializers.CharField()),
    "embed_models": serializers.ListField(child=serializers.CharField()),
    "image_models": serializers.ListField(child=serializers.CharField()),
}, many=True))
@api_view(["GET"])
def providers(request):
    return Response(providers_meta())


class CredentialViewSet(viewsets.ModelViewSet):
    serializer_class = CredentialSerializer
    queryset = Credential.objects.none()  # model hint for the API schema; see get_queryset

    def get_queryset(self):
        return Credential.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @extend_schema(request=None, responses=inline_serializer("ConnectionTest", {
        "ok": serializers.BooleanField(), "message": serializers.CharField()}))
    @action(detail=True, methods=["post"])
    def test(self, request, pk=None):
        cred = self.get_object()
        try:
            cred.provider_obj.ping(cred.secret, cred.config or {})
            return Response({"ok": True, "message": "Connection looks good."})
        except ProviderError as exc:
            return Response({"ok": False, "message": str(exc)}, status=200)
