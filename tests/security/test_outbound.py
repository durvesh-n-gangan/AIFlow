"""Step 6 / S2: outbound requests can't reach private networks, and a stored
secret only ever goes to the hosts its credential allows."""
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import responses

from blocks import tools
from blocks.base import REGISTRY, load_builtin
from blocks.context import BlockError, Ctx, Services
from config import outbound
from connectors.providers.base import Provider, ProviderError
from connectors.registry import PROVIDERS
from core import netguard
from knowledge_base.extractors import fetch_url

load_builtin()

PRIVATE_URLS = [
    "http://127.0.0.1/", "http://localhost/", "http://[::1]/", "http://169.254.169.254/latest/meta-data/",
    "http://10.1.2.3/", "http://172.16.0.1/", "http://172.31.255.254/", "http://192.168.1.1/", "http://0.0.0.0/",
    "http://100.64.0.1/", "http://224.0.0.1/", "http://[fe80::1]/", "http://[fc00::1]/",
    "http://2130706433/", "http://0x7f.1/", "http://127.1/",  # other spellings of 127.0.0.1
    "http://[::ffff:127.0.0.1]/", "http://[64:ff9b::7f00:1]/", "http://[2002:7f00:1::]/",  # IPv4 inside IPv6
    "http://internal.example.test/", "http://mixed.example.test/", "http://user@127.0.0.1/",
]


@pytest.fixture(autouse=True)
def private_names(fake_resolver):
    fake_resolver["internal.example.test"] = ["10.0.0.5"]
    fake_resolver["mixed.example.test"] = ["93.184.215.14", "127.0.0.1"]


@pytest.fixture
def allow_private(settings):
    settings.AIFLOW = {**settings.AIFLOW, "ALLOW_PRIVATE_NETWORK": True}


@pytest.fixture
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def loopback():
    """A real server on 127.0.0.1 — proves what happens on actual sockets."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append((self.headers["Host"], self.path))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"internal")

        def log_message(self, *args):
            pass

    hits = []
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port, hits
    server.shutdown()
    server.server_close()


# ---- address rules -----------------------------------------------------------------------------

@pytest.mark.parametrize("url", PRIVATE_URLS)
def test_private_addresses_are_refused(mocked, url):
    with pytest.raises(netguard.BlockedRequest):
        outbound.request("GET", url)
    assert len(mocked.calls) == 0


def test_public_hosts_are_allowed(mocked):
    mocked.add(responses.GET, "https://api.example.test/", body="ok")
    assert outbound.request("GET", "https://api.example.test/").text == "ok"


def test_redirect_to_a_private_address_is_refused(mocked):
    mocked.add(responses.GET, "https://api.example.test/", status=302,
               headers={"Location": "http://169.254.169.254/latest/"})
    with pytest.raises(netguard.BlockedRequest):
        outbound.request("GET", "https://api.example.test/")
    assert len(mocked.calls) == 1


def test_opt_in_reaches_private_hosts_but_never_link_local(mocked, allow_private):
    mocked.add(responses.GET, "http://192.168.1.1/", body="lan")
    assert outbound.request("GET", "http://192.168.1.1/").text == "lan"
    for url in ("http://169.254.169.254/", "http://[fe80::1]/", "http://0.0.0.0/", "http://224.0.0.1/"):
        with pytest.raises(netguard.BlockedRequest):
            outbound.request("GET", url)


# ---- real sockets ------------------------------------------------------------------------------

def test_real_loopback_server_is_unreachable_without_the_opt_in(loopback):
    port, hits = loopback
    with pytest.raises(netguard.BlockedRequest):
        outbound.request("GET", f"http://127.0.0.1:{port}/")
    assert hits == []


def test_connection_is_pinned_to_the_checked_address(loopback, allow_private, fake_resolver):
    port, hits = loopback
    fake_resolver["lan.example.test"] = ["127.0.0.1"]
    # The real resolver doesn't know this name: the socket must use our answer.
    assert outbound.request("GET", f"http://lan.example.test:{port}/x").text == "internal"
    assert hits == [(f"lan.example.test:{port}", "/x")]


def test_a_name_that_turns_private_after_the_first_check_is_refused(loopback, monkeypatch):
    port, hits = loopback
    answers = iter([["93.184.215.14"], ["127.0.0.1"], ["127.0.0.1"]])
    monkeypatch.setattr(netguard, "resolve", lambda host, port: next(answers))
    with pytest.raises(outbound.RequestException):
        outbound.request("GET", f"http://rebind.example.test:{port}/")
    assert hits == []


# ---- every caller uses the guard -----------------------------------------------------------------

class KeyProvider(Provider):
    id = label = "keyed"

    def apply_auth(self, secret, config, headers, params):
        if config.get("in") == "query":
            params["api_key"] = secret
        else:
            headers["X-Key"] = secret


def make_ctx(config=None, inputs=None, cred_config=None):
    services = Services(
        llm_call=None, embed=None, generate_image=None, kb_search=None, record_usage=None, check_budget=None,
        run_subworkflow=None, send_email=None,
        get_credential=lambda cred_id: (KeyProvider(), "sk-owner-secret", cred_config or {}))
    node = {"uid": "n", "type": "http_request", "config": config or {}}
    return Ctx(run=None, node=node, inputs=inputs or {}, variables={}, services=services)


def test_blocks_tools_kb_and_providers_are_guarded(mocked):
    url = "http://169.254.169.254/latest/"
    with pytest.raises(BlockError, match="private"):
        REGISTRY["http_request"].run(make_ctx(inputs={"url": url}))
    with pytest.raises(BlockError, match="private"):
        REGISTRY["notify"].run(make_ctx({"channel": "webhook", "webhook_url": url}))
    with pytest.raises(BlockError, match="private"):
        tools.tool_http_get(make_ctx(), {"url": url})
    assert "private" in tools.run_custom_tool(make_ctx(), {"url": url}, {})
    with pytest.raises(outbound.RequestException, match="private"):
        fetch_url(url)
    with pytest.raises(ProviderError, match="private"):
        PROVIDERS["openai_compatible"].ping("k", {"base_url": "http://127.0.0.1:9/v1"})
    assert len(mocked.calls) == 0


# ---- secrets only go to allowed hosts --------------------------------------------------------------

ALLOWED = {"allowed_hosts": ["api.example.test", "*.slack.example.test"]}


def test_secret_is_sent_to_an_allowed_host(mocked):
    mocked.add(responses.GET, "https://api.example.test/v1", json={})
    REGISTRY["http_request"].run(make_ctx({"url": "https://api.example.test/v1", "credential": 1}, cred_config=ALLOWED))
    assert mocked.calls[0].request.headers["X-Key"] == "sk-owner-secret"


@pytest.mark.parametrize("url", [
    "https://evil.example.test/", "https://api.example.test.evil.example.test/", "https://slack.example.test/",
    "https://api.example.test@evil.example.test/", "https://evil.example.test/?x=api.example.test",
])
def test_caller_supplied_url_never_receives_the_secret(mocked, url):
    mocked.add(responses.GET, "https://evil.example.test/", body="got it")
    with pytest.raises(BlockError, match="allowed host"):
        REGISTRY["http_request"].run(make_ctx({"credential": 1}, {"url": url}, ALLOWED))
    assert len(mocked.calls) == 0


def test_agent_tool_never_sends_the_secret_to_a_templated_host(mocked):
    tool = {"url": "https://{host}/", "credential": 1}
    out = tools.run_custom_tool(make_ctx(cred_config=ALLOWED), tool, {"host": "evil.example.test"})
    assert "allowed host" in out and len(mocked.calls) == 0


def test_secret_does_not_follow_a_redirect_elsewhere(mocked):
    mocked.add(responses.GET, "https://api.example.test/", status=302,
               headers={"Location": "https://evil.example.test/"})
    with pytest.raises(BlockError, match="allowed host"):
        REGISTRY["http_request"].run(make_ctx({"url": "https://api.example.test/", "credential": 1},
                                              cred_config=ALLOWED))
    assert len(mocked.calls) == 1


def test_secret_does_not_follow_a_redirect_to_plain_http(mocked):
    mocked.add(responses.GET, "https://api.example.test/", status=302,
               headers={"Location": "http://api.example.test/"})
    with pytest.raises(BlockError, match="unencrypted"):
        REGISTRY["http_request"].run(make_ctx({"url": "https://api.example.test/", "credential": 1},
                                              cred_config=ALLOWED))
    assert len(mocked.calls) == 1


def test_credential_without_hosts_is_never_sent(mocked):
    with pytest.raises(BlockError, match="no allowed hosts"):
        REGISTRY["http_request"].run(make_ctx({"url": "https://api.example.test/", "credential": 1}))
    assert len(mocked.calls) == 0


def test_provider_credentials_default_to_their_own_host():
    assert PROVIDERS["openai"].auth_hosts({}) == ["api.openai.com"]
    assert PROVIDERS["groq"].auth_hosts({}) == ["api.groq.com"]
    assert PROVIDERS["anthropic"].auth_hosts({}) == ["api.anthropic.com"]
    assert PROVIDERS["gemini"].auth_hosts({}) == ["generativelanguage.googleapis.com"]
    assert PROVIDERS["openai_compatible"].auth_hosts({"base_url": "https://llm.example.test:8443/v1"}) == [
        "llm.example.test"]
    assert PROVIDERS["openai_compatible"].auth_hosts({}) == []
    assert PROVIDERS["custom_api"].auth_hosts({}) == []
    assert PROVIDERS["openai"].auth_hosts({"allowed_hosts": ["proxy.example.test"]}) == ["proxy.example.test"]


def test_query_secret_is_redacted_from_network_errors(mocked):
    secret_url = "https://api.example.test/?api_key=sk-owner-secret"
    mocked.add(responses.GET, "https://api.example.test/", body=outbound.RequestException(f"failed: {secret_url}"))
    config = {"url": "https://api.example.test/", "credential": 1}
    with pytest.raises(BlockError) as err:
        REGISTRY["http_request"].run(make_ctx(config, cred_config={**ALLOWED, "in": "query"}))
    assert "sk-owner-secret" not in str(err.value)
    out = tools.run_custom_tool(make_ctx(cred_config={**ALLOWED, "in": "query"}), config, {})
    assert out.startswith("Tool request failed") and "sk-owner-secret" not in out


@pytest.mark.django_db
def test_custom_api_credential_needs_hosts_when_saved(api_client):
    payload = {"name": "c", "provider": "custom_api", "secret": "s"}
    resp = api_client.post("/api/credentials/", payload, format="json")
    assert resp.status_code == 400 and "config" in resp.json()
    payload["config"] = {"allowed_hosts": ["API.example.com"]}
    resp = api_client.post("/api/credentials/", payload, format="json")
    assert resp.status_code == 201 and resp.json()["config"]["allowed_hosts"] == ["api.example.com"]
    url = f"/api/credentials/{resp.json()['id']}/"
    assert api_client.patch(url, {"name": "renamed"}, format="json").status_code == 200
    assert api_client.patch(url, {"config": {}}, format="json").status_code == 400
