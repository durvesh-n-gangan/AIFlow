from rest_framework import viewsets
from rest_framework.decorators import action, api_view
from rest_framework.response import Response

from .models import Credential
from .registry import ProviderError, providers_meta
from .serializers import CredentialSerializer


@api_view(["GET"])
def providers(request):
    return Response(providers_meta())


class CredentialViewSet(viewsets.ModelViewSet):
    serializer_class = CredentialSerializer

    def get_queryset(self):
        return Credential.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @action(detail=True, methods=["post"])
    def test(self, request, pk=None):
        cred = self.get_object()
        try:
            cred.provider_obj.ping(cred.secret, cred.config or {})
            return Response({"ok": True, "message": "Connection looks good."})
        except ProviderError as exc:
            return Response({"ok": False, "message": str(exc)}, status=200)
