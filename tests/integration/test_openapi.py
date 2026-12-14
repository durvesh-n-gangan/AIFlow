"""Step 10: OpenAPI schema, per-pipeline documents, runs cursor pagination."""
import json
import os
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.management import call_command
from django.utils import timezone
from drf_spectacular.validation import validate_schema

from execution.models import Run
from execution.openapi import pipeline_openapi
from pipelines.models import Workflow
from tests.factories import WorkflowFactory, build_workflow, edge, linear_workflow, node, output_node

pytestmark = pytest.mark.django_db

SNAPSHOT = Path(__file__).parent / "snapshots" / "public_run_openapi.json"
FIXED_UUID = "11111111-2222-3333-4444-555555555555"


# ---- the app-wide schema ---------------------------------------------------------------------

@pytest.fixture
def schema(tmp_path):
    out = tmp_path / "schema.json"
    # --fail-on-warn also fails on errors; --validate checks the document itself
    call_command("spectacular", "--validate", "--fail-on-warn", "--format", "openapi-json", "--file", str(out))
    return json.loads(out.read_text())


def test_schema_generates_without_warnings_and_covers_every_surface(schema):
    assert schema["openapi"].startswith("3.1")
    for path in ("/api/workflows/{id}/run/", "/api/runs/", "/api/runs/{id}/approve/", "/api/kb/{id}/search/",
                 "/api/usage/summary/", "/api/settings/", "/api/blocks/", "/api/providers/",
                 "/api/run/{workflow_uuid}/", "/api/run/{workflow_uuid}/openapi.json", "/hooks/{token}/"):
        assert path in schema["paths"], path
    ids = [op["operationId"] for ops in schema["paths"].values() for op in ops.values()]
    assert len(ids) == len(set(ids))


def test_real_responses_match_the_schema(schema, api_client, client, user, credential):
    """The docs are only useful if they are true: check live replies against them."""
    import jsonschema

    from tests.factories import run_sync
    from usage.models import UsageRecord

    wf = linear_workflow(user)
    run = run_sync(user, wf, {"value": "x"})
    UsageRecord.objects.create(user=user, workflow=wf, run=run, provider="stub", model="m", prompt_tokens=3)
    kb = api_client.post("/api/kb/", {"name": "kb"}, format="json").json()
    api_client.post(f"/api/kb/{kb['id']}/documents/", {"text": "hello world", "title": "t"}, format="json")
    raw = api_client.post(f"/api/workflows/{wf.id}/apikeys/", {}, format="json").json()["key"]
    api_client.post("/api/variables/", {"key": "k", "value": "v"}, format="json")
    api_client.post("/api/budgets/", {"monthly_limit_usd": 5}, format="json")
    key = {"HTTP_X_API_KEY": raw}

    def check(resp, method, path):
        content = schema["paths"][path][method]["responses"][str(resp.status_code)]["content"]["application/json"]
        jsonschema.Draft202012Validator(
            {**content["schema"], "components": schema["components"]}).validate(resp.json())

    for path, url in {
        "/api/workflows/": "/api/workflows/", "/api/workflows/{id}/": f"/api/workflows/{wf.id}/",
        "/api/workflows/{id}/validate/": f"/api/workflows/{wf.id}/validate/",
        "/api/workflows/{id}/export/": f"/api/workflows/{wf.id}/export/",
        "/api/workflows/{id}/apikeys/": f"/api/workflows/{wf.id}/apikeys/",
        "/api/workflows/{id}/webhook/": f"/api/workflows/{wf.id}/webhook/",
        "/api/workflows/{id}/versions/": f"/api/workflows/{wf.id}/versions/",
        "/api/runs/": "/api/runs/", "/api/runs/{id}/": f"/api/runs/{run.id}/", "/api/variables/": "/api/variables/",
        "/api/credentials/": "/api/credentials/", "/api/providers/": "/api/providers/", "/api/blocks/": "/api/blocks/",
        "/api/kb/": "/api/kb/", "/api/kb/{id}/documents/": f"/api/kb/{kb['id']}/documents/",
        "/api/kb/{id}/search/": f"/api/kb/{kb['id']}/search/?q=hello", "/api/budgets/": "/api/budgets/",
        "/api/usage/summary/": "/api/usage/summary/", "/api/settings/": "/api/settings/",
        "/api/templates/": "/api/templates/",
    }.items():
        resp = api_client.get(url)
        assert resp.status_code == 200, url
        check(resp, "get", path)
    check(api_client.post(f"/api/workflows/{wf.id}/run/", {"inputs": {"value": "x"}}, format="json"),
          "post", "/api/workflows/{id}/run/")
    check(api_client.post(f"/api/runs/{run.id}/cancel/"), "post", "/api/runs/{id}/cancel/")  # 400 Error
    check(api_client.post("/api/budgets/", {"monthly_limit_usd": -1}, format="json"), "post", "/api/budgets/")
    check(api_client.get("/api/runs/999999/"), "get", "/api/runs/{id}/")
    check(api_client.get("/api/runs/?workflow=abc"), "get", "/api/runs/")  # 400 FieldErrors
    check(api_client.get("/api/runs/?cursor=garbage"), "get", "/api/runs/")  # 404 Error

    public = f"/api/run/{wf.uuid}/"
    check(client.get(public, **key), "get", "/api/run/{workflow_uuid}/")
    for query, body, expected in (("", "{}", 202), ("?sync=1", '{"value": "x"}', 200), ("", "[]", 400)):
        resp = client.post(public + query, body, content_type="application/json", **key)
        assert resp.status_code == expected
        check(resp, "post", "/api/run/{workflow_uuid}/")


def test_schema_documents_the_error_envelope(schema):
    assert schema["components"]["schemas"]["Error"]["required"] == ["detail"]
    assert "Errors" in schema["info"]["description"]
    responses = schema["paths"]["/api/runs/{id}/cancel/"]["post"]["responses"]
    assert responses["400"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Error"}


def test_public_endpoints_use_the_api_key_not_the_session(schema):
    assert schema["paths"]["/api/run/{workflow_uuid}/"]["post"]["security"] == [{"PipelineApiKey": []}]
    assert schema["paths"]["/hooks/{token}/"]["post"]["security"] == []  # the URL token is the secret
    scheme = schema["components"]["securitySchemes"]["PipelineApiKey"]
    assert (scheme["type"], scheme["in"], scheme["name"]) == ("apiKey", "header", "X-API-Key")


def test_schema_and_docs_need_a_login(client, api_client, user):
    assert client.get("/api/schema/").status_code == 403
    assert client.get("/api/docs/").url.startswith("/login/")
    assert api_client.get("/api/schema/").status_code == 200
    client.force_login(user)
    page = client.get("/api/docs/")
    assert page.status_code == 200
    body = page.content.decode()
    assert "/static/drf_spectacular_sidecar/" in body and "cdn." not in body and "unpkg" not in body


# ---- per-pipeline document -------------------------------------------------------------------

def _contract_workflow(user):
    fields = [
        {"key": "question", "type": "text", "label": "Question", "required": True, "default": ""},
        {"key": "tone", "type": "text", "label": "Tone", "required": True, "default": "formal"},
        {"key": "limit", "type": "number", "label": "Limit", "required": False, "default": "5"},
        {"key": "strict", "type": "boolean", "label": "Strict", "required": False, "default": "false"},
        {"key": "tags", "type": "list", "label": "Tags", "required": False},
        {"key": "extra", "type": "json", "label": "Extra", "required": False},
        {"key": "doc", "type": "file", "label": "Document", "required": False},
    ]
    wf = build_workflow(user, [node("in", "input", fields=fields), output_node("out", "answer"),
                               output_node("out2", "sources")],
                        [edge("in", "question", "out", "value"), edge("in", "tags", "out2", "value")],
                        name="RAG Q&A")
    Workflow.objects.filter(pk=wf.pk).update(uuid=FIXED_UUID)
    wf.refresh_from_db()
    return wf


def test_pipeline_document_matches_the_snapshot(user):
    """The public contract. If a change here is intended, regenerate with
    UPDATE_SNAPSHOTS=1 and review the diff: API callers depend on it."""
    doc = pipeline_openapi(_contract_workflow(user), "https://aiflow.example.test")
    validate_schema(doc)
    if os.environ.get("UPDATE_SNAPSHOTS") == "1":
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    assert doc == json.loads(SNAPSHOT.read_text())


def test_pipeline_document_describes_the_runtime_contract(user):
    doc = pipeline_openapi(_contract_workflow(user), "https://aiflow.example.test")
    inputs = doc["components"]["schemas"]["Inputs"]
    assert inputs["required"] == ["question"]  # a default satisfies a required field at run time
    assert inputs["properties"]["limit"]["type"] == "number" and inputs["properties"]["limit"]["default"] == 5
    assert inputs["properties"]["strict"]["default"] is False
    assert set(doc["components"]["schemas"]["Outputs"]["properties"]) == {"answer", "sources"}
    post = doc["paths"][f"/api/run/{FIXED_UUID}/"]["post"]
    assert set(post["responses"]) == {"200", "202", "207", "400", "401", "403", "404", "429"}


def test_required_input_agrees_with_what_the_engine_accepts(client, api_client, user):
    wf = _contract_workflow(user)
    raw = api_client.post(f"/api/workflows/{wf.id}/apikeys/", {}, format="json").json()["key"]

    def run(body):
        return client.post(f"/api/run/{wf.uuid}/?sync=1", json.dumps(body), content_type="application/json",
                           HTTP_X_API_KEY=raw)

    assert run({"question": "q", "tags": ["a"]}).json()["status"] == "succeeded"  # only the required one
    assert run({"tags": ["a"]}).json()["status"] == "failed"


def test_pipeline_with_odd_inputs_still_yields_a_valid_document(user):
    doc = pipeline_openapi(WorkflowFactory(user=user), "http://testserver")
    validate_schema(doc)
    assert "required" not in doc["components"]["schemas"]["Inputs"]
    fields = [{"key": "n", "type": "number", "default": "not a number"}, {"key": "j", "type": "json", "default": "{"},
              {"key": "u", "type": "mystery", "required": True}, {"key": "n", "type": "text", "required": True}]
    odd = pipeline_openapi(build_workflow(user, [node("in", "input", fields=fields)], []), "http://testserver")
    validate_schema(odd)
    props = odd["components"]["schemas"]["Inputs"]["properties"]
    assert "default" not in props["j"] and set(props) == {"n", "j", "u"}


def test_pipeline_document_endpoint_uses_the_pipeline_key(client, api_client, user):
    wf = linear_workflow(user)
    raw = api_client.post(f"/api/workflows/{wf.id}/apikeys/", {}, format="json").json()["key"]
    url = f"/api/run/{wf.uuid}/openapi.json"
    assert client.get(url).status_code == 401
    assert client.get(url, HTTP_X_API_KEY=raw[:-1] + "x").status_code == 403
    assert client.post(url, HTTP_X_API_KEY=raw).status_code == 405
    doc = client.get(url, HTTP_X_API_KEY=raw).json()
    assert doc["servers"] == [{"url": "http://testserver"}] and f"/api/run/{wf.uuid}/" in doc["paths"]


# ---- cursor pagination -----------------------------------------------------------------------

def _runs(user, n, **kw):
    return [Run.objects.create(user=user, workflow_name=f"w{i}", graph={}, status="succeeded", **kw) for i in range(n)]


def _walk(api_client, url, between=None):
    seen = []
    while url:
        page = api_client.get(url).json()
        seen += [r["id"] for r in page["results"]]
        url = page["next"]
        if between:
            between()
    return seen


def test_runs_are_cursor_paginated(api_client, user):
    newest_first = [r.id for r in _runs(user, 7)][::-1]
    first = api_client.get("/api/runs/?page_size=3").json()
    assert set(first) == {"next", "previous", "results"}
    assert [r["id"] for r in first["results"]] == newest_first[:3] and first["previous"] is None
    second = api_client.get(first["next"]).json()
    assert [r["id"] for r in api_client.get(second["previous"]).json()["results"]] == newest_first[:3]
    assert _walk(api_client, "/api/runs/?page_size=3") == newest_first


def test_cursor_is_stable_under_ties_and_new_runs(api_client, user):
    ids = [r.id for r in _runs(user, 9)]
    Run.objects.filter(id__in=ids).update(created_at=timezone.now() - timedelta(hours=1))  # every row ties
    seen = _walk(api_client, "/api/runs/?page_size=2", between=lambda: _runs(user, 1))
    assert seen == ids[::-1]  # no repeats, no gaps, and later arrivals never shift a page


def test_runs_page_size_is_capped_and_filters_survive_paging(api_client, user, other_user):
    wf = linear_workflow(user)
    Run.objects.bulk_create(Run(user=user, workflow_name="x", graph={}, status="failed") for _ in range(205))
    _runs(user, 4, workflow=wf)
    _runs(other_user, 3)
    assert len(api_client.get("/api/runs/").json()["results"]) == 50
    assert len(api_client.get("/api/runs/?page_size=100000").json()["results"]) == 200
    page = api_client.get(f"/api/runs/?workflow={wf.id}&page_size=3").json()
    assert len(page["results"]) == 3 and f"workflow={wf.id}" in page["next"]
    assert len(_walk(api_client, f"/api/runs/?workflow={wf.id}&page_size=3")) == 4
    assert len(_walk(api_client, "/api/runs/?page_size=200")) == 209  # never another user's runs


def test_bad_query_parameters_are_client_errors(api_client):
    for url in ("/api/runs/?workflow=abc", "/api/variables/?workflow=abc"):
        resp = api_client.get(url)
        assert resp.status_code == 400 and "workflow" in resp.json(), url
    assert api_client.get("/api/runs/?cursor=garbage").status_code == 404  # DRF's reply to an invalid cursor
