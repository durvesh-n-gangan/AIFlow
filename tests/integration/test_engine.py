"""Step 1: engine correctness (D1-D4, D7, D8, Settings defaults)."""
import logging

import pytest
from django.core import mail

from blocks.base import REGISTRY, Block, inp, outp
from blocks.context import PauseExecution
from connectors.providers.base import ProviderError
from execution.models import Run
from knowledge_base.models import KnowledgeBase
from tests.factories import (
    CredentialFactory,
    build_workflow,
    edge,
    input_node,
    linear_workflow,
    node,
    output_node,
    run_sync,
)

pytestmark = pytest.mark.django_db


# ---- helper blocks registered only for these tests ---------------------------

class _CancelDuring(Block):
    key = "t_cancel_during"
    inputs = [inp("value", "any", required=False)]
    outputs = [outp("value", "any")]

    def run(self, ctx):
        Run.objects.filter(pk=ctx.run.pk).update(status="cancel_requested")
        return {"value": ctx.inputs.get("value")}


class _CancelThenPause(Block):
    key = "t_cancel_pause"
    inputs = [inp("value", "any", required=False)]
    outputs = [outp("value", "any")]

    def run(self, ctx):
        Run.objects.filter(pk=ctx.run.pk).update(status="cancel_requested")
        raise PauseExecution("approval", {"message": "x"})


@pytest.fixture(autouse=True)
def test_blocks(monkeypatch):
    for cls in (_CancelDuring, _CancelThenPause):
        monkeypatch.setitem(REGISTRY, cls.key, cls())


def approve(api_client, run, decision="approve", **extra):
    resp = api_client.post(f"/api/runs/{run.id}/approve/", {"decision": decision, **extra}, format="json")
    assert resp.status_code == 200, resp.content
    run.refresh_from_db()
    return run


# ---- D1: wiring -----------------------------------------------------------------

def test_linear_run_passes_value(user):
    run = run_sync(user, linear_workflow(user), {"value": "hello"})
    assert run.status == "succeeded", run.error
    assert run.outputs == {"result": "hello"}


def test_router_skip_cascades(user):
    wf = build_workflow(user, [
        input_node(),
        node("r", "conditional", routes=[{"key": "yes", "expression": "value == 'go'"}]),
        node("t", "prompt_template", template="yes: {{input.value}}"),
        output_node("oy", "yes"),
        output_node("on", "no"),
    ], [
        edge("in", "value", "r", "value"),
        edge("r", "yes", "t", "value"),
        edge("t", "text", "oy", "value"),
        edge("r", "else", "on", "value"),
    ])
    run = run_sync(user, wf, {"value": "stop"})
    assert run.status == "succeeded", run.error
    assert run.outputs == {"no": "stop"}
    statuses = dict(run.steps.values_list("node_uid", "status"))
    assert statuses["t"] == "skipped" and statuses["oy"] == "skipped"


def test_many_port_gathers_list(user):
    wf = build_workflow(user, [
        input_node("in", "a", "b"),
        node("t", "prompt_template", template="{{input.value}}"),
        output_node(),
    ], [edge("in", "a", "t", "value"), edge("in", "b", "t", "value"), edge("t", "text", "out", "value")])
    run = run_sync(user, wf, {"a": "x", "b": "y"})
    assert run.outputs == {"result": '["x", "y"]'}


def test_retry_then_success_honours_zero_delay(user, stub_provider, monkeypatch):
    sleeps = []
    monkeypatch.setattr("execution.engine.time.sleep", sleeps.append)
    cred = CredentialFactory(user=user)
    stub_provider.replies = [ProviderError("flaky"), "ok"]
    wf = build_workflow(user, [
        input_node(),
        node("llm", "llm", credential=cred.id, model="stub-model", _retries=1, _retry_delay=0),
        output_node(),
    ], [edge("in", "value", "llm", "prompt"), edge("llm", "text", "out", "value")])
    run = run_sync(user, wf, {"value": "hi"})
    assert run.status == "succeeded", run.error
    assert run.outputs == {"result": "ok"}
    assert sleeps == [0.0]


# ---- D3: containment -------------------------------------------------------------

def test_unhandled_exception_fails_run_without_leaking(user, monkeypatch, caplog):
    def explode(edges):
        raise RuntimeError("kaboom-internal-detail")

    monkeypatch.setattr("execution.engine.upstream_map", explode)
    with caplog.at_level(logging.ERROR, logger="aiflow.engine"):
        run = run_sync(user, linear_workflow(user), {"value": "x"})
    assert run.status == "failed"
    assert run.finished_at is not None
    assert "kaboom" not in run.error and "Traceback" not in run.error
    assert "kaboom-internal-detail" in caplog.text


def test_block_crash_error_is_generic_for_api_callers(user, monkeypatch):
    class _Crash(Block):
        key = "t_crash"
        inputs = [inp("value", "any", required=False)]
        outputs = [outp("value", "any")]

        def run(self, ctx):
            raise KeyError("secret-internal-key")

    monkeypatch.setitem(REGISTRY, "t_crash", _Crash())
    wf = build_workflow(user, [input_node(), node("c", "t_crash"), output_node()],
                        [edge("in", "value", "c", "value"), edge("c", "value", "out", "value")])
    run = run_sync(user, wf, {"value": "x"})
    assert run.status == "failed"
    assert "secret-internal-key" not in run.error
    step = run.steps.get(node_uid="c")
    assert "secret-internal-key" in step.logs  # owner can still debug


# ---- D2: Settings defaults ----------------------------------------------------------

def test_settings_defaults_used_by_run_button(user, api_client, stub_provider):
    cred = CredentialFactory(user=user)
    settings_obj = user.aiflow_settings
    settings_obj.defaults = {**settings_obj.defaults, "default_chat_credential": cred.id,
                             "default_chat_model": "stub-model"}
    settings_obj.save()
    wf = build_workflow(user, [input_node(), node("llm", "llm"), output_node()],
                        [edge("in", "value", "llm", "prompt"), edge("llm", "text", "out", "value")])
    resp = api_client.post(f"/api/workflows/{wf.id}/run/", {"inputs": {"value": "hi"}}, format="json")
    assert resp.status_code == 201, resp.content
    run = Run.objects.get(id=resp.json()["run_id"])
    assert run.status == "succeeded", run.error
    assert stub_provider.chat_calls()[-1]["model"] == "stub-model"


def test_blank_credential_without_default_still_rejected(user, api_client):
    wf = build_workflow(user, [input_node(), node("llm", "llm"), output_node()],
                        [edge("in", "value", "llm", "prompt"), edge("llm", "text", "out", "value")])
    resp = api_client.post(f"/api/workflows/{wf.id}/run/", {"inputs": {"value": "hi"}}, format="json")
    assert resp.status_code == 400


# ---- D4: cancellation ---------------------------------------------------------------

def test_cancel_during_last_node_is_not_overwritten(user):
    wf = build_workflow(user, [input_node(), node("c", "t_cancel_during")], [edge("in", "value", "c", "value")])
    run = run_sync(user, wf, {"value": "x"})
    assert run.status == "cancelled"


def test_cancel_during_pausing_node(user):
    wf = build_workflow(user, [input_node(), node("c", "t_cancel_pause"), output_node()],
                        [edge("in", "value", "c", "value"), edge("c", "value", "out", "value")])
    run = run_sync(user, wf, {"value": "x"})
    assert run.status == "cancelled"
    assert run.steps.get(node_uid="c").status == "failed"


def test_cancel_waiting_run_closes_waiting_step(user, api_client):
    wf = build_workflow(user, [input_node(), node("a", "approval"), output_node()],
                        [edge("in", "value", "a", "value"), edge("a", "approved", "out", "value")])
    run = run_sync(user, wf, {"value": "x"})
    assert run.status == "waiting"
    resp = api_client.post(f"/api/runs/{run.id}/cancel/")
    assert resp.status_code == 200
    run.refresh_from_db()
    assert run.status == "cancelled"
    assert run.steps.get(node_uid="a").status == "failed"


# ---- D7: pause / resume ---------------------------------------------------------------

def test_outputs_emitted_before_pause_survive_resume(user, api_client):
    wf = build_workflow(user, [
        input_node(), output_node("oa", "a"), node("ap", "approval"), output_node("ob", "b"),
    ], [edge("in", "value", "oa", "value"), edge("in", "value", "ap", "value"),
        edge("ap", "approved", "ob", "value")])
    run = run_sync(user, wf, {"value": "v"})
    assert run.status == "waiting"
    run = approve(api_client, run)
    assert run.status == "succeeded", run.error
    assert run.outputs == {"a": "v", "b": "v"}


def test_resume_does_not_recall_succeeded_steps(user, api_client, stub_provider):
    cred = CredentialFactory(user=user)
    wf = build_workflow(user, [
        input_node(), node("llm", "llm", credential=cred.id, model="stub-model"),
        node("ap", "approval"), output_node(),
    ], [edge("in", "value", "llm", "prompt"), edge("llm", "text", "ap", "value"),
        edge("ap", "approved", "out", "value")])
    run = run_sync(user, wf, {"value": "hi"})
    run = approve(api_client, run)
    assert run.outputs == {"result": "echo: hi"}
    assert len(stub_provider.chat_calls()) == 1


def test_resume_replays_untruncated_values(user, api_client, settings):
    settings.AIFLOW = {**settings.AIFLOW, "STEP_IO_TRUNCATE": 50}
    wf = build_workflow(user, [input_node(), node("ap", "approval"), output_node()],
                        [edge("in", "value", "ap", "value"), edge("ap", "approved", "out", "value")])
    big = "x" * 200
    run = run_sync(user, wf, {"value": big})
    run = approve(api_client, run)
    assert run.status == "succeeded", run.error
    assert run.outputs["result"] == "x" * 50 + "…[+150 chars]"  # stored copy stays truncated
    out_step = run.steps.get(node_uid="out")
    assert out_step.input["value"].startswith("x" * 50)
    # ...but the value that flowed through the resumed run was the full one
    assert run.steps.get(node_uid="ap").output_full is None  # cleared after finish


def test_resume_full_value_reaches_downstream_block(user, api_client, settings, monkeypatch):
    settings.AIFLOW = {**settings.AIFLOW, "STEP_IO_TRUNCATE": 50}
    seen = {}

    class _Probe(Block):
        key = "t_probe"
        inputs = [inp("value", "any")]
        outputs = [outp("value", "any")]

        def run(self, ctx):
            seen["len"] = len(ctx.inputs["value"])
            return {"value": "ok"}

    monkeypatch.setitem(REGISTRY, "t_probe", _Probe())
    wf = build_workflow(user, [input_node(), node("ap", "approval"), node("p", "t_probe")],
                        [edge("in", "value", "ap", "value"), edge("ap", "approved", "p", "value")])
    run = run_sync(user, wf, {"value": "y" * 300})
    approve(api_client, run)
    assert seen["len"] == 300


# ---- D8: sub-workflows ------------------------------------------------------------------

def test_subworkflow_depth_limit(user):
    wf = build_workflow(user, [input_node(), node("s", "subworkflow"), output_node()],
                        [edge("in", "value", "s", "value"), edge("s", "value", "out", "value")])
    n = wf.nodes.get(uid="s")
    n.config = {"workflow": wf.id}
    n.save()
    run = run_sync(user, wf, {"value": "x"})
    assert run.status == "failed"
    assert "deeper than" in run.error


def test_subworkflow_pause_fails_parent_and_cancels_child(user):
    child = build_workflow(user, [input_node(), node("a", "approval"), output_node()],
                           [edge("in", "value", "a", "value"), edge("a", "approved", "out", "value")],
                           name="child")
    parent = build_workflow(user, [input_node(), node("s", "subworkflow", workflow=child.id), output_node()],
                            [edge("in", "value", "s", "value"), edge("s", "value", "out", "value")],
                            name="parent")
    run = run_sync(user, parent, {"value": "x"})
    assert run.status == "failed"
    assert "paus" in run.error.lower()
    sub = Run.objects.get(parent_run=run)
    assert sub.status == "cancelled"
    assert not sub.steps.filter(status="waiting").exists()


# ---- service closures --------------------------------------------------------------------

def test_memory_append_window_and_clear(user):
    wf = build_workflow(user, [input_node(), node("m", "memory", key="k", max_items=2), output_node()],
                        [edge("in", "value", "m", "value"), edge("m", "history", "out", "value")])
    for v in ("a", "b", "c"):
        run = run_sync(user, wf, {"value": v})
    assert run.outputs == {"result": ["b", "c"]}
    clear = build_workflow(user, [input_node(), node("m", "memory", key="k", action="clear"), output_node()],
                           [edge("in", "value", "m", "value"), edge("m", "history", "out", "value")])
    assert run_sync(user, clear, {"value": "z"}).outputs == {"result": []}


def test_notify_email_uses_outbox(user):
    wf = build_workflow(user, [input_node(), node("n", "notify", channel="email", to="ops@example.test",
                                                  subject="done")],
                        [edge("in", "value", "n", "value")])
    run = run_sync(user, wf, {"value": "report"})
    assert run.status == "succeeded", run.error
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["ops@example.test"]


def test_kb_search_scoped_to_run_user(user, other_user):
    kb = KnowledgeBase.objects.create(user=other_user, name="theirs")
    wf = build_workflow(user, [input_node(), node("r", "rag_search", kb=kb.id), output_node()],
                        [edge("in", "value", "r", "query"), edge("r", "context", "out", "value")])
    run = run_sync(user, wf, {"value": "q"})
    assert run.status == "failed"
    assert "Knowledge base not found" in run.error


def test_foreign_credential_rejected(user, other_user):
    theirs = CredentialFactory(user=other_user)
    wf = build_workflow(user, [input_node(), node("llm", "llm", credential=theirs.id, model="stub-model"),
                               output_node()],
                        [edge("in", "value", "llm", "prompt"), edge("llm", "text", "out", "value")])
    run = run_sync(user, wf, {"value": "q"})
    assert run.status == "failed"
    assert "Credential not found" in run.error


# ---- more engine paths --------------------------------------------------------------

def test_cycle_fails_run(user):
    wf = build_workflow(user, [node("a", "prompt_template", template="x"), node("b", "prompt_template", template="y")],
                        [edge("a", "text", "b", "value"), edge("b", "text", "a", "value")])
    run = run_sync(user, wf)
    assert run.status == "failed" and "cycle" in run.error


def test_unknown_block_fails_run(user):
    wf = build_workflow(user, [node("a", "no_such_block")], [])
    run = run_sync(user, wf)
    assert run.status == "failed" and "Unknown block type" in run.error
    assert run.steps.get(node_uid="a").status == "failed"


def test_workflow_variables_shadow_globals(user):
    from pipelines.models import Variable

    wf = build_workflow(user, [node("t", "prompt_template", template="{{greeting}} {{var.name}}"), output_node()],
                        [edge("t", "text", "out", "value")])
    Variable.objects.create(user=user, workflow=None, key="greeting", value="hello")
    Variable.objects.create(user=user, workflow=None, key="name", value="global")
    Variable.objects.create(user=user, workflow=wf, key="name", value="local")
    assert run_sync(user, wf).outputs == {"result": "hello local"}


def test_subworkflow_by_uuid(user):
    child = linear_workflow(user)
    parent = build_workflow(user, [input_node(), node("s", "subworkflow", workflow=str(child.uuid)), output_node()],
                            [edge("in", "value", "s", "value"), edge("s", "value", "out", "value")])
    assert run_sync(user, parent, {"value": "z"}).outputs == {"result": "z"}


def test_execute_skips_run_that_is_no_longer_runnable(user):
    from execution.engine import _execute, execute_run

    run = Run.objects.create(user=user, workflow_name="x", status="cancelled", graph={"nodes": [], "edges": []})
    execute_run(run.id)
    _execute(run)
    run.refresh_from_db()
    assert run.status == "cancelled" and run.started_at is None


def test_crash_mid_step_marks_running_step_failed(user, monkeypatch):
    def broken_absorb(step, ctx):
        raise RuntimeError("absorb broke")

    monkeypatch.setattr("execution.engine._absorb", broken_absorb)
    run = run_sync(user, linear_workflow(user), {"value": "x"})
    assert run.status == "failed"
    step = run.steps.get(node_uid="in")
    assert step.status == "failed" and "absorb broke" in step.logs


def test_finish_never_overwrites_a_terminal_run(user, monkeypatch):
    class _Reaped(Block):
        key = "t_reaped"
        inputs = [inp("value", "any", required=False)]
        outputs = [outp("value", "any")]

        def run(self, ctx):
            Run.objects.filter(pk=ctx.run.pk).update(status="failed", error="reaped")
            return {"value": 1}

    monkeypatch.setitem(REGISTRY, "t_reaped", _Reaped())
    wf = build_workflow(user, [input_node(), node("r", "t_reaped")], [edge("in", "value", "r", "value")])
    run = run_sync(user, wf, {"value": "x"})
    assert run.status == "failed" and run.error == "reaped"


def test_service_closures(user, stub_provider, monkeypatch):
    from blocks.context import BlockError
    from execution.engine import _jsonable, build_services

    cred = CredentialFactory(user=user)
    run = Run.objects.create(user=user, workflow_name="x", graph={})
    services = build_services(run, user)
    assert len(services.embed(cred.id, "stub-embed", ["a", "b"])["vectors"]) == 2
    assert services.generate_image(cred.id, "stub-image", "cat", {})["b64"]
    provider, secret, _ = services.get_credential(cred.id)
    assert provider is stub_provider and secret == "sk-test-1234"
    services.check_budget(None)  # no run -> no gate
    assert _jsonable({"when": object}) == {"when": str(object)}

    monkeypatch.setattr(stub_provider, "capabilities", set())
    for call in (lambda: services.llm_call(cred.id, "m", [], {}),
                 lambda: services.embed(cred.id, "m", ["a"]),
                 lambda: services.generate_image(cred.id, "m", "p", {})):
        with pytest.raises(BlockError):
            call()

    monkeypatch.setattr(stub_provider, "capabilities", {"chat", "embed", "image"})

    def fail(*a, **k):
        raise ProviderError("provider down")

    monkeypatch.setattr(stub_provider, "embed", fail)
    monkeypatch.setattr(stub_provider, "generate_image", fail)
    with pytest.raises(BlockError, match="provider down"):
        services.embed(cred.id, "m", ["a"])
    with pytest.raises(BlockError, match="provider down"):
        services.generate_image(cred.id, "m", "p", {})


def test_kb_search_hits_own_kb(user):
    from knowledge_base.ingest import process_document
    from knowledge_base.models import Document

    kb = KnowledgeBase.objects.create(user=user, name="mine")
    doc = Document.objects.create(kb=kb, source_type="text", text="The cat sat on the mat.", title="t")
    process_document(doc.id)
    wf = build_workflow(user, [input_node(), node("r", "rag_search", kb=kb.id), output_node()],
                        [edge("in", "value", "r", "query"), edge("r", "context", "out", "value")])
    run = run_sync(user, wf, {"value": "cat mat"})
    assert run.status == "succeeded", run.error
    assert "cat sat" in run.outputs["result"]
