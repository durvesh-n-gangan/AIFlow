"""Step 6 / S5 + S7 + headers: unsafe production settings stop the server from
starting, pages carry a content policy, and secrets stay out of logs."""
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import responses

from core.redact import MASK, redact
from tests.factories import CredentialFactory, build_workflow, node, run_sync

ROOT = Path(__file__).resolve().parents[2]
PRODUCTION = {
    "DEBUG": "false", "TASKS_EAGER": "false", "BEHIND_PROXY": "true", "ALLOWED_HOSTS": "example.test",
    "SECRET_KEY": "prod-0123456789abcdefghijklmnopqrstuvwxyz0123456789", "CREDENTIAL_ENCRYPTION_KEY": "enc-key",
}


def manage(*args, **env):
    clean = {"PATH": os.environ.get("PATH", ""), "AIFLOW_SKIP_DOTENV": "1", **env}
    return subprocess.run([sys.executable, "manage.py", *args], cwd=ROOT, env=clean, capture_output=True, text=True)


# ---- system checks ---------------------------------------------------------------------------------

def test_deploy_check_passes_with_production_settings():
    out = manage("check", "--deploy", "--fail-level", "WARNING", **PRODUCTION)
    assert out.returncode == 0, out.stderr


@pytest.mark.parametrize("change, code", [
    ({"SECRET_KEY": "dev-only-insecure-key-change-me"}, "aiflow.E001"),
    ({"CREDENTIAL_ENCRYPTION_KEY": ""}, "aiflow.E002"),
    ({"ALLOW_SIGNUP": "true", "ENABLE_CODE_BLOCK": "true"}, "aiflow.E003"),
    ({"TASKS_EAGER": "true"}, "aiflow.E004"),
])
def test_unsafe_production_settings_fail_the_plain_check(change, code):
    """The plain check, not --deploy: it is the one migrate and run_huey run on every start."""
    out = manage("check", **{**PRODUCTION, **change})
    assert out.returncode != 0 and code in out.stderr


def test_development_defaults_pass():
    out = manage("check")
    assert out.returncode == 0, out.stderr


def test_one_of_signup_and_code_block_is_fine():
    assert manage("check", **PRODUCTION, ALLOW_SIGNUP="true").returncode == 0
    assert manage("check", **PRODUCTION, ENABLE_CODE_BLOCK="true").returncode == 0


# ---- headers ---------------------------------------------------------------------------------------

@pytest.mark.django_db
def test_pages_have_a_policy_and_their_scripts_carry_its_nonce(client, user):
    client.force_login(user)
    seen = set()
    for url in ("/", "/runs/", "/credentials/", "/knowledge/", "/usage/", "/settings/", "/templates/"):
        resp = client.get(url)
        assert resp.status_code == 200, url
        policy = resp["Content-Security-Policy"]
        script_src = re.search(r"script-src ([^;]+)", policy)[1]
        assert "unsafe" not in script_src and "frame-ancestors 'none'" in policy
        nonce = re.search(r"'nonce-([^']+)'", script_src)[1]
        seen.add(nonce)
        inline = re.findall(r"<script(?![^>]*\bsrc=)([^>]*)>", resp.content.decode())
        assert inline and all(f'nonce="{nonce}"' in attrs for attrs in inline), url
    assert len(seen) == 7  # never reused


def test_no_template_has_an_inline_script_without_a_nonce_or_an_event_handler():
    for path in (ROOT / "templates").rglob("*.html"):
        html = path.read_text()
        assert "<script>" not in html, path
        assert not re.search(r"<[a-z][^>]*\son[a-z]+=\"", html), path


def test_hsts_only_where_https_is_expected():
    code = "from django.conf import settings; print(settings.SECURE_HSTS_SECONDS)"

    def seconds(**env):
        return int(manage("shell", "-v", "0", "-c", code, **env).stdout.split()[-1])

    assert seconds(**PRODUCTION) > 0
    assert seconds(**PRODUCTION, COOKIES_SECURE="false") == 0  # plain HTTP on a LAN
    assert seconds(**PRODUCTION, HSTS_SECONDS="3600") == 3600
    assert seconds() == 0


# ---- redaction -------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "GET https://x.test/?api_key=s3cr3t-value&page=2 failed", "https://x.test/?a=1&access_token=s3cr3t-value",
    "Authorization: Bearer s3cr3t-value", "https://bob:s3cr3t-value@x.test/", "POST /hooks/s3cr3t-value/ 429",
    "url: /services/T0/B0/s3cr3t-value", "key sk-s3cr3t-value-abcdef rejected",
])
def test_credential_shapes_are_masked(text):
    assert "s3cr3t-value" not in redact(text) and MASK in redact(text)


def test_known_secrets_are_masked_in_every_spelling():
    secret = "p@ss word/1"
    text = "p@ss word/1 | p%40ss%20word%2F1 | p%40ss+word%2F1 | cEBzcyB3b3JkLzE="
    assert redact(text, [secret]) == " | ".join([MASK] * 4)


@pytest.mark.parametrize("text", [
    "Extracted 42 chars from a.txt → https://x.test/?page=2&keyword=tokens (3 tokens)",
    "Basic authentication failed, bearer credentials expected", "GET https://x.test/services/users/7 → 200",
])
def test_ordinary_text_is_untouched(text):
    assert redact(text, ["", None, "x"]) == text


@pytest.mark.django_db
@responses.activate
def test_secrets_never_reach_step_logs_or_run_errors(user):
    cred = CredentialFactory(user=user, secret="unusual secret 42", config={"allowed_hosts": ["api.example.test"]})
    responses.add(responses.GET, "https://api.example.test/", body="you sent unusual secret 42", status=500)
    wf = build_workflow(user, [node("h", "http_request", url="https://api.example.test/?token=abc123def",
                                    credential=cred.id, fail_on_error=True)], [])
    run = run_sync(user, wf)
    step = run.steps.get()
    assert run.status == "failed" and "HTTP 500" in run.error
    for text in (run.error, step.error, step.logs):
        assert "unusual secret 42" not in text and "abc123def" not in text


@pytest.mark.django_db
@responses.activate
def test_request_urls_are_masked_in_step_logs(user):
    responses.add(responses.GET, "https://api.example.test/", body="ok")
    wf = build_workflow(user, [node("h", "http_request", url="https://api.example.test/?token=abc123def&page=2")], [])
    logs = run_sync(user, wf).steps.get().logs
    assert "page=2" in logs and "abc123def" not in logs


def test_server_log_lines_are_masked():
    from config.logging import JsonFormatter

    record = logging.LogRecord("django.request", logging.WARNING, __file__, 1, "Too Many Requests: %s",
                               ("/hooks/live-token-123/",), None)
    record.request = "<WSGIRequest: POST '/hooks/live-token-123/'>"
    line = JsonFormatter().format(record)
    assert "live-token-123" not in line
    assert json.loads(line)["msg"].startswith("Too Many Requests")


def test_masking_keeps_log_lines_valid_json():
    from config.logging import JsonFormatter

    record = logging.LogRecord("aiflow", logging.ERROR, __file__, 1,
                               'fetch "https://x.test/?token=abc123def" failed', (), None)
    record.status_code = 502
    payload = json.loads(JsonFormatter().format(record))
    assert payload["msg"] == f'fetch "https://x.test/?token={MASK}" failed' and payload["status_code"] == 502
