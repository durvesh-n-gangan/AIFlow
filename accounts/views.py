from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.forms import UserCreationForm
from django.http import Http404
from django.shortcuts import redirect, render
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import UserSettings, default_settings


def signup(request):
    if not settings.AIFLOW["ALLOW_SIGNUP"]:
        raise Http404
    if request.user.is_authenticated:
        return redirect("/")
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        return redirect("/")
    return render(request, "auth/signup.html", {"form": form})


_SETTINGS = inline_serializer("Settings", {
    "default_chat_credential": serializers.IntegerField(allow_null=True, required=False),
    "default_chat_model": serializers.CharField(allow_blank=True, required=False),
    "default_embed_credential": serializers.IntegerField(allow_null=True, required=False),
    "default_embed_model": serializers.CharField(allow_blank=True, required=False),
    "notify_email": serializers.CharField(allow_blank=True, required=False),
})


@extend_schema(methods=["GET"], responses=_SETTINGS)
@extend_schema(methods=["PUT"], request=_SETTINGS, responses=_SETTINGS)
@api_view(["GET", "PUT"])
def settings_api(request):
    obj, _ = UserSettings.objects.get_or_create(user=request.user)
    if request.method == "PUT":
        merged = {**default_settings(), **obj.defaults, **(request.data or {})}
        obj.defaults = {k: merged[k] for k in default_settings()}
        obj.save(update_fields=["defaults", "updated_at"])
    return Response({**default_settings(), **obj.defaults})
