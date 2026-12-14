"""Shared pytest fixtures.

Every test gets a deterministic in-process ``stub`` provider registered in the
connector registry, so nothing ever calls a real AI API.
"""
import pytest

from connectors import registry
from connectors.providers.base import Provider, ProviderError, normalize_usage


class StubProvider(Provider):
    id = "stub"
    label = "Stub"
    capabilities = {"chat", "embed", "image", "http"}
    chat_models = ["stub-model"]
    embed_models = ["stub-embed"]
    image_models = ["stub-image"]

    def __init__(self):
        self.calls = []
        self.replies = []  # queued replies (str, Exception, or callable(messages) -> str)

    def chat(self, secret, config, model, messages, params):
        self.calls.append({"kind": "chat", "secret": secret, "model": model,
                           "messages": messages, "params": params})
        if self.replies:
            reply = self.replies.pop(0)
            text = reply(messages) if callable(reply) else reply
        else:
            last = messages[-1]["content"] if messages else ""
            if isinstance(last, list):
                last = " ".join(p.get("text", "") for p in last if isinstance(p, dict))
            text = f"echo: {last}"
        if isinstance(text, Exception):
            raise text
        return {"text": text, "usage": normalize_usage(10, 5)}

    def embed(self, secret, config, model, texts):
        from core import hashvec

        self.calls.append({"kind": "embed", "model": model, "texts": list(texts)})
        vectors = hashvec.embed(list(texts))
        return {"vectors": vectors.tolist(), "usage": normalize_usage(len(texts), 0)}

    def generate_image(self, secret, config, model, prompt, params):
        self.calls.append({"kind": "image", "model": model, "prompt": prompt})
        return {"b64": "aGVsbG8=", "usage": {}}

    def ping(self, secret, config):
        if secret == "bad":
            raise ProviderError("Stub: invalid key", status=401)

    def chat_calls(self):
        return [c for c in self.calls if c["kind"] == "chat"]


@pytest.fixture(autouse=True)
def stub_provider(monkeypatch):
    stub = StubProvider()
    monkeypatch.setitem(registry.PROVIDERS, "stub", stub)
    return stub


@pytest.fixture(autouse=True)
def _no_hostname_lookup(monkeypatch):
    """Django resolves the machine's FQDN for Message-IDs; slow or hanging DNS
    must not slow the suite down."""
    from django.core.mail.utils import DNS_NAME

    monkeypatch.setattr(DNS_NAME, "_fqdn", "testhost", raising=False)


@pytest.fixture(autouse=True)
def fake_resolver(monkeypatch):
    """No real DNS in tests: every name is public unless the test maps it.
    Numeric hosts still go through the system's own parsing."""
    import socket

    from core import netguard

    names = {"localhost": ["127.0.0.1"]}

    def resolve(host, port):
        try:
            found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_NUMERICHOST)
            return [info[4][0] for info in found]
        except socket.gaierror:
            return names.get(host, ["93.184.215.14"])

    monkeypatch.setattr(netguard, "resolve", resolve)
    return names


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    from django.core.cache import cache

    cache.clear()


@pytest.fixture(autouse=True)
def _fresh_vector_cache():
    from knowledge_base import vector_store

    vector_store.clear_cache()
    yield
    vector_store.clear_cache()


@pytest.fixture
def user(db):
    from tests.factories import UserFactory

    return UserFactory(username="alice")


@pytest.fixture
def other_user(db):
    from tests.factories import UserFactory

    return UserFactory(username="bob")


@pytest.fixture
def credential(user):
    from tests.factories import CredentialFactory

    return CredentialFactory(user=user)


@pytest.fixture
def api_client(user):
    from rest_framework.test import APIClient

    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def other_client(other_user):
    from rest_framework.test import APIClient

    client = APIClient()
    client.force_authenticate(other_user)
    return client
