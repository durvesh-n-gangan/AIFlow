import re

from rest_framework import serializers

from .models import Credential
from .registry import PROVIDERS

# bare hostname, optionally with a leading "*." wildcard label
_HOST_RE = re.compile(r"^(\*\.)?([a-z0-9-]+\.)*[a-z0-9-]+$", re.I)


class CredentialSerializer(serializers.ModelSerializer):
    secret = serializers.CharField(write_only=True, required=False, allow_blank=True,
                                   style={"input_type": "password"})
    secret_set = serializers.SerializerMethodField()
    capabilities = serializers.SerializerMethodField()

    class Meta:
        model = Credential
        fields = ["id", "name", "provider", "secret", "secret_set", "hint",
                  "config", "capabilities", "created_at", "updated_at"]
        read_only_fields = ["hint", "created_at", "updated_at"]

    def get_secret_set(self, obj) -> bool:
        return bool(obj.secret)

    def get_capabilities(self, obj) -> list[str]:
        provider = PROVIDERS.get(obj.provider)
        return sorted(provider.capabilities) if provider else []

    def validate_name(self, value):
        clash = Credential.objects.filter(user=self.context["request"].user, name=value)
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError("You already have a credential with this name.")
        return value

    def validate_provider(self, value):
        if value not in PROVIDERS:
            raise serializers.ValidationError(f"Unknown provider '{value}'.")
        return value

    def validate_config(self, value):
        value = value or {}
        hosts = value.get("allowed_hosts")
        if hosts is not None:
            if not isinstance(hosts, list) or not hosts:
                raise serializers.ValidationError("allowed_hosts must be a non-empty list of hostnames.")
            for host in hosts:
                if not isinstance(host, str) or not _HOST_RE.match(host.strip()):
                    raise serializers.ValidationError(
                        f"Invalid host {host!r}: use a bare hostname like api.example.com or *.example.com.")
            value["allowed_hosts"] = [h.strip().lower() for h in hosts]
        return value

    def validate(self, attrs):
        provider = attrs.get("provider") or getattr(self.instance, "provider", "")
        secret = (attrs.get("secret") or "").strip() or getattr(self.instance, "secret", "")
        if not secret and PROVIDERS[provider].secret_required:
            raise serializers.ValidationError({"secret": "An API key / secret is required."})
        if (provider == "custom_api" and (self.instance is None or "config" in attrs)
                and not (attrs.get("config") or {}).get("allowed_hosts")):
            raise serializers.ValidationError(
                {"config": ["List the allowed hosts: the only places this secret may be sent to."]})
        return attrs

    def create(self, validated):
        secret = validated.pop("secret", "")
        cred = Credential(**validated)
        cred.set_secret(secret.strip())
        cred.save()
        return cred

    def update(self, instance, validated):
        secret = validated.pop("secret", None)
        for key, value in validated.items():
            setattr(instance, key, value)
        if secret is not None and secret.strip():  # blank = keep existing
            instance.set_secret(secret.strip())
        instance.save()
        return instance
