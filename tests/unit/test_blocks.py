"""Step 3: block contracts with a recording fake Services (no engine, no DB)."""
import json
from types import SimpleNamespace

import pytest
import responses

from blocks import tools as toolmod
from blocks.base import REGISTRY, load_builtin
from blocks.context import BlockError, Ctx, PauseExecution, Services

load_builtin()


class Fake:
    """Recording stand-in for the engine-injected Services."""

    def __init__(self, replies=None, hits=None, sub=None, budget_pause=False, user_settings=None, files=None):
        self.calls = []
        self.replies = list(replies or [])
        self.hits = hits or []
        self.sub = sub
        self.budget_pause = budget_pause
        self.files = files or {}
        self.memory_items = []
        self.mails = []
        self.user_settings = user_settings or {}

    def llm_call(self, cred, model, messages, params):
        self.calls.append(("llm", cred, model, messages, params))
        reply = self.replies.pop(0) if self.replies else "ok"
        if isinstance(reply, Exception):
            raise reply
        return {"text": reply, "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                "provider": "stub", "model": model, "credential_id": cred}

    def generate_image(self, cred, model, prompt, params):
        self.calls.append(("image", cred, model, prompt))
        return self.replies.pop(0) if self.replies else {"b64": "aGVsbG8=", "provider": "stub"}

    def kb_search(self, kb_id, query, top_k, min_score, node_uid=""):
        self.calls.append(("kb", kb_id, query, top_k, min_score))
        return self.hits

    def get_credential(self, cred_id):
        return SimpleNamespace(auth_hosts=lambda config: ["api.example.test"]), "sk-secret", {}

    def check_budget(self, run):
        if self.budget_pause:
            raise PauseExecution("budget", {"message": "cap"})

    def run_subworkflow(self, wf_id, inputs, depth):
        self.calls.append(("sub", wf_id, inputs, depth))
        result = self.sub(inputs) if callable(self.sub) else self.sub
        if isinstance(result, BaseException):
            raise result
        return result

    def send_email(self, to, subject, body):
        self.mails.append((to, subject, body))

    def memory(self, action, key, value, max_items):
        if action == "clear":
            self.memory_items = []
        elif action == "append":
            self.memory_items = (self.memory_items + [value])[-max_items:]
        return self.memory_items[-max_items:]

    def services(self):
        return Services(llm_call=self.llm_call, embed=None, generate_image=self.generate_image,
                        kb_search=self.kb_search, get_credential=self.get_credential,
                        record_usage=lambda **kw: 0.001, check_budget=self.check_budget,
                        run_subworkflow=self.run_subworkflow, send_email=self.send_email,
                        memory=self.memory, user_settings=self.user_settings,
                        open_file=lambda file_id: self.files[file_id],
                        save_file=lambda name, mime, data: {"id": "new", "name": name, "mime": mime, "data": data,
                                                            "url": "/api/files/new/"})

    def llm_count(self):
        return sum(1 for c in self.calls if c[0] == "llm")


def run_block(key, config=None, inputs=None, fake=None, trigger=None, approval=None, variables=None):
    fake = fake or Fake()
    node = {"uid": "n1", "type": key, "name": key, "config": config or {}}
    ctx = Ctx(run=None, node=node, inputs=inputs or {}, variables=variables or {}, services=fake.services(),
              approval=approval)
    ctx.trigger = trigger or {}
    out = REGISTRY[key].run(ctx)
    allowed = {p["key"] for p in REGISTRY[key].runtime_outputs(config or {})}
    if key != "output":  # the engine reads Output's "value" directly
        assert set(out) <= allowed, (key, set(out) - allowed)
    return out, ctx, fake


# ---- palette / spec ---------------------------------------------------------------------

def test_registry_has_all_builtin_blocks():
    expected = {"input", "output", "llm", "prompt_template", "model_compare", "image_generate", "agent",
                "multi_agent", "conditional", "loop", "merge", "subworkflow", "approval", "http_request",
                "code", "rag_search", "memory", "notify", "file_text"}
    assert expected <= set(REGISTRY)
    for key in expected:
        spec = REGISTRY[key].spec()
        assert spec["key"] == key and spec["label"]
        assert any(f["key"] == "_retries" for f in spec["config"])


@pytest.mark.parametrize("key, config, inputs", [
    ("llm", {"credential": 1}, {}),
    ("prompt_template", {}, {}),
    ("model_compare", {}, {}),
    ("model_compare", {"prompt": "p", "models": [{"credential": None, "model": ""}]}, {}),
    ("image_generate", {"credential": 1}, {}),
    ("agent", {"credential": 1}, {}),
    ("multi_agent", {"credential": 1}, {}),
    ("multi_agent", {"credential": 1, "task": "t", "agents": [{"role": "only one"}]}, {}),
    ("multi_agent", {"credential": 1, "task": "t", "pattern": "nope",
                     "agents": [{"role": "a"}, {"role": "b"}]}, {}),
    ("loop", {}, {"items": [1]}),
    ("loop", {"workflow": 1}, {"items": "not a list"}),
    ("subworkflow", {}, {}),
    ("http_request", {"url": "ftp://x"}, {}),
    ("code", {"code": "  "}, {}),
    ("rag_search", {"kb": 1}, {}),
    ("rag_search", {}, {"query": "q"}),
    ("notify", {"channel": "email"}, {"value": "v"}),
    ("notify", {"channel": "webhook", "webhook_url": "nope"}, {"value": "v"}),
    ("file_text", {}, {"file": None}),
    ("input", {"fields": [{"key": "q", "required": True}]}, {}),
    ("llm", {"credential": 1, "prompt": "p"}, {"image": 123}),
])
def test_missing_or_bad_config_raises_block_error(key, config, inputs):
    with pytest.raises(BlockError):
        run_block(key, config, inputs)


# ---- input / output / prompt template ------------------------------------------------------

def test_input_coerces_and_defaults():
    fields = [{"key": "n", "type": "number"}, {"key": "f", "type": "number"}, {"key": "b", "type": "boolean"},
              {"key": "j", "type": "json"}, {"key": "d", "type": "text", "default": "dflt"},
              {"key": "bad", "type": "json"}]
    out, _, _ = run_block("input", {"fields": fields},
                          trigger={"n": "3", "f": "2.5", "b": "yes", "j": '{"a": 1}', "bad": "{nope"})
    assert out == {"n": 3, "f": 2.5, "b": True, "j": {"a": 1}, "d": "dflt", "bad": "{nope"}
    assert REGISTRY["input"].runtime_outputs({})[0]["key"] == "value"


def test_output_passes_value_and_key():
    out, _, _ = run_block("output", {"key": "answer"}, {"value": 42})
    assert out == {"value": 42}
    from blocks.builtin.io import OutputBlock

    assert OutputBlock.output_key({"config": {}, "name": "Final"}) == "Final"
    assert OutputBlock.output_key({"config": {}}) == "output"


def test_prompt_template_renders_inputs_and_variables():
    out, _, _ = run_block("prompt_template", {"template": "{{tone}}: {{input.value}}"}, {"value": "hi"},
                          variables={"tone": "calm"})
    assert out == {"text": "calm: hi"}


# ---- llm family ---------------------------------------------------------------------------

def test_llm_builds_messages_context_and_json_mode():
    fake = Fake(replies=['```json\n{"a": 1}\n```'])
    out, ctx, _ = run_block("llm", {"credential": 7, "model": "m", "system": "sys", "prompt": "Q {{input.prompt}}",
                                    "json_mode": True, "temperature": "bad"},
                            {"prompt": "x", "context": ["c1", {"k": 2}]}, fake=fake)
    assert out == {"text": '```json\n{"a": 1}\n```', "json": {"a": 1}}
    _, cred, model, messages, params = fake.calls[0]
    assert (cred, model) == (7, "m")
    assert messages[0] == {"role": "system", "content": "sys"}
    assert "Context:\nc1" in messages[1]["content"] and '{"k": 2}' in messages[1]["content"]
    assert params == {"temperature": 0.7, "max_tokens": 1024, "json_mode": True}
    assert ctx.tokens == {"prompt": 3, "completion": 2} and ctx.cost == pytest.approx(0.001)


def test_llm_uses_user_defaults_and_requires_model():
    fake = Fake(user_settings={"default_chat_credential": 5, "default_chat_model": "dm"})
    run_block("llm", {"prompt": "p"}, fake=fake)
    assert fake.calls[0][1:3] == (5, "dm")
    with pytest.raises(BlockError, match="no model"):
        run_block("llm", {"credential": 1, "prompt": "p"})


def test_llm_vision_with_base64_string():
    fake = Fake()
    run_block("llm", {"credential": 1, "model": "m", "prompt": "describe"}, {"image": "A" * 200}, fake=fake)
    content = fake.calls[0][3][-1]["content"]
    assert content[1]["type"] == "image" and content[1]["data"] == "A" * 200


def test_parse_json_loose_variants():
    from blocks.builtin.llm import parse_json_loose

    assert parse_json_loose('noise {"a": 2} trailing') == {"a": 2}
    assert parse_json_loose("not json") is None
    assert parse_json_loose("{broken") is None


def test_model_compare_collects_results_and_errors():
    fake = Fake(replies=["one", BlockError("down")])
    out, _, _ = run_block("model_compare", {"prompt": "p", "system": "s",
                                            "models": [{"credential": 1, "model": "a"},
                                                       {"credential": 2, "model": "b", "label": "B"}]}, fake=fake)
    assert out["texts"] == ["one", ""]
    assert out["results"][1] == {"label": "B", "error": "down"}


def test_model_compare_propagates_budget_pause():
    fake = Fake(budget_pause=True)
    with pytest.raises(PauseExecution):
        run_block("model_compare", {"prompt": "p", "models": [{"credential": 1, "model": "a"}]}, fake=fake)


def test_image_generate_stores_a_file():
    out, _, _ = run_block("image_generate", {"credential": 1, "prompt": "cat"})
    assert out["image"]["mime"] == "image/png"
    assert out["image"]["data"] == b"hello" and out["url"] == out["image"]["url"]
    fake = Fake(replies=[{"url": "https://img.example/x.png"}])
    out, _, _ = run_block("image_generate", {"credential": 1}, {"prompt": "cat"}, fake=fake)
    assert out == {"image": None, "url": "https://img.example/x.png"}


# ---- agents --------------------------------------------------------------------------------

def test_agent_react_loop_uses_tool_then_finishes():
    fake = Fake(replies=[
        "garbage",
        json.dumps({"thought": "x", "action": {"tool": "nope", "args": {}}}),
        json.dumps({"thought": "calc", "action": {"tool": "calculator", "args": {"expression": "2+3"}}}),
        json.dumps({"thought": "done", "final": "5"}),
    ])
    out, ctx, _ = run_block("agent", {"credential": 1, "model": "m", "role": "r",
                                      "tools": {"builtin": ["calculator", "now", "missing"]}},
                            {"task": "add", "context": {"k": 1}}, fake=fake)
    assert out["answer"] == "5"
    kinds = [t.get("error") or t.get("tool") or ("final" if t.get("final") else "?") for t in out["transcript"]]
    assert kinds == ["unparseable", "nope", "calculator", "final"]
    assert out["transcript"][2]["observation"] == "5"
    assert "Context:" in fake.calls[0][3][1]["content"]


def test_agent_iterations_clamped_by_setting(settings):
    settings.AIFLOW = {**settings.AIFLOW, "MAX_AGENT_ITERATIONS": 3}
    fake = Fake(replies=["x"] * 30)
    out, _, _ = run_block("agent", {"credential": 1, "model": "m", "task": "t", "max_iterations": 25}, fake=fake)
    assert fake.llm_count() == 3
    assert out["transcript"][-1] == {"step": 3, "error": "max_iterations"}


def test_agent_honours_lower_block_limit():
    fake = Fake(replies=["x"] * 30)
    run_block("agent", {"credential": 1, "model": "m", "task": "t", "max_iterations": 2}, fake=fake)
    assert fake.llm_count() == 2


AGENTS = [{"name": "A", "role": "ra"}, {"name": "B", "role": "rb", "model": "override"}]


def test_multi_agent_sequential():
    fake = Fake(replies=["a-out", "b-out"])
    out, _, _ = run_block("multi_agent", {"credential": 1, "model": "m", "task": "t", "agents": AGENTS}, fake=fake)
    assert out["answer"] == "b-out" and fake.llm_count() == 2
    assert fake.calls[1][2] == "override" and "a-out" in fake.calls[1][3][1]["content"]


def test_multi_agent_supervisor():
    plan = json.dumps({"assignments": [{"agent": "A", "subtask": "s1"}, {"agent": "B", "subtask": "s2"}]})
    fake = Fake(replies=[plan, "w1", "w2", "final"])
    out, _, _ = run_block("multi_agent", {"credential": 1, "model": "m", "pattern": "supervisor",
                                          "agents": AGENTS}, {"task": "t"}, fake=fake)
    assert out["answer"] == "final" and fake.llm_count() == 4
    assert [t.get("subtask") for t in out["transcript"][1:3]] == ["s1", "s2"]


def test_multi_agent_debate():
    fake = Fake(replies=["a0", "b0", "a1", "b1", "verdict"])
    out, _, _ = run_block("multi_agent", {"credential": 1, "model": "m", "pattern": "debate", "rounds": 1,
                                          "agents": AGENTS, "task": "t"}, fake=fake)
    assert out["answer"] == "verdict" and fake.llm_count() == 5


# ---- logic ---------------------------------------------------------------------------------

def test_router_expression_and_errors():
    routes = [{"key": "big", "expression": "value > 10"}, {"key": "bad", "expression": "value.x"},
              {"key": "boom", "expression": "value / 0"}, {"key": "empty", "expression": ""}]
    out, _, _ = run_block("conditional", {"routes": routes[2:3] + routes[:1]}, {"value": 20})
    assert out == {"big": 20}
    with pytest.raises(BlockError):
        run_block("conditional", {"routes": routes[1:2]}, {"value": 1})
    out, _, _ = run_block("conditional", {"routes": routes[3:]}, {"value": 1})
    assert out == {"else": 1}


def test_router_llm_classification():
    routes = [{"key": "spam", "description": "junk"}, {"key": "ham"}]
    out, _, _ = run_block("conditional", {"mode": "llm", "credential": 1, "model": "m", "routes": routes},
                          {"value": "buy now"}, fake=Fake(replies=['{"category": "spam"}']))
    assert out == {"spam": "buy now"}
    out, _, _ = run_block("conditional", {"mode": "llm", "credential": 1, "model": "m", "routes": routes},
                          {"value": {"x": 1}}, fake=Fake(replies=['{"category": "other"}']))
    assert out == {"else": {"x": 1}}
    out, _, _ = run_block("conditional", {"mode": "llm", "routes": []}, {"value": 1})
    assert out == {"else": 1}


def test_loop_maps_items_and_handles_errors():
    fake = Fake(sub=lambda inputs: {"out": inputs["item"] * 2})
    out, _, _ = run_block("loop", {"workflow": 9, "collect": "out", "max_items": 2}, {"items": [1, 2, 3]}, fake=fake)
    assert out == {"results": [2, 4], "count": 2}
    assert fake.calls[0] == ("sub", 9, {"item": 1, "index": 0}, 1)

    def flaky(inputs):
        return ValueError("bad item") if inputs["item"] == 2 else {"out": 1}

    with pytest.raises(BlockError, match="Item 1"):
        run_block("loop", {"workflow": 9}, {"items": [1, 2]}, fake=Fake(sub=flaky))
    out, _, _ = run_block("loop", {"workflow": 9, "stop_on_error": False}, {"items": [1, 2]}, fake=Fake(sub=flaky))
    assert out["results"][1] == {"error": "bad item", "index": 1}
    with pytest.raises(BlockError, match="can't pause"):
        run_block("loop", {"workflow": 9}, {"items": [1]}, fake=Fake(sub=PauseExecution("approval")))
    assert run_block("loop", {"workflow": 9}, {"items": None}, fake=Fake(sub={}))[0] == {"results": [], "count": 0}


@pytest.mark.parametrize("strategy, expected", [
    ("first", "a"), ("list", ["a", {"k": 1}]), ("join", 'a--{"k": 1}'),
])
def test_merge_strategies(strategy, expected):
    out, _, _ = run_block("merge", {"strategy": strategy, "separator": "--"}, {"a": "a", "c": {"k": 1}})
    assert out == {"value": expected}


def test_merge_default_separator():
    out, _, _ = run_block("merge", {"strategy": "join", "separator": None}, {"a": "x", "b": "y"})
    assert out == {"value": "x\n\ny"}


def test_subworkflow_maps_inputs():
    fake = Fake(sub={"answer": 42})
    out, _, _ = run_block("subworkflow", {"workflow": 3, "inputs": {"q": "{{input.value}}!", "n": 1}},
                          {"value": "hi"}, fake=fake)
    assert out == {"outputs": {"answer": 42}, "value": 42}
    assert fake.calls[0][2] == {"q": "hi!", "n": 1, "value": "hi"}
    out, _, _ = run_block("subworkflow", {"workflow": 3}, fake=Fake(sub={"a": 1, "b": 2}))
    assert out["value"] is None


def test_approval_pause_and_decisions():
    with pytest.raises(PauseExecution) as exc:
        run_block("approval", {"message": "check {{input.value}}"}, {"value": {"draft": 1}})
    assert exc.value.kind == "approval" and '"draft": 1' in exc.value.payload["value"]
    out, _, _ = run_block("approval", {}, {"value": "v"}, approval={"decision": "approve", "value": "edited"})
    assert out == {"approved": "edited"}
    out, _, _ = run_block("approval", {"allow_edit": False}, {"value": "v"},
                          approval={"decision": "approve", "value": "edited"})
    assert out == {"approved": "v"}
    out, _, _ = run_block("approval", {}, {"value": "v"}, approval={"decision": "reject"})
    assert out == {"rejected": "v"}


# ---- data / knowledge / integrations ----------------------------------------------------------

def test_rag_search_formats_hits():
    hits = [{"text": "chunk", "score": 0.9, "document": "Doc"}]
    out, _, fake = run_block("rag_search", {"kb": 4, "top_k": 2, "min_score": 0.1}, {"query": "q"},
                             fake=Fake(hits=hits))
    assert out["context"] == "[score 0.90 — Doc]\nchunk" and out["chunks"] == hits
    assert fake.calls[0] == ("kb", 4, "q", 2, 0.1)
    assert run_block("rag_search", {"kb": 4}, {"query": "q"})[0] == {"context": "", "chunks": []}


def test_memory_block_actions():
    fake = Fake()
    run_block("memory", {"key": "k", "max_items": 2}, {"value": "a"}, fake=fake)
    out, _, _ = run_block("memory", {"key": "k", "max_items": 2}, {"value": {"b": 1}}, fake=fake)
    assert out == {"history": ["a", {"b": 1}], "text": 'a\n{"b": 1}'}
    out, _, _ = run_block("memory", {"key": "k"}, {"value": None}, fake=fake)  # append w/o value -> read
    assert out["history"] == ["a", {"b": 1}]
    assert run_block("memory", {"action": "clear"}, fake=fake)[0]["history"] == []


def test_notify_email_uses_settings_recipient():
    fake = Fake(user_settings={"notify_email": "me@example.test"})
    out, _, _ = run_block("notify", {"subject": "S"}, {"value": {"k": 1}}, fake=fake)
    assert out == {"value": {"k": 1}, "sent": True}
    assert fake.mails[0][0] == "me@example.test" and '"k": 1' in fake.mails[0][2]


@responses.activate
def test_notify_webhook_posts_json():
    responses.add(responses.POST, "https://hooks.example.test/x", status=204)
    out, _, _ = run_block("notify", {"channel": "webhook", "webhook_url": "https://hooks.example.test/x",
                                     "message": "hi {{input.value}}"}, {"value": "there"})
    assert out["sent"] is True
    assert json.loads(responses.calls[0].request.body) == {"text": "hi there"}


@responses.activate
def test_http_request_variants():
    responses.add(responses.GET, "https://api.example.test/items", json={"ok": True}, headers={"X-A": "1"})
    out, ctx, _ = run_block("http_request", {"url": "https://api.example.test/items", "params": {"q": "{{input.url}}"},
                                             "headers": {"H": "v"}})
    assert out["status"] == 200 and out["json"] == {"ok": True} and out["headers"]["X-A"] == "1"

    responses.add(responses.POST, "https://api.example.test/p", body="plain", status=500)
    out, _, _ = run_block("http_request", {"method": "POST", "url": "https://api.example.test/p",
                                           "credential": 3}, {"body": {"a": 1}})
    req = responses.calls[-1].request
    assert req.headers["Authorization"] == "Bearer sk-secret" and json.loads(req.body) == {"a": 1}
    assert out["json"] is None and out["body"] == "plain"
    with pytest.raises(BlockError, match="HTTP 500"):
        run_block("http_request", {"method": "POST", "url": "https://api.example.test/p", "fail_on_error": True,
                                   "body_type": "raw", "body": "x"})
    with pytest.raises(BlockError, match="not valid JSON"):
        run_block("http_request", {"method": "POST", "url": "https://api.example.test/p", "body_type": "json",
                                   "body": "{bad"})
    with pytest.raises(BlockError, match="Request failed"):
        run_block("http_request", {"url": "https://unmocked.example.test/"})


def test_code_block_stdout_and_errors():
    out, _, _ = run_block("code", {"code": "print('hi', value)\nresult = value + 1"}, {"value": 1})
    assert out == {"value": 2, "stdout": "hi 1"}
    with pytest.raises(BlockError, match="ZeroDivisionError"):
        run_block("code", {"code": "result = 1 / 0"})
    with pytest.raises(BlockError, match="Syntax error"):
        run_block("code", {"code": "def ("})


def test_file_text_reads_uploaded_file(tmp_path):
    (tmp_path / "a.txt").write_text("hello file")
    fake = Fake(files={"f1": (str(tmp_path / "a.txt"), "a.txt", "text/plain"),
                       "gone": (str(tmp_path / "missing.txt"), "missing.txt", "text/plain")})
    out, _, _ = run_block("file_text", {"max_chars": 5}, {"file": {"id": "f1", "name": "evil.pdf"}}, fake=fake)
    assert out == {"text": "hello", "meta": {"name": "a.txt", "chars": 10, "truncated": True}}
    with pytest.raises(BlockError, match="Could not read"):
        run_block("file_text", {}, {"file": {"id": "gone"}}, fake=fake)
    with pytest.raises(BlockError, match="Could not read"):
        run_block("llm", {"credential": 1, "model": "m", "prompt": "p"}, {"image": {"id": "gone"}}, fake=fake)


# ---- agent tools ------------------------------------------------------------------------------

def _tool_ctx(fake=None, config=None):
    node = {"uid": "a", "type": "agent", "config": config or {}}
    return Ctx(run=None, node=node, inputs={}, variables={}, services=(fake or Fake()).services())


def test_calculator_tool_bounds_and_errors():
    ctx = _tool_ctx()
    assert toolmod.tool_calculator(ctx, {"expression": "(3+4)*2"}) == "14"
    assert toolmod.tool_calculator(ctx, {"expression": "9**9**9"}).startswith("Cannot evaluate")
    assert toolmod.tool_calculator(ctx, {"expression": "1/0"}).startswith("Error")


def test_kb_search_and_now_tools():
    fake = Fake(hits=[{"text": "t", "score": 0.5}])
    assert toolmod.tool_kb_search(_tool_ctx(fake), {"query": "q"}) == "No knowledge base configured."
    assert toolmod.tool_kb_search(_tool_ctx(fake, {"kb": 1}), {"query": "q"}) == "[0.50] t"
    assert toolmod.tool_kb_search(_tool_ctx(Fake(), {"kb": 1}), {"query": "q"}) == "No results."
    assert "T" in toolmod.tool_now(None, {})


@responses.activate
def test_http_get_and_custom_tools():
    responses.add(responses.GET, "https://site.example.test/", body="page")
    assert toolmod.tool_http_get(_tool_ctx(), {"url": "https://site.example.test/"}) == "HTTP 200\npage"
    with pytest.raises(BlockError):
        toolmod.tool_http_get(_tool_ctx(), {"url": "file:///etc/passwd"})
    responses.add(responses.POST, "https://api.example.test/items/7", json={"ok": 1})
    tool = {"name": "add", "method": "POST", "url": "https://api.example.test/items/{id}", "credential": 1,
            "body_template": '{"name": "{name}"}', "headers": {"X": "y"}}
    out = toolmod.run_custom_tool(_tool_ctx(), tool, {"id": 7, "name": 'a"b'})
    assert out.startswith("HTTP 200")
    req = responses.calls[-1].request
    assert json.loads(req.body) == {"name": 'a"b'} and req.headers["Authorization"] == "Bearer sk-secret"
    catalog = toolmod.tool_catalog(_tool_ctx(), ["calculator", "kb_search"], [tool, {"name": ""}], kb_id=5)
    assert [t[0] for t in catalog] == ["calculator", "kb_search", "add"]
    assert toolmod.run_custom_tool(_tool_ctx(), {"url": "https://down.example.test/"}, {}).startswith("Tool request")
