"""Step 7: usage accounting, budget gates and the knowledge base."""
from datetime import datetime, timezone

import numpy as np
import pytest
import responses
from freezegun import freeze_time

from execution.models import Run
from knowledge_base import ingest
from knowledge_base.extractors import extract_text
from knowledge_base.models import Chunk, Document, KnowledgeBase
from tests.factories import CredentialFactory, build_workflow, edge, input_node, node, output_node, run_sync
from usage import pricing, services
from usage.models import BudgetLimit, UsageRecord

pytestmark = pytest.mark.django_db


# ---- pricing / spend ---------------------------------------------------------------------

def test_pricing_longest_prefix_and_unknown():
    assert pricing.estimate("GPT-4o-mini-2024-07-18", 1_000_000, 0) == pytest.approx(0.15)
    assert pricing.estimate("gpt-4o", 0, 1_000_000) == pytest.approx(10.0)
    assert pricing.estimate("totally-unknown", 10, 10) is None
    assert pricing.estimate("", 10, 10) is None


def _record(user, cost, when, workflow=None, model="gpt-4o"):
    rec = UsageRecord.objects.create(user=user, workflow=workflow, provider="x", model=model, cost=cost)
    UsageRecord.objects.filter(pk=rec.pk).update(created_at=when)
    return rec


def test_month_spend_boundaries(user):
    _record(user, 1.0, datetime(2026, 1, 31, 23, 59, 59, tzinfo=timezone.utc))
    _record(user, 2.0, datetime(2026, 2, 1, 0, 0, 0, tzinfo=timezone.utc))
    _record(user, 4.0, datetime(2026, 3, 1, 0, 0, 0, tzinfo=timezone.utc))
    with freeze_time("2026-02-15T12:00:00Z"):
        assert services.month_spend(user) == 2.0
    with freeze_time("2026-01-31T23:59:59Z"):
        assert services.month_spend(user) == 1.0


def test_month_spend_is_a_range_query(user, django_assert_num_queries):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as ctx:
        services.month_spend(user)
    sql = ctx.captured_queries[0]["sql"].lower()
    assert "django_datetime_extract" not in sql and "strftime" not in sql
    assert ">=" in sql and "<" in sql


def test_record_usage_returns_cost(user):
    assert services.record_usage(user, None, None, None, "openai", "gpt-4o", "n",
                                 {"prompt_tokens": 1_000_000, "completion_tokens": 0}) == pytest.approx(2.5)
    assert services.record_usage(user, None, None, None, "x", "unknown", "n", {}) is None


# ---- budget gates ------------------------------------------------------------------------------

def llm_graph(user, cred):
    return build_workflow(user, [input_node(), node("llm", "llm", credential=cred.id, model="gpt-4o"), output_node()],
                          [edge("in", "value", "llm", "prompt"), edge("llm", "text", "out", "value")])


def test_account_and_workflow_limits_both_gate(user):
    cred = CredentialFactory(user=user)
    wf, other = llm_graph(user, cred), llm_graph(user, cred)
    BudgetLimit.objects.create(user=user, workflow=wf, monthly_limit_usd=1)
    _record(user, 5.0, datetime.now(timezone.utc), workflow=wf)
    assert run_sync(user, wf, {"value": "x"}).status == "waiting"
    assert run_sync(user, other, {"value": "x"}).status == "succeeded"
    BudgetLimit.objects.create(user=user, workflow=None, monthly_limit_usd=2)
    assert run_sync(user, other, {"value": "x"}).status == "waiting"


def test_budget_pause_approve_and_reject(user, api_client):
    cred = CredentialFactory(user=user)
    wf = llm_graph(user, cred)
    BudgetLimit.objects.create(user=user, workflow=None, monthly_limit_usd=1)
    _record(user, 5.0, datetime.now(timezone.utc))
    run = run_sync(user, wf, {"value": "x"})
    step = run.steps.get(status="waiting")
    assert step.pause_kind == "budget" and step.pause_payload["limit"] == 1
    done = api_client.post(f"/api/runs/{run.id}/approve/", {"decision": "approve"}, format="json").json()
    assert done["status"] == "succeeded" and done["budget_override"] is True
    run2 = run_sync(user, wf, {"value": "y"})
    rejected = api_client.post(f"/api/runs/{run2.id}/approve/", {"decision": "reject"}, format="json").json()
    assert rejected["status"] == "cancelled" and rejected["error"] == "Budget gate rejected."
    assert Run.objects.get(id=run2.id).steps.filter(status="waiting").count() == 0


def test_budget_spend_is_memoised_per_run(user, monkeypatch, stub_provider):
    cred = CredentialFactory(user=user)
    BudgetLimit.objects.create(user=user, workflow=None, monthly_limit_usd=100)
    calls = []
    real = services.month_spend
    monkeypatch.setattr(services, "month_spend", lambda *a, **k: calls.append(1) or real(*a, **k))
    stub_provider.replies = ["not json"] * 5
    wf = build_workflow(user, [input_node(), node("ag", "agent", credential=cred.id, model="gpt-4o", task="t",
                                                  max_iterations=5)], [edge("in", "value", "ag", "task")])
    run = run_sync(user, wf, {"value": "x"})
    assert run.status == "succeeded", run.error
    assert len(stub_provider.chat_calls()) == 5
    assert len(calls) == 1  # seeded once per run, then incremented in memory


def test_memoised_gate_still_trips_within_a_run(user, stub_provider):
    cred = CredentialFactory(user=user)
    BudgetLimit.objects.create(user=user, workflow=None, monthly_limit_usd=0.00002)
    stub_provider.replies = ["not json"] * 5
    wf = build_workflow(user, [input_node(), node("ag", "agent", credential=cred.id, model="gpt-4o", task="t",
                                                  max_iterations=5)], [edge("in", "value", "ag", "task")])
    run = run_sync(user, wf, {"value": "x"})
    assert run.status == "waiting"
    assert len(stub_provider.chat_calls()) < 5


def test_unpriced_calls_counted_in_summary(api_client, user):
    _record(user, None, datetime.now(timezone.utc), model="mystery-model")
    _record(user, 0.5, datetime.now(timezone.utc))
    totals = api_client.get("/api/usage/summary/").json()["totals"]
    assert totals["unpriced_calls"] == 1 and totals["calls"] == 2


# ---- knowledge base ---------------------------------------------------------------------------

def make_kb(user, **kw):
    return KnowledgeBase.objects.create(user=user, name=kw.pop("name", "kb"), chunk_size=200, **kw)


def add_text(kb, text, title="t"):
    doc = Document.objects.create(kb=kb, source_type="text", text=text, title=title)
    ingest.process_document(doc.id)
    doc.refresh_from_db()
    return doc


def test_ingest_text_and_search_order(user):
    kb = make_kb(user)
    add_text(kb, "Cats purr and sleep all day.", "cats")
    add_text(kb, "Rockets launch into orbit.", "space")
    hits = ingest.search(kb, "purring cats sleep", top_k=2)
    assert hits[0]["document"] == "cats" and hits[0]["score"] >= hits[1]["score"]
    assert ingest.search(kb, "purring cats", top_k=2, min_score=0.99) == []


def test_stale_dimension_vectors_skipped(user):
    kb = make_kb(user)
    doc = add_text(kb, "valid chunk about apples")
    Chunk.objects.create(kb=kb, document=doc, index=99, text="stale", vector=np.zeros(8, np.float32).tobytes())
    assert [h["text"] for h in ingest.search(kb, "apples", top_k=5)] == ["valid chunk about apples"]
    assert ingest.search(make_kb(user, name="empty"), "x") == []


@responses.activate
def test_ingest_url_and_errors(user):
    kb = make_kb(user)
    responses.add(responses.GET, "https://docs.example.test/a", body="<html><body><p>Owls hoot</p>"
                  "<script>x()</script></body></html>", content_type="text/html")
    responses.add(responses.GET, "https://docs.example.test/broken", status=500)
    ok = Document.objects.create(kb=kb, source_type="url", url="https://docs.example.test/a")
    bad = Document.objects.create(kb=kb, source_type="url", url="https://docs.example.test/broken")
    empty = Document.objects.create(kb=kb, source_type="text", text="   ")
    nofile = Document.objects.create(kb=kb, source_type="upload")
    for d in (ok, bad, empty, nofile):
        ingest.process_document(d.id)
        d.refresh_from_db()
    assert ok.status == "ready" and "Owls hoot" in ok.chunks.first().text and "x()" not in ok.chunks.first().text
    assert bad.status == "error" and "500" in bad.error
    assert empty.status == "error" and "No text" in empty.error
    assert nofile.status == "error" and "no file" in nofile.error
    ingest.process_document(999999)  # missing doc is a no-op


def make_pdf(text):
    """Smallest valid single-page PDF with one line of Helvetica text."""
    stream = f"BT /F1 18 Tf 20 100 Td ({text}) Tj ET".encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 144]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj" % i + obj + b"endobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def test_extractors(tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(make_pdf("Hello PDF"))
    assert "Hello PDF" in extract_text(str(pdf))
    js = tmp_path / "d.json"
    js.write_text('{"a": [1]}')
    assert '"a"' in extract_text(str(js))
    bad = tmp_path / "e.json"
    bad.write_text("{nope")
    assert extract_text(str(bad)) == "{nope"
    html = tmp_path / "p.html"
    html.write_text("<p>a&amp;b</p><style>x</style>")
    assert extract_text(str(html)) == "a&b"
    with pytest.raises(RuntimeError, match="python-docx"):
        extract_text(str(tmp_path / "x.docx"))


def test_failed_reingest_keeps_old_chunks(user, monkeypatch):
    kb = make_kb(user)
    doc = add_text(kb, "Original content about pears.")
    assert doc.chunk_count == 1

    def boom(kb, texts, **kw):
        raise RuntimeError("embedding provider down")

    monkeypatch.setattr(ingest, "embed_texts", boom)
    Document.objects.filter(pk=doc.pk).update(text="New content")
    ingest.process_document(doc.id)
    doc.refresh_from_db()
    assert doc.status == "error" and "provider down" in doc.error
    assert [c.text for c in doc.chunks.all()] == ["Original content about pears."]


def test_api_embedder_ingest_and_dim(user, stub_provider):
    cred = CredentialFactory(user=user)
    kb = make_kb(user, embedder="api", credential=cred, embed_model="stub-embed")
    doc = add_text(kb, "embedded via the provider")
    kb.refresh_from_db()
    assert doc.status == "ready" and kb.dim == 512
    assert ingest.search(kb, "provider", top_k=1)[0]["text"] == "embedded via the provider"
    kb.credential = None
    kb.save()
    with pytest.raises(RuntimeError, match="credential was removed"):
        ingest.search(kb, "x")


def test_ingest_paused_when_account_budget_exhausted(user):
    cred = CredentialFactory(user=user)
    kb = make_kb(user, embedder="api", credential=cred, embed_model="stub-embed")
    BudgetLimit.objects.create(user=user, workflow=None, monthly_limit_usd=1)
    _record(user, 5.0, datetime.now(timezone.utc))
    doc = add_text(kb, "should not be embedded")
    assert doc.status == "error" and "budget" in doc.error.lower()


def test_rag_with_api_embedder_is_budget_gated_and_attributed(user):
    cred = CredentialFactory(user=user)
    kb = make_kb(user, embedder="api", credential=cred, embed_model="text-embedding-3-small")
    add_text(kb, "Lighthouses guide ships.")
    wf = build_workflow(user, [input_node(), node("r", "rag_search", kb=kb.id), output_node()],
                        [edge("in", "value", "r", "query"), edge("r", "context", "out", "value")])
    run = run_sync(user, wf, {"value": "ships"})
    assert run.status == "succeeded", run.error
    assert UsageRecord.objects.filter(run=run, node_uid="r").exists()
    BudgetLimit.objects.create(user=user, workflow=None, monthly_limit_usd=0.0000001)
    _record(user, 1.0, datetime.now(timezone.utc))
    assert run_sync(user, wf, {"value": "ships"}).status == "waiting"


def test_vector_matrix_cache_hits_and_invalidates(user, monkeypatch):
    from knowledge_base import vector_store

    kb = make_kb(user)
    add_text(kb, "alpha beta gamma")
    vector_store.clear_cache()
    builds = []
    real = vector_store.NumpyStore._build
    monkeypatch.setattr(vector_store.NumpyStore, "_build", lambda self, kb: builds.append(kb.id) or real(self, kb))
    ingest.search(kb, "alpha")
    ingest.search(kb, "beta")
    assert builds == [kb.id]  # second search is a cache hit
    add_text(kb, "delta epsilon")
    ingest.search(kb, "delta")
    assert builds == [kb.id, kb.id]  # new chunks -> new key -> rebuild
    doc = kb.documents.first()
    doc.delete()
    ingest.search(kb, "alpha")
    assert len(builds) == 3
