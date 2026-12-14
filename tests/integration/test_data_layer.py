"""Step 8: data layer — DB config, uniqueness of global rows (D9), query counts."""
import numpy as np
import pytest
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor

from execution.models import Run
from knowledge_base.models import Chunk, Document, KnowledgeBase
from pipelines.models import Variable
from tests.factories import WorkflowFactory, linear_workflow
from usage.models import BudgetLimit, UsageRecord

pytestmark = pytest.mark.django_db


# ---- database configuration ---------------------------------------------------------------

@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite-only pragma")
def test_sqlite_connections_use_wal(tmp_path):
    from django.db.backends.sqlite3.base import DatabaseWrapper

    cfg = {**connections.settings["default"], "NAME": str(tmp_path / "wal.sqlite3")}
    wrapper = DatabaseWrapper(cfg, alias="walcheck")
    try:
        with wrapper.cursor() as cur:
            cur.execute("PRAGMA journal_mode")
            assert cur.fetchone()[0] == "wal"
            cur.execute("PRAGMA busy_timeout")
            assert cur.fetchone()[0] >= 5000
    finally:
        wrapper.close()


def test_database_url_parsing():
    from config.settings import _database_config

    sqlite = _database_config("")
    assert sqlite["ENGINE"] == "django.db.backends.sqlite3"
    pg = _database_config("postgres://u:p%40ss@db.internal:6543/aiflow?sslmode=require")
    assert pg["ENGINE"] == "django.db.backends.postgresql"
    assert (pg["NAME"], pg["USER"], pg["PASSWORD"], pg["HOST"], pg["PORT"]) == \
        ("aiflow", "u", "p@ss", "db.internal", 6543)
    assert pg["OPTIONS"] == {"sslmode": "require"} and pg["CONN_HEALTH_CHECKS"] is True


# ---- D9: one global variable / one account budget per user ---------------------------------

def test_duplicate_global_variable_is_400(api_client):
    body = {"workflow": None, "key": "tone", "value": "formal"}
    assert api_client.post("/api/variables/", body, format="json").status_code == 201
    resp = api_client.post("/api/variables/", {**body, "value": "casual"}, format="json")
    assert resp.status_code == 400 and "already exists" in str(resp.json())
    assert Variable.objects.filter(workflow__isnull=True, key="tone").count() == 1


def test_duplicate_workflow_variable_is_400_and_scopes_are_independent(api_client, user, other_client):
    wf = WorkflowFactory(user=user)
    body = {"workflow": wf.id, "key": "tone", "value": "a"}
    assert api_client.post("/api/variables/", body, format="json").status_code == 201
    assert api_client.post("/api/variables/", body, format="json").status_code == 400
    # the same key globally, and for another user, is fine
    assert api_client.post("/api/variables/", {**body, "workflow": None}, format="json").status_code == 201
    assert other_client.post("/api/variables/", {**body, "workflow": None}, format="json").status_code == 201


def test_moving_a_variable_onto_an_existing_global_key_is_400(api_client, user):
    wf = WorkflowFactory(user=user)
    Variable.objects.create(user=user, workflow=None, key="tone", value="g")
    scoped = Variable.objects.create(user=user, workflow=wf, key="tone", value="w")
    resp = api_client.patch(f"/api/variables/{scoped.id}/", {"workflow": None}, format="json")
    assert resp.status_code == 400
    # updating a row in place (same scope, same key) is not a duplicate of itself
    assert api_client.patch(f"/api/variables/{scoped.id}/", {"value": "w2"}, format="json").status_code == 200


def test_duplicate_account_budget_is_400(api_client, user):
    assert api_client.post("/api/budgets/", {"monthly_limit_usd": 5}, format="json").status_code == 201
    resp = api_client.post("/api/budgets/", {"monthly_limit_usd": 9}, format="json")
    assert resp.status_code == 400 and "already exists" in str(resp.json())
    wf = WorkflowFactory(user=user)
    assert api_client.post("/api/budgets/", {"workflow": wf.id, "monthly_limit_usd": 1},
                           format="json").status_code == 201
    assert api_client.post("/api/budgets/", {"workflow": wf.id, "monthly_limit_usd": 2},
                           format="json").status_code == 400
    budget = BudgetLimit.objects.get(user=user, workflow=None)
    assert api_client.patch(f"/api/budgets/{budget.id}/", {"monthly_limit_usd": 6},
                            format="json").status_code == 200
    assert BudgetLimit.objects.filter(user=user).count() == 2


@pytest.mark.django_db(transaction=True)
def test_dedupe_migration_keeps_the_effective_row(user):
    """Rows that predate the constraint: keep the global variable the engine
    used (last written) and the account budget that was binding (lowest)."""
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    before = [("pipelines", "0001_initial"), ("usage", "0001_initial")]
    executor.migrate(before)
    try:
        apps = executor.loader.project_state(before).apps
        V = apps.get_model("pipelines", "Variable")
        B = apps.get_model("usage", "BudgetLimit")
        V.objects.create(user_id=user.id, workflow=None, key="k", value="old")
        V.objects.create(user_id=user.id, workflow=None, key="k", value="new")
        V.objects.create(user_id=user.id, workflow=None, key="other", value="x")
        B.objects.create(user_id=user.id, workflow=None, monthly_limit_usd=10)
        B.objects.create(user_id=user.id, workflow=None, monthly_limit_usd=3)
        B.objects.create(user_id=user.id, workflow=None, monthly_limit_usd=7)
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(latest)
    assert sorted(Variable.objects.filter(user=user).values_list("key", "value")) == [("k", "new"), ("other", "x")]
    assert list(BudgetLimit.objects.filter(user=user).values_list("monthly_limit_usd", flat=True)) == [3]


# ---- N+1: list endpoints stay constant-query -----------------------------------------------

def test_workflow_list_is_constant_query(api_client, user, django_assert_max_num_queries):
    for _ in range(6):
        linear_workflow(user)
    with django_assert_max_num_queries(4):
        data = api_client.get("/api/workflows/").json()
    assert len(data) == 6 and {w["node_count"] for w in data} == {2}


def _kb_with(user, docs, chunks_per_doc, name="kb"):
    kb = KnowledgeBase.objects.create(user=user, name=name)
    for d in range(docs):
        doc = Document.objects.create(kb=kb, source_type="text", text="t", title=f"d{d}")
        for i in range(chunks_per_doc):
            Chunk.objects.create(kb=kb, document=doc, index=i, text="c",
                                 vector=np.zeros(4, np.float32).tobytes())
    return kb


def test_kb_list_is_constant_query_with_correct_counts(api_client, user, django_assert_max_num_queries):
    for i in range(5):
        _kb_with(user, docs=2, chunks_per_doc=3, name=f"kb{i}")
    with django_assert_max_num_queries(4):
        data = api_client.get("/api/kb/").json()
    assert len(data) == 5
    assert {(k["document_count"], k["chunk_total"]) for k in data} == {(2, 6)}


def test_kb_detail_counts_without_list_annotation(api_client, user):
    kb = _kb_with(user, docs=2, chunks_per_doc=3)
    data = api_client.get(f"/api/kb/{kb.id}/").json()
    assert (data["document_count"], data["chunk_total"]) == (2, 6)


def test_duplicate_kb_name_is_400(api_client, user):
    assert api_client.post("/api/kb/", {"name": "docs"}, format="json").status_code == 201
    resp = api_client.post("/api/kb/", {"name": "docs"}, format="json")
    assert resp.status_code == 400 and "already" in str(resp.json())
    kb = KnowledgeBase.objects.get(user=user, name="docs")
    assert api_client.patch(f"/api/kb/{kb.id}/", {"name": "docs", "description": "x"},
                            format="json").status_code == 200


def test_duplicate_credential_name_is_400(api_client, credential):
    body = {"name": credential.name, "provider": "stub", "secret": "sk-other"}
    resp = api_client.post("/api/credentials/", body, format="json")
    assert resp.status_code == 400 and "already" in str(resp.json())
    assert api_client.patch(f"/api/credentials/{credential.id}/", {"name": credential.name},
                            format="json").status_code == 200


def test_budget_list_is_constant_query_with_correct_spend(api_client, user, django_assert_max_num_queries):
    wfs = [WorkflowFactory(user=user) for _ in range(5)]
    BudgetLimit.objects.create(user=user, workflow=None, monthly_limit_usd=100)
    for i, wf in enumerate(wfs):
        BudgetLimit.objects.create(user=user, workflow=wf, monthly_limit_usd=10)
        UsageRecord.objects.create(user=user, workflow=wf, cost=0.5 * (i + 1))
    UsageRecord.objects.create(user=user, workflow=None, cost=1.0)
    with django_assert_max_num_queries(5):
        data = api_client.get("/api/budgets/").json()
    spend = {b["workflow"]: b["current_spend"] for b in data}
    assert spend[None] == pytest.approx(0.5 + 1 + 1.5 + 2 + 2.5 + 1.0)
    assert [spend[wf.id] for wf in wfs] == pytest.approx([0.5, 1.0, 1.5, 2.0, 2.5])


class _RecordingStore:
    calls = []

    def search(self, kb, query_vec, top_k, min_score):
        self.calls.append((kb.id, top_k))
        return [{"text": "from custom store", "score": 1.0}]


def test_vector_store_backend_is_pluggable(user, settings):
    from knowledge_base.ingest import search

    kb = _kb_with(user, docs=1, chunks_per_doc=1)
    settings.AIFLOW = {**settings.AIFLOW, "VECTOR_STORE": f"{__name__}._RecordingStore"}
    hits = search(kb, "anything", top_k=3)
    assert hits[0]["text"] == "from custom store" and _RecordingStore.calls == [(kb.id, 3)]


def test_run_list_is_constant_query(api_client, user, django_assert_max_num_queries):
    wf = linear_workflow(user)
    for _ in range(6):
        Run.objects.create(user=user, workflow=wf, workflow_name="w", graph={}, status="succeeded")
    with django_assert_max_num_queries(4):
        assert len(api_client.get("/api/runs/").json()["results"]) == 6
