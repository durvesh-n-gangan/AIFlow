"""Step 4: encrypted credentials — field, API, rotation."""
import pytest
from django.core.management import call_command
from django.db import connection

from connectors import fields
from connectors.models import Credential
from tests.factories import CredentialFactory

pytestmark = pytest.mark.django_db


def raw_secret(cred):
    with connection.cursor() as cur:
        cur.execute("SELECT secret FROM connectors_credential WHERE id = %s", [cred.id])
        return cur.fetchone()[0]


def test_secret_encrypted_at_rest_and_round_trips(user):
    cred = CredentialFactory(user=user)
    assert raw_secret(cred).startswith("enc::") and "sk-test-1234" not in raw_secret(cred)
    assert Credential.objects.get(id=cred.id).secret == "sk-test-1234"
    assert cred.hint == "…1234"


def test_wrong_key_gives_clear_error(user, settings):
    cred = CredentialFactory(user=user)
    settings.CREDENTIAL_ENCRYPTION_KEY = "a-completely-different-key"
    with pytest.raises(ValueError, match="CREDENTIAL_ENCRYPTION_KEY"):
        Credential.objects.get(id=cred.id).secret  # noqa: B018


def test_plaintext_legacy_value_tolerated():
    assert fields.decrypt("plain") == "plain" and fields.decrypt("") == ""


def test_rotation_keeps_old_secrets_readable_and_rotate_command_reencrypts(user, settings):
    settings.CREDENTIAL_ENCRYPTION_KEY = "old-key"
    cred = CredentialFactory(user=user)
    before = raw_secret(cred)
    settings.CREDENTIAL_ENCRYPTION_KEY = "new-key, old-key"
    assert Credential.objects.get(id=cred.id).secret == "sk-test-1234"
    call_command("rotate_credentials", verbosity=0)
    after = raw_secret(cred)
    assert after != before
    settings.CREDENTIAL_ENCRYPTION_KEY = "new-key"  # old key retired
    assert Credential.objects.get(id=cred.id).secret == "sk-test-1234"


# ---- API --------------------------------------------------------------------------------------

def test_create_never_returns_secret(api_client):
    resp = api_client.post("/api/credentials/", {"name": "k", "provider": "stub", "secret": " sk-abcdef "},
                           format="json")
    assert resp.status_code == 201, resp.content
    data = resp.json()
    assert "secret" not in data and data["secret_set"] is True and data["hint"] == "…cdef"
    assert Credential.objects.get(id=data["id"]).secret == "sk-abcdef"
    listed = api_client.get("/api/credentials/").json()
    assert all("secret" not in c for c in listed)


def test_create_requires_secret_and_known_provider(api_client):
    assert api_client.post("/api/credentials/", {"name": "k", "provider": "stub"}, format="json").status_code == 400
    resp = api_client.post("/api/credentials/", {"name": "k", "provider": "nope", "secret": "x"}, format="json")
    assert resp.status_code == 400 and "provider" in resp.json()


def test_ollama_needs_no_key(api_client):
    resp = api_client.post("/api/credentials/", {"name": "local", "provider": "ollama"}, format="json")
    assert resp.status_code == 201, resp.content
    assert resp.json()["secret_set"] is False and resp.json()["hint"] == ""
    url = f"/api/credentials/{resp.json()['id']}/"
    assert api_client.patch(url, {"name": "renamed"}, format="json").status_code == 200
    # turning it into a provider that does need a key must ask for one
    assert "secret" in api_client.patch(url, {"provider": "openai"}, format="json").json()
    assert api_client.patch(url, {"provider": "openai", "secret": "sk-abcdef"}, format="json").status_code == 200


def test_blank_secret_on_update_keeps_existing(api_client, credential):
    resp = api_client.patch(f"/api/credentials/{credential.id}/", {"secret": "", "name": "renamed"}, format="json")
    assert resp.status_code == 200
    credential.refresh_from_db()
    assert credential.secret == "sk-test-1234" and credential.name == "renamed"
    api_client.patch(f"/api/credentials/{credential.id}/", {"secret": "sk-new-9999"}, format="json")
    credential.refresh_from_db()
    assert credential.secret == "sk-new-9999" and credential.hint == "…9999"


def test_test_endpoint_reports_ok_and_failure(api_client, user):
    good = CredentialFactory(user=user)
    bad = CredentialFactory(user=user, secret="bad")
    assert api_client.post(f"/api/credentials/{good.id}/test/").json()["ok"] is True
    resp = api_client.post(f"/api/credentials/{bad.id}/test/")
    assert resp.status_code == 200 and resp.json() == {"ok": False, "message": "Stub: invalid key"}


def test_allowed_hosts_validated(api_client):
    ok = api_client.post("/api/credentials/", {"name": "a", "provider": "stub", "secret": "s",
                                               "config": {"allowed_hosts": ["api.example.com", "*.slack.com"]}},
                         format="json")
    assert ok.status_code == 201, ok.content
    for bad in (["https://api.example.com"], "api.example.com", [""], ["a/b"]):
        resp = api_client.post("/api/credentials/", {"name": f"b{bad!r}", "provider": "stub", "secret": "s",
                                                     "config": {"allowed_hosts": bad}}, format="json")
        assert resp.status_code == 400, bad


def test_providers_endpoint_lists_registry(api_client):
    ids = {p["id"] for p in api_client.get("/api/providers/").json()}
    assert {"openai", "anthropic", "stub"} <= ids
