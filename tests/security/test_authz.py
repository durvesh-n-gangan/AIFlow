"""Step 5: cross-user isolation matrix + S4/S8/S9 regressions."""
import pytest

from execution.models import Run
from knowledge_base.models import KnowledgeBase
from pipelines.models import PipelineApiKey, Schedule, Variable, WebhookTrigger
from templates_library.models import Template
from tests.factories import CredentialFactory, linear_workflow
from usage.models import BudgetLimit

pytestmark = pytest.mark.django_db


@pytest.fixture
def alice_objects(user):
    wf = linear_workflow(user)
    run = Run.objects.create(user=user, workflow=wf, workflow_name=wf.name, status="waiting", graph=wf.graph())
    return {
        "wf": wf,
        "run": run,
        "cred": CredentialFactory(user=user),
        "kb": KnowledgeBase.objects.create(user=user, name="kb"),
        "budget": BudgetLimit.objects.create(user=user, workflow=None, monthly_limit_usd=5),
        "var": Variable.objects.create(user=user, workflow=wf, key="k", value="secret-value"),
        "tpl": Template.objects.create(user=user, name="mine", snapshot={"nodes": []}),
        "sched": Schedule.objects.create(workflow=wf, cron="* * * * *"),
        "key": PipelineApiKey.objects.create(workflow=wf, prefix="pk_xxxxxxxxx", key_hash="0" * 64),
    }


def detail_urls(o):
    wf, run = o["wf"].id, o["run"].id
    return [
        ("get", f"/api/workflows/{wf}/"), ("patch", f"/api/workflows/{wf}/"), ("delete", f"/api/workflows/{wf}/"),
        ("put", f"/api/workflows/{wf}/graph/"), ("get", f"/api/workflows/{wf}/validate/"),
        ("post", f"/api/workflows/{wf}/run/"), ("post", f"/api/workflows/{wf}/duplicate/"),
        ("get", f"/api/workflows/{wf}/export/"), ("get", f"/api/workflows/{wf}/versions/"),
        ("get", f"/api/workflows/{wf}/apikeys/"), ("delete", f"/api/workflows/{wf}/apikeys/{o['key'].id}/"),
        ("get", f"/api/workflows/{wf}/webhook/"), ("post", f"/api/workflows/{wf}/webhook/"),
        ("get", f"/api/workflows/{wf}/schedules/"), ("put", f"/api/workflows/{wf}/schedules/{o['sched'].id}/"),
        ("get", f"/api/runs/{run}/"), ("post", f"/api/runs/{run}/approve/"), ("post", f"/api/runs/{run}/cancel/"),
        ("post", f"/api/runs/{run}/rerun/"),
        ("get", f"/api/credentials/{o['cred'].id}/"), ("patch", f"/api/credentials/{o['cred'].id}/"),
        ("post", f"/api/credentials/{o['cred'].id}/test/"),
        ("get", f"/api/kb/{o['kb'].id}/"), ("get", f"/api/kb/{o['kb'].id}/documents/"),
        ("get", f"/api/kb/{o['kb'].id}/search/?q=x"),
        ("get", f"/api/budgets/{o['budget'].id}/"), ("delete", f"/api/budgets/{o['budget'].id}/"),
        ("get", f"/api/variables/{o['var'].id}/"), ("patch", f"/api/variables/{o['var'].id}/"),
        ("get", f"/api/templates/{o['tpl'].id}/"), ("patch", f"/api/templates/{o['tpl'].id}/"),
        ("post", f"/api/templates/{o['tpl'].id}/instantiate/"),
    ]


def test_other_user_gets_404_everywhere(alice_objects, other_client):
    for method, url in detail_urls(alice_objects):
        resp = getattr(other_client, method)(url, {}, format="json")
        assert resp.status_code == 404, (method, url, resp.status_code)


def test_lists_only_show_own_objects(alice_objects, other_client):
    for url in ("/api/workflows/", "/api/runs/", "/api/credentials/", "/api/kb/", "/api/budgets/",
                "/api/variables/"):
        data = other_client.get(url).json()
        assert (data["results"] if url == "/api/runs/" else data) == [], url  # runs are paginated
    names = {t["name"] for t in other_client.get("/api/templates/").json()}
    assert "mine" not in names


def test_anonymous_is_rejected(client, alice_objects):
    assert client.get("/api/workflows/").status_code in (401, 403)
    assert client.get("/").status_code == 302  # login required for pages


# ---- S8: variables ----------------------------------------------------------------------

def test_variable_cannot_be_repointed_at_foreign_workflow(alice_objects, other_client, other_user):
    mine = Variable.objects.create(user=other_user, workflow=None, key="x", value="1")
    resp = other_client.patch(f"/api/variables/{mine.id}/", {"workflow": alice_objects["wf"].id}, format="json")
    assert resp.status_code in (400, 403)
    mine.refresh_from_db()
    assert mine.workflow_id is None
    resp = other_client.post("/api/variables/", {"workflow": alice_objects["wf"].id, "key": "y", "value": "2"},
                             format="json")
    assert resp.status_code in (400, 403)


def test_duplicate_copies_only_own_variables(alice_objects, api_client, other_user):
    wf = alice_objects["wf"]
    Variable.objects.create(user=other_user, workflow=wf, key="planted", value="evil")  # legacy bad row
    resp = api_client.post(f"/api/workflows/{wf.id}/duplicate/")
    assert resp.status_code == 201
    copied = set(Variable.objects.filter(workflow_id=resp.json()["id"]).values_list("key", flat=True))
    assert copied == {"k"}


# ---- S9: templates ----------------------------------------------------------------------

def test_builtin_templates_are_immutable(api_client):
    builtin = Template.objects.create(user=None, name="Starter", is_builtin=True, snapshot={"nodes": []})
    for method in ("patch", "put", "delete"):
        resp = getattr(api_client, method)(f"/api/templates/{builtin.id}/", {"name": "pwned"}, format="json")
        assert resp.status_code == 403, method
    builtin.refresh_from_db()
    assert builtin.name == "Starter"


def test_is_builtin_and_required_providers_are_read_only(api_client, user):
    resp = api_client.post("/api/templates/", {"name": "t", "snapshot": {"nodes": [], "required_providers": ["x"]},
                                              "is_builtin": True}, format="json")
    assert resp.status_code == 201
    tpl = Template.objects.get(id=resp.json()["id"])
    assert tpl.is_builtin is False and tpl.user == user
    resp = api_client.patch(f"/api/templates/{tpl.id}/", {"is_builtin": True, "required_providers": ["y"],
                                                         "name": "renamed"}, format="json")
    assert resp.status_code == 200
    tpl.refresh_from_db()
    assert tpl.is_builtin is False and tpl.required_providers == ["x"] and tpl.name == "renamed"


# ---- S4: API keys --------------------------------------------------------------------------

def _make_key(client, wf):
    return client.post(f"/api/workflows/{wf.id}/apikeys/", {"name": "ci"}, format="json").json()["key"]


def test_api_key_query_param_is_deprecated(api_client, user):
    wf = linear_workflow(user)
    raw = _make_key(api_client, wf)
    resp = api_client.get(f"/api/run/{wf.uuid}/?api_key={raw}")
    assert resp.status_code == 200
    assert resp.headers.get("Deprecation") == "true"
    assert api_client.get(f"/api/run/{wf.uuid}/", HTTP_X_API_KEY=raw).headers.get("Deprecation") is None


def test_api_key_compare_uses_constant_time(monkeypatch, api_client, user):
    import hmac

    calls = []
    real = hmac.compare_digest
    monkeypatch.setattr("execution.views.hmac.compare_digest", lambda a, b: calls.append(1) or real(a, b))
    wf = linear_workflow(user)
    raw = _make_key(api_client, wf)
    api_client.get(f"/api/run/{wf.uuid}/", HTTP_X_API_KEY=raw)
    assert calls


def test_webhook_token_of_other_workflow_cannot_run_mine(api_client, user, other_user):
    theirs = linear_workflow(other_user)
    hook = WebhookTrigger.objects.create(workflow=theirs, token="tok-theirs")
    resp = api_client.post(f"/hooks/{hook.token}/", {"value": 1}, format="json")
    assert resp.status_code == 202
    assert Run.objects.get(id=resp.json()["run_id"]).user == other_user
