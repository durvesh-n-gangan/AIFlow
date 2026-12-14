"""Step 5: API contracts for every session-API row of the blueprint (§4.1)."""
import json

import pytest
import responses
from django.core.files.uploadedfile import SimpleUploadedFile

from execution.models import Run
from pipelines.models import PipelineApiKey, Variable, WorkflowVersion
from templates_library.models import Template
from tests.factories import CredentialFactory, build_workflow, edge, input_node, linear_workflow, node, output_node

pytestmark = pytest.mark.django_db


# ---- workflows ---------------------------------------------------------------------------

def test_workflow_crud_and_archive_filter(api_client):
    resp = api_client.post("/api/workflows/", {"name": "w", "description": "d"}, format="json")
    assert resp.status_code == 201 and resp.json()["uuid"]
    wid = resp.json()["id"]
    assert api_client.patch(f"/api/workflows/{wid}/", {"is_archived": True}, format="json").status_code == 200
    assert api_client.get("/api/workflows/").json() == []
    assert [w["id"] for w in api_client.get("/api/workflows/?archived=1").json()] == [wid]
    detail = api_client.get(f"/api/workflows/{wid}/").json()
    assert detail["graph"] == {"nodes": [], "edges": []}
    assert api_client.delete(f"/api/workflows/{wid}/").status_code == 204


def test_graph_save_versions_and_restore(api_client, user):
    wf = linear_workflow(user)
    graph = wf.graph()
    for i in range(27):
        resp = api_client.put(f"/api/workflows/{wf.id}/graph/", {**graph, "name": f"v{i}"}, format="json")
        assert resp.status_code == 200
    versions = api_client.get(f"/api/workflows/{wf.id}/versions/").json()
    assert len(versions) == 25 and versions[0]["number"] == 27
    assert WorkflowVersion.objects.filter(workflow=wf).count() == 25
    resp = api_client.post(f"/api/workflows/{wf.id}/versions/5/restore/")
    assert resp.status_code == 200 and resp.json()["name"] == "v4"
    assert api_client.post(f"/api/workflows/{wf.id}/versions/1/restore/").status_code == 404


def test_validate_reports_codes(api_client, user, credential):
    empty = build_workflow(user, [], [])
    assert api_client.get(f"/api/workflows/{empty.id}/validate/").json()["errors"][0]["code"] == "empty"
    wf = build_workflow(user, [
        node("a", "prompt_template", template="x"), node("b", "prompt_template", template="y"),
        node("u", "mystery"), node("l", "llm"), node("l2", "llm", credential=99999),
    ], [edge("a", "text", "b", "value"), edge("b", "text", "a", "value"), edge("a", "text", "ghost", "x")])
    result = api_client.get(f"/api/workflows/{wf.id}/validate/").json()
    codes = sorted(e["code"] for e in result["errors"])
    assert codes == ["cycle", "missing_credential", "missing_credential", "unknown_block"]
    assert {w["code"] for w in result["warnings"]} == {"dangling_edge", "no_output"}


def test_run_endpoint(api_client, user):
    wf = linear_workflow(user)
    resp = api_client.post(f"/api/workflows/{wf.id}/run/", {"inputs": {"value": 1}, "mode": "weird"}, format="json")
    assert resp.status_code == 201
    run = Run.objects.get(id=resp.json()["run_id"])
    assert run.mode == "manual" and resp.json()["status"] == "succeeded"
    bad = build_workflow(user, [], [])
    resp = api_client.post(f"/api/workflows/{bad.id}/run/", {}, format="json")
    assert resp.status_code == 400 and resp.json()["validation"]["errors"]


def test_export_strips_credentials_and_import_round_trips(api_client, user):
    cred = CredentialFactory(user=user)
    wf = build_workflow(user, [input_node(), node("llm", "llm", credential=cred.id, model="m"), output_node()],
                        [edge("in", "value", "llm", "prompt"), edge("llm", "text", "out", "value")])
    exported = api_client.get(f"/api/workflows/{wf.id}/export/").json()
    assert exported["format"] == "aiflow.workflow/1" and exported["required_providers"] == ["stub"]
    llm = next(n for n in exported["nodes"] if n["uid"] == "llm")
    assert llm["config"]["credential"] is None
    resp = api_client.post("/api/workflows/import/", {"payload": json.dumps(exported), "name": "imp"}, format="json")
    assert resp.status_code == 201 and resp.json()["name"] == "imp"
    assert api_client.post("/api/workflows/import/", {"payload": "{bad"}, format="json").status_code == 400
    assert api_client.post("/api/workflows/import/", {"payload": {"x": 1}}, format="json").status_code == 400


def test_duplicate_keeps_graph(api_client, user):
    wf = linear_workflow(user)
    Variable.objects.create(user=user, workflow=wf, key="k", value="v")
    resp = api_client.post(f"/api/workflows/{wf.id}/duplicate/")
    assert resp.status_code == 201 and resp.json()["name"].endswith("(copy)")
    assert resp.json()["node_count"] == 2


def test_api_keys_webhook_and_schedules(api_client, user):
    wf = linear_workflow(user)
    created = api_client.post(f"/api/workflows/{wf.id}/apikeys/", {"name": "k1"}, format="json").json()
    assert created["key"].startswith("pk_") and created["prefix"] == created["key"][:12]
    listed = api_client.get(f"/api/workflows/{wf.id}/apikeys/").json()
    assert "key" not in listed[0]
    stored = PipelineApiKey.objects.get(id=created["id"])
    assert created["key"] not in stored.key_hash
    assert api_client.delete(f"/api/workflows/{wf.id}/apikeys/{created['id']}/").status_code == 204

    assert api_client.get(f"/api/workflows/{wf.id}/webhook/").json() == {"enabled": False, "token": None}
    hook = api_client.post(f"/api/workflows/{wf.id}/webhook/", {}, format="json").json()
    assert hook["enabled"] and hook["url"] == f"/hooks/{hook['token']}/"
    rotated = api_client.post(f"/api/workflows/{wf.id}/webhook/", {"rotate": True, "enabled": False},
                              format="json").json()
    assert rotated["token"] != hook["token"] and rotated["enabled"] is False
    assert api_client.delete(f"/api/workflows/{wf.id}/webhook/").status_code == 204

    assert api_client.post(f"/api/workflows/{wf.id}/schedules/", {"cron": "bad"}, format="json").status_code == 400
    sched = api_client.post(f"/api/workflows/{wf.id}/schedules/", {"name": "s", "cron": " */5 * * * * ",
                                                                   "inputs": {"value": 1}}, format="json").json()
    assert sched["cron"] == "*/5 * * * *"
    upd = api_client.put(f"/api/workflows/{wf.id}/schedules/{sched['id']}/", {"enabled": False}, format="json")
    assert upd.json()["enabled"] is False
    assert len(api_client.get(f"/api/workflows/{wf.id}/schedules/").json()) == 1
    assert api_client.delete(f"/api/workflows/{wf.id}/schedules/{sched['id']}/").status_code == 204


def test_variables_filters(api_client, user):
    wf = linear_workflow(user)
    api_client.post("/api/variables/", {"key": "g", "value": "1"}, format="json")
    api_client.post("/api/variables/", {"key": "w", "value": "2", "workflow": wf.id}, format="json")
    assert api_client.post("/api/variables/", {"key": "bad key!", "value": "x"}, format="json").status_code == 400
    assert {v["key"] for v in api_client.get("/api/variables/?workflow=global").json()} == {"g"}
    assert {v["key"] for v in api_client.get(f"/api/variables/?workflow={wf.id}").json()} == {"g", "w"}


# ---- runs ----------------------------------------------------------------------------------

def _waiting_run(user):
    wf = build_workflow(user, [input_node(), node("a", "approval"), output_node()],
                        [edge("in", "value", "a", "value"), edge("a", "approved", "out", "value")])
    from tests.factories import run_sync

    return run_sync(user, wf, {"value": "v"})


def test_runs_list_detail_and_controls(api_client, user):
    run = _waiting_run(user)
    assert [r["id"] for r in api_client.get("/api/runs/?status=waiting").json()["results"]] == [run.id]
    assert api_client.get(f"/api/runs/?workflow={run.workflow_id}").json()["results"][0]["status"] == "waiting"
    detail = api_client.get(f"/api/runs/{run.id}/").json()
    assert {s["node_uid"] for s in detail["steps"]} == {"in", "a"}
    assert api_client.post(f"/api/runs/{run.id}/approve/", {"decision": "maybe"}, format="json").status_code == 400
    resp = api_client.post(f"/api/runs/{run.id}/approve/", {"decision": "approve", "value": "edited"}, format="json")
    assert resp.json()["status"] == "succeeded" and resp.json()["outputs"] == {"result": "edited"}
    assert api_client.post(f"/api/runs/{run.id}/approve/", {"decision": "approve"}, format="json").status_code == 400
    assert api_client.post(f"/api/runs/{run.id}/cancel/").status_code == 400  # already finished
    rerun = api_client.post(f"/api/runs/{run.id}/rerun/")
    assert rerun.status_code == 201 and rerun.json()["status"] == "waiting"


def test_reject_routes_to_rejected_port(api_client, user):
    wf = build_workflow(user, [input_node(), node("a", "approval"), output_node("ok", "ok"), output_node("no", "no")],
                        [edge("in", "value", "a", "value"), edge("a", "approved", "ok", "value"),
                         edge("a", "rejected", "no", "value")])
    from tests.factories import run_sync

    run = run_sync(user, wf, {"value": "v"})
    resp = api_client.post(f"/api/runs/{run.id}/approve/", {"decision": "reject"}, format="json")
    assert resp.json()["status"] == "succeeded" and resp.json()["outputs"] == {"no": "v"}


def test_upload_run_file(api_client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    resp = api_client.post("/api/runs/upload/", {"file": SimpleUploadedFile("a/b.txt", b"hi")}, format="multipart")
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "b.txt" or data["name"].endswith("b.txt")
    assert api_client.post("/api/runs/upload/", {}, format="multipart").status_code == 400


# ---- public API mode ---------------------------------------------------------------------------

@pytest.fixture
def keyed(api_client, user):
    wf = linear_workflow(user)
    raw = api_client.post(f"/api/workflows/{wf.id}/apikeys/", {}, format="json").json()["key"]
    return wf, raw


def test_public_run_auth_matrix(client, keyed):
    wf, raw = keyed
    import uuid

    assert client.get(f"/api/run/{uuid.uuid4()}/", HTTP_X_API_KEY=raw).status_code == 404
    assert client.get(f"/api/run/{wf.uuid}/").status_code == 401
    assert client.get(f"/api/run/{wf.uuid}/", HTTP_X_API_KEY=raw[:-1] + "x").status_code == 403
    schema = client.get(f"/api/run/{wf.uuid}/", HTTP_X_API_KEY=raw).json()
    assert schema["inputs"][0]["key"] == "value" and schema["outputs"] == ["result"]
    assert PipelineApiKey.objects.get(workflow=wf).last_used is not None


def test_public_run_post_variants(client, keyed, user):
    wf, raw = keyed
    post = lambda body, q="": client.post(f"/api/run/{wf.uuid}/{q}", body, content_type="application/json",  # noqa: E731
                                          HTTP_X_API_KEY=raw)
    assert post("[1, 2]").status_code == 400
    assert post("{bad").status_code == 400
    resp = post(json.dumps({"value": "hi"}))
    assert resp.status_code == 202 and resp.json()["status"] == "succeeded"  # eager: refreshed, not stale
    sync = post(json.dumps({"value": "hi"}), "?sync=1")
    assert sync.status_code == 200 and sync.json()["outputs"] == {"result": "hi"}
    assert set(sync.json()["usage"]) == {"prompt_tokens", "completion_tokens", "cost"}


def test_public_run_sync_failure_is_207_and_validation_400(client, user, api_client):
    wf = build_workflow(user, [input_node(), node("c", "code", code="result = 1/0"), output_node()],
                        [edge("in", "value", "c", "value"), edge("c", "value", "out", "value")])
    raw = api_client.post(f"/api/workflows/{wf.id}/apikeys/", {}, format="json").json()["key"]
    resp = client.post(f"/api/run/{wf.uuid}/?sync=1", "{}", content_type="application/json", HTTP_X_API_KEY=raw)
    assert resp.status_code == 207 and resp.json()["status"] == "failed"
    broken = build_workflow(user, [node("u", "mystery")], [])
    raw2 = api_client.post(f"/api/workflows/{broken.id}/apikeys/", {}, format="json").json()["key"]
    resp = client.post(f"/api/run/{broken.uuid}/", "{}", content_type="application/json", HTTP_X_API_KEY=raw2)
    assert resp.status_code == 400 and resp.json()["validation"]["errors"]
    assert not Run.objects.filter(workflow=broken).exists()


# ---- webhooks ------------------------------------------------------------------------------------

def test_webhook_payload_shapes(client, user, api_client):
    wf = linear_workflow(user)
    token = api_client.post(f"/api/workflows/{wf.id}/webhook/", {}, format="json").json()["token"]
    url = f"/hooks/{token}/"
    resp = client.post(url, json.dumps({"value": "obj"}), content_type="application/json")
    assert resp.status_code == 202 and resp.json()["status"] == "succeeded"
    assert Run.objects.get(id=resp.json()["run_id"]).outputs == {"result": "obj"}
    resp = client.post(url, json.dumps("scalar"), content_type="application/json")
    assert Run.objects.get(id=resp.json()["run_id"]).inputs == {"value": "scalar"}
    resp = client.post(url, {"value": "form"})
    assert Run.objects.get(id=resp.json()["run_id"]).inputs == {"value": "form"}
    assert client.post(url, "{bad", content_type="application/json").status_code == 400
    assert client.post("/hooks/nope/", "{}", content_type="application/json").status_code == 404
    api_client.post(f"/api/workflows/{wf.id}/webhook/", {"enabled": False}, format="json")
    assert client.post(url, "{}", content_type="application/json").status_code == 404


def test_webhook_validation_error(client, user, api_client):
    wf = build_workflow(user, [node("u", "mystery")], [])
    token = api_client.post(f"/api/workflows/{wf.id}/webhook/", {}, format="json").json()["token"]
    resp = client.post(f"/hooks/{token}/", "{}", content_type="application/json")
    assert resp.status_code == 400 and not Run.objects.filter(workflow=wf).exists()


# ---- knowledge base, usage, budgets, templates, settings, palette --------------------------------

@responses.activate
def test_kb_endpoints(api_client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    kb = api_client.post("/api/kb/", {"name": "notes", "chunk_size": 200}, format="json").json()
    assert api_client.post("/api/kb/", {"name": "x", "embedder": "api"}, format="json").status_code == 400
    base = f"/api/kb/{kb['id']}"
    text = api_client.post(f"{base}/documents/", {"title": "t", "text": "Cats purr. Dogs bark."}, format="json")
    assert text.status_code == 201 and text.json()["status"] == "pending"  # serialized before eager ingest
    responses.add(responses.GET, "https://docs.example.test/page", body="<html><p>Birds sing</p></html>",
                  content_type="text/html")
    assert api_client.post(f"{base}/documents/", {"url": "https://docs.example.test/page"},
                           format="json").status_code == 201
    upload = SimpleUploadedFile("n.md", b"# Fish swim\n\nin water")
    assert api_client.post(f"{base}/documents/", {"file": upload}, format="multipart").status_code == 201
    assert api_client.post(f"{base}/documents/", {}, format="json").status_code == 400
    docs = api_client.get(f"{base}/documents/").json()
    assert len(docs) == 3 and all(d["status"] == "ready" for d in docs), docs
    hits = api_client.get(f"{base}/search/?q=cats purr&top_k=1").json()["results"]
    assert "Cats purr" in hits[0]["text"]
    assert api_client.get(f"{base}/search/").status_code == 400
    assert api_client.get(f"{base}/search/?q=x&top_k=bad").status_code == 200
    doc_id = docs[0]["id"]
    assert api_client.post(f"{base}/documents/{doc_id}/reindex/").json()["id"] == doc_id
    assert api_client.post(f"{base}/documents/99999/reindex/").status_code == 404
    assert api_client.delete(f"{base}/documents/{doc_id}/").status_code == 204
    assert api_client.delete(f"{base}/documents/{doc_id}/").status_code == 404
    assert api_client.get(f"{base}/").json()["document_count"] == 2


def test_usage_summary_and_budgets(api_client, user):
    from usage.models import UsageRecord

    wf = linear_workflow(user)
    UsageRecord.objects.create(user=user, workflow=wf, provider="stub", model="m", prompt_tokens=10,
                               completion_tokens=5, cost=0.5)
    summary = api_client.get("/api/usage/summary/?days=bad").json()
    assert summary["days"] == 30 and summary["totals"]["cost"] == 0.5 and summary["by_provider"][0]["label"] == "stub"
    assert summary["by_day"][0]["day"]
    assert api_client.post("/api/budgets/", {"monthly_limit_usd": 0}, format="json").status_code == 400
    b = api_client.post("/api/budgets/", {"monthly_limit_usd": 10, "workflow": wf.id}, format="json").json()
    assert b["current_spend"] == 0.5 and b["workflow_name"] == wf.name


def test_budget_on_foreign_workflow_rejected(api_client, other_user):
    theirs = linear_workflow(other_user)
    resp = api_client.post("/api/budgets/", {"monthly_limit_usd": 1, "workflow": theirs.id}, format="json")
    assert resp.status_code == 400


def test_templates_publish_instantiate_delete(api_client, user):
    wf = linear_workflow(user)
    assert api_client.post("/api/templates/", {"workflow_id": 99999}, format="json").status_code == 404
    assert api_client.post("/api/templates/", {"snapshot": "x"}, format="json").status_code == 400
    tpl = api_client.post("/api/templates/", {"workflow_id": wf.id, "category": "C"}, format="json").json()
    assert tpl["mine"] is True and tpl["name"] == wf.name
    inst = api_client.post(f"/api/templates/{tpl['id']}/instantiate/", {"name": "copy"}, format="json")
    assert inst.status_code == 201 and inst.json()["name"] == "copy"
    builtin = Template.objects.create(user=None, name="B", is_builtin=True, snapshot={"nodes": []})
    assert api_client.delete(f"/api/templates/{builtin.id}/").status_code == 403
    assert api_client.delete(f"/api/templates/{tpl['id']}/").status_code == 204


def test_seed_templates_command_installs_builtins(api_client):
    from django.core.management import call_command

    call_command("seed_templates", verbosity=0)
    call_command("seed_templates", verbosity=0)  # idempotent
    builtins = [t for t in api_client.get("/api/templates/").json() if t["is_builtin"]]
    assert len(builtins) == 4


def test_settings_api_merges_known_keys(api_client):
    resp = api_client.put("/api/settings/", {"default_chat_model": "m", "junk": 1}, format="json")
    assert resp.json()["default_chat_model"] == "m" and "junk" not in resp.json()
    assert api_client.get("/api/settings/").json()["default_chat_model"] == "m"


def test_blocks_palette(api_client):
    spec = api_client.get("/api/blocks/").json()
    names = [c["name"] for c in spec["categories"]]
    assert names[0] == "Input / Output" and "text" in spec["port_types"]


# ---- pages ---------------------------------------------------------------------------------------

def test_pages_render_for_owner_and_404_for_others(client, user, other_user):
    wf = linear_workflow(user)
    client.force_login(user)
    for url in ("/", f"/pipelines/{wf.uuid}/edit/", f"/pipelines/{wf.uuid}/run/", "/runs/", "/runs/1/",
                "/credentials/", "/knowledge/", "/knowledge/1/", "/templates/", "/usage/", "/settings/"):
        assert client.get(url).status_code == 200, url
    client.force_login(other_user)
    assert client.get(f"/pipelines/{wf.uuid}/edit/").status_code == 404


@pytest.mark.parametrize("password", ["password123", "carolcarol1"])
def test_signup_rejects_guessable_passwords(client, password):
    resp = client.post("/signup/", {"username": "carolcarol", "password1": password, "password2": password})
    assert resp.status_code == 200 and resp.context["form"].errors


def test_signup_flow(client, settings):
    settings.AIFLOW = {**settings.AIFLOW, "ALLOW_SIGNUP": True}
    assert client.get("/signup/").status_code == 200
    resp = client.post("/signup/", {"username": "carol", "password1": "a-long-pass-123",
                                    "password2": "a-long-pass-123"})
    assert resp.status_code == 302
    assert client.get("/signup/").status_code == 302  # already logged in
