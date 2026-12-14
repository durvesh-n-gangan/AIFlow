"""Harness for the browser journeys: the web server and the worker run as separate
processes with DEBUG=false, and model calls go to a local OpenAI-compatible stub.

The tests never touch the ORM; they see the app the way a user does.
"""
import itertools
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "journey-pass-4821"
_numbers = itertools.count(1)


# ---- the model provider ----------------------------------------------------------------------------

class _StubHandler(BaseHTTPRequestHandler):
    """Echoes the last message. Every call reports 100k + 10k tokens, so a
    gpt-4.1 call has a price ($0.28) that a small budget can notice."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        reply = json.dumps({
            "model": body["model"],
            "choices": [{"message": {"role": "assistant", "content": f"echo: {body['messages'][-1]['content']}"}}],
            "usage": {"prompt_tokens": 100_000, "completion_tokens": 10_000},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def provider():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    server.calls = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(base_url=f"http://127.0.0.1:{server.server_port}/v1", calls=server.calls)
    server.shutdown()


# ---- the app ---------------------------------------------------------------------------------------

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until_up(url, process, log):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        try:
            with urllib.request.urlopen(f"{url}/healthz", timeout=2):
                return
        except (urllib.error.URLError, OSError):
            time.sleep(0.2)
    raise RuntimeError(f"The web server did not start:\n{log.read_text()[-3000:]}")


@pytest.fixture(scope="session")
def base_url(tmp_path_factory, request):
    """Start the app; pytest-playwright opens relative URLs against this address."""
    folder = tmp_path_factory.mktemp("aiflow")
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    env = {
        "PATH": os.environ.get("PATH", ""), "PYTHONUNBUFFERED": "1",
        "DJANGO_SETTINGS_MODULE": "tests.e2e.settings", "AIFLOW_E2E_DIR": str(folder), "AIFLOW_SKIP_DOTENV": "1",
        "DEBUG": "false", "TASKS_EAGER": "false", "ALLOWED_HOSTS": "127.0.0.1",
        "COOKIES_SECURE": "false",  # plain HTTP on this machine
        "ALLOW_SIGNUP": "true",
        "ALLOW_PRIVATE_NETWORK": "true",  # the stub provider is local
        "SECRET_KEY": "e2e-only-0123456789abcdefghijklmnopqrstuvwxyz0123456789",
        "CREDENTIAL_ENCRYPTION_KEY": "e2e-only-encryption-key",
    }

    def manage(*args):
        return [sys.executable, "manage.py", *args]

    for command in ("migrate", "seed_templates"):
        subprocess.run(manage(command, "-v", "0"), cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL)

    logs = {"web": folder / "web.log", "worker": folder / "worker.log"}
    # --insecure: serve static files although DEBUG=false (nginx or whitenoise do it in production)
    commands = {"web": manage("runserver", "--noreload", "--insecure", f"127.0.0.1:{port}"),
                "worker": manage("run_huey")}
    processes = {}
    try:
        for name, command in commands.items():
            with logs[name].open("w") as log:
                processes[name] = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        _wait_until_up(url, processes["web"], logs["web"])
        yield url
    finally:
        for process in processes.values():
            process.terminate()
        for process in processes.values():
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        if request.session.testsfailed:
            for name, log in logs.items():
                print(f"\n---- {name} log (end) ----\n{log.read_text()[-4000:]}")


# ---- the browser -----------------------------------------------------------------------------------

@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {**browser_context_args, "viewport": {"width": 1500, "height": 950}}


@pytest.fixture(autouse=True)
def no_script_errors(page):
    """A journey fails if a page threw, or the content policy blocked something."""
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("console", lambda message: problems.append(message.text)
            if "Content Security Policy" in message.text else None)
    yield
    assert problems == []


@pytest.fixture
def account(page):
    """A new user, signed in. One per journey, so an account-wide budget or a
    login limit in one journey can't affect another."""
    name = f"traveller{next(_numbers)}"
    page.goto("/signup/")
    page.get_by_label("Username").fill(name)
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_label("Password (again)").fill(PASSWORD)
    page.get_by_role("button", name="Create account").click()
    page.get_by_role("heading", name="Pipelines").wait_for()
    page.wait_for_load_state()  # the heading shows before the scripts below it have run
    return SimpleNamespace(name=name, password=PASSWORD)


@pytest.fixture
def api(page, account):
    """Set-up shortcut: call the JSON API as the signed-in user."""
    def call(path, method="GET", json=None):
        return page.evaluate("([path, opts]) => AF.api(path, opts)",
                             [path, {"method": method, **({} if json is None else {"json": json})}])
    return call


@pytest.fixture
def credential(api, provider):
    return api("/api/credentials/", "POST", {
        "name": "local stub", "provider": "openai_compatible", "secret": "sk-e2e-only",
        "config": {"base_url": provider.base_url}})


@pytest.fixture
def pipeline(api):
    """Create a saved pipeline from ``tests.factories`` nodes and edges."""
    def create(name, nodes, edges):
        wf = api("/api/workflows/", "POST", {"name": name})
        api(f"/api/workflows/{wf['id']}/graph/", "PUT", {"nodes": nodes, "edges": edges})
        return wf
    return create
