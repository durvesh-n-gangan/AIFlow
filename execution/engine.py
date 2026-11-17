"""The DAG execution engine.

Design notes
------------
* Runs against a frozen graph snapshot on the Run, so editing a workflow never
  corrupts an in-flight run.
* Nodes execute in topological order. Parallel branches are executed
  sequentially (fan-out correctness over concurrency — simple and predictable
  for a personal install; the engine is a single function, easy to parallelise
  later).
* Branch semantics: a node whose connected input ports received no values
  (e.g. the Router chose another branch) is *skipped*, and the skip cascades.
* Pauses (approval / budget) persist the step as `waiting` and suspend the
  run; resuming replays previously-succeeded steps from their stored outputs
  instead of re-running them.
"""
import json
import time
import traceback

from django.conf import settings
from django.utils import timezone

from blocks import registry as block_registry
from blocks.context import BlockError, Ctx, PauseExecution, Services
from connectors.models import Credential
from connectors.registry import ProviderError, get_provider
from core.dag import CycleError, topo_sort, upstream_map


def _truncate(value, limit):
    """Truncate long leaf strings while keeping JSON structure (resume-safe
    for everything except very large strings)."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"…[+{len(value) - limit} chars]"
    if isinstance(value, dict):
        return {k: _truncate(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_truncate(v, limit) for v in value[:500]]
    return value


def _jsonable(value):
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return json.loads(json.dumps(value, default=str))


# --------------------------------------------------------------------------
# Services wiring — the only place blocks' calls touch models/providers.
# --------------------------------------------------------------------------

def build_services(run, user, depth=0):
    from knowledge_base.ingest import search as kb_search_fn
    from knowledge_base.models import KnowledgeBase
    from usage.services import check_budget as usage_check_budget
    from usage.services import record_usage as usage_record

    from .models import MemoryStore

    def _credential(credential_id):
        cred = Credential.objects.filter(id=credential_id, user=user).first()
        if not cred:
            raise BlockError("Credential not found — it may have been deleted. Pick another in the block config.")
        return cred

    def llm_call(credential_id, model, messages, params):
        cred = _credential(credential_id)
        provider = get_provider(cred.provider)
        if "chat" not in provider.capabilities:
            raise BlockError(f"{provider.label} can't do chat completions.")
        try:
            result = provider.chat(cred.secret, cred.config or {}, model, messages, params or {})
        except ProviderError as exc:
            raise BlockError(str(exc))
        result["provider"] = cred.provider
        result["credential_id"] = cred.id
        result.setdefault("model", model)
        return result

    def embed(credential_id, model, texts):
        cred = _credential(credential_id)
        provider = get_provider(cred.provider)
        if "embed" not in provider.capabilities:
            raise BlockError(f"{provider.label} has no embeddings API.")
        try:
            result = provider.embed(cred.secret, cred.config or {}, model, texts)
        except ProviderError as exc:
            raise BlockError(str(exc))
        result["provider"] = cred.provider
        result["credential_id"] = cred.id
        result.setdefault("model", model)
        return result

    def generate_image(credential_id, model, prompt, params):
        cred = _credential(credential_id)
        provider = get_provider(cred.provider)
        if "image" not in provider.capabilities:
            raise BlockError(f"{provider.label} has no image generation API.")
        try:
            result = provider.generate_image(cred.secret, cred.config or {}, model, prompt, params or {})
        except ProviderError as exc:
            raise BlockError(str(exc))
        result["provider"] = cred.provider
        result["credential_id"] = cred.id
        result.setdefault("model", model)
        return result

    def kb_search(kb_id, query, top_k, min_score):
        kb = KnowledgeBase.objects.filter(id=kb_id, user=user).first()
        if not kb:
            raise BlockError("Knowledge base not found.")
        return kb_search_fn(kb, query, top_k=top_k, min_score=min_score)

    def get_credential(credential_id):
        cred = _credential(credential_id)
        return get_provider(cred.provider), cred.secret, cred.config or {}

    def record_usage(provider, model, usage, node_uid, credential_id=None):
        return usage_record(
            user=user, run=run, workflow=run.workflow if run else None,
            credential_id=credential_id, provider=provider, model=model,
            node_uid=node_uid, usage=usage or {},
        )

    def check_budget(active_run):
        if active_run is None:
            return
        usage_check_budget(active_run)

    def run_subworkflow(workflow_id, inputs, sub_depth):
        from pipelines.models import Workflow

        from .services import snapshot_workflow

        max_depth = settings.AIFLOW["MAX_SUBWORKFLOW_DEPTH"]
        if sub_depth > max_depth:
            raise BlockError(f"Sub-workflow nesting deeper than {max_depth} levels — possible recursion.")
        workflow = Workflow.objects.filter(id=workflow_id, user=user).first()
        if workflow is None:
            workflow = Workflow.objects.filter(uuid__iexact=str(workflow_id), user=user).first()
        if workflow is None:
            raise BlockError("Sub-workflow not found.")
        from .models import Run

        sub_run = Run.objects.create(
            workflow=workflow, workflow_name=workflow.name, user=user,
            mode="sub", triggered_by=f"run:{run.id}" if run else "sub",
            parent_run=run, graph=snapshot_workflow(workflow), inputs=_jsonable(inputs or {}),
            status="queued",
        )
        _execute(sub_run, depth=sub_depth)
        sub_run.refresh_from_db()
        if sub_run.status == "succeeded":
            return sub_run.outputs or {}
        raise BlockError(f"Sub-workflow “{workflow.name}” {sub_run.status}: {sub_run.error or 'see its run log'}")

    def send_email(to, subject, body):
        from django.core.mail import send_mail

        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False)

    def memory(action, key, value, max_items):
        store, _ = MemoryStore.objects.get_or_create(user=user, key=key, defaults={"data": {"items": []}})
        items = list((store.data or {}).get("items") or [])
        if action == "clear":
            items = []
        elif action == "append":
            items.append(_jsonable(value))
            items = items[-int(max_items):]
        if action in ("append", "clear"):
            store.data = {"items": items}
            store.save(update_fields=["data", "updated_at"])
        return items[-int(max_items):]

    user_settings = {}
    us = getattr(user, "settings", None)
    if us is not None:
        user_settings = dict(us.defaults or {})

    return Services(
        llm_call=llm_call, embed=embed, generate_image=generate_image,
        kb_search=kb_search, get_credential=get_credential,
        record_usage=record_usage, check_budget=check_budget,
        run_subworkflow=run_subworkflow, send_email=send_email,
        memory=memory, user_settings=user_settings,
    )


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------

def execute_run(run_id):
    from .models import Run

    run = Run.objects.filter(id=run_id).first()
    if run is None or run.status not in ("queued", "waiting"):
        return
    _execute(run, depth=0)


def _execute(run, depth=0):
    from pipelines.models import Variable

    from .models import RunStep

    block_registry.load_builtin()
    limit = settings.AIFLOW["STEP_IO_TRUNCATE"]

    run.status = "running"
    if not run.started_at:
        run.started_at = timezone.now()
    run.error = ""
    run.save(update_fields=["status", "started_at", "error"])

    graph = run.graph or {}
    nodes = {n["uid"]: n for n in graph.get("nodes", [])}
    edges = [e for e in graph.get("edges", [])
             if e.get("source") in nodes and e.get("target") in nodes]

    try:
        order = topo_sort(list(nodes.keys()), edges)
    except CycleError:
        _finish(run, "failed", error="Workflow contains a cycle.")
        return

    upstream = upstream_map(edges)

    # Resolve {{variables}}: globals first, workflow-level values shadow them.
    variables = {}
    if run.workflow_id:
        for v in Variable.objects.filter(user=run.user, workflow__isnull=True):
            variables[v.key] = v.parsed()
        for v in Variable.objects.filter(user=run.user, workflow_id=run.workflow_id):
            variables[v.key] = v.parsed()

    services = build_services(run, run.user, depth)

    # Existing steps (resume) — replay succeeded outputs, find the paused step.
    steps = {s.node_uid: s for s in run.steps.all()}
    emitted = {}      # (node_uid, port) -> value
    done, skipped = set(), set()
    for uid, step in steps.items():
        if step.status == "succeeded":
            done.add(uid)
            for port, value in (step.output or {}).items():
                emitted[(uid, port)] = value
        elif step.status == "skipped":
            skipped.add(uid)

    outputs = dict(run.outputs or {})

    for uid in order:
        node = nodes[uid]
        if uid in done or uid in skipped:
            continue

        # cooperative cancellation
        run.refresh_from_db(fields=["status", "budget_override"])
        if run.status == "cancel_requested":
            _finish(run, "cancelled")
            return

        block = block_registry.REGISTRY.get(node["type"])
        step = steps.get(uid) or RunStep(run=run, node_uid=uid)
        step.node_type = node["type"]
        step.name = node.get("name") or (block.label if block else node["type"])
        steps[uid] = step

        if block is None:
            step.status = "failed"
            step.error = f"Unknown block type: {node['type']}"
            step.save()
            _finish(run, "failed", error=step.error)
            return

        # ---- gather inputs / decide skip ---------------------------------
        ports = block.runtime_inputs(node.get("config") or {})
        incoming = upstream.get(uid, {})
        inputs, connected, fed = {}, 0, 0
        missing_required = False
        for port in ports:
            key = port["key"]
            sources = incoming.get(key, [])
            if sources:
                connected += 1
                values = [emitted[(src, sport)] for (src, sport) in sources
                          if (src, sport) in emitted]
                if values:
                    fed += 1
                    inputs[key] = values if port.get("many") else values[0]
                else:
                    inputs[key] = None
                    if port.get("required"):
                        missing_required = True
            else:
                inputs[key] = None
        if connected and (fed == 0 or missing_required):
            step.status = "skipped"
            step.save()
            skipped.add(uid)
            continue

        # ---- run with retries ---------------------------------------------
        config = node.get("config") or {}
        retries = int(config.get("_retries") or 0)
        delay = float(config.get("_retry_delay") or 2)
        approval = step.approval if step.status == "waiting" else None

        step.status = "running"
        step.started_at = step.started_at or timezone.now()
        step.input = _truncate(_jsonable(inputs), limit)
        step.error = ""
        step.save()

        attempt, result, failure = 0, None, None
        while attempt <= retries:
            attempt += 1
            step.attempt = attempt
            ctx = Ctx(run=run, node=node, inputs=inputs, variables=variables,
                      services=services, depth=depth, approval=approval,
                      settings=settings.AIFLOW)
            try:
                result = block.run(ctx) or {}
                failure = None
                _absorb(step, ctx)
            except PauseExecution as pause:
                _absorb(step, ctx)
                step.status = "waiting"
                step.pause_kind = pause.kind
                step.pause_payload = _jsonable(pause.payload)
                step.save()
                _aggregate(run)
                run.status = "waiting"
                run.save(update_fields=["status"])
                return
            except (BlockError, Exception) as exc:  # noqa: BLE001 — converted to step error
                _absorb(step, ctx)
                failure = exc
                if not isinstance(exc, BlockError):
                    step.logs = ((step.logs + "\n") if step.logs else "") + traceback.format_exc()[-2000:]
            if failure is None:
                break
            if attempt <= retries:
                step.error = f"Attempt {attempt} failed: {failure}"
                step.save()
                time.sleep(min(delay, 60))

        if failure is not None:
            step.status = "failed"
            step.error = str(failure)[:4000]
            step.finished_at = timezone.now()
            step.save()
            _aggregate(run)
            _finish(run, "failed", error=f"{step.name}: {failure}")
            return

        # ---- success --------------------------------------------------------
        result = _jsonable(result)
        for port, value in result.items():
            emitted[(uid, port)] = value
        if node["type"] == "output":
            from blocks.builtin.io import OutputBlock

            outputs[OutputBlock.output_key(node)] = result.get("value")
        step.status = "succeeded"
        step.output = _truncate(result, limit)
        step.pause_kind = ""
        step.pause_payload = {}
        step.finished_at = timezone.now()
        step.save()
        done.add(uid)

    run.outputs = _truncate(_jsonable(outputs), limit)
    _aggregate(run)
    _finish(run, "succeeded")


def _absorb(step, ctx):
    """Fold one attempt's Ctx logs/usage into the step record."""
    if ctx.logs:
        text = "\n".join(ctx.logs)
        step.logs = ((step.logs + "\n") if step.logs else "") + text
        step.logs = step.logs[-20000:]
        ctx.logs = []
    step.prompt_tokens += int(ctx.tokens.get("prompt") or 0)
    step.completion_tokens += int(ctx.tokens.get("completion") or 0)
    step.cost += float(ctx.cost or 0.0)
    ctx.tokens = {"prompt": 0, "completion": 0}
    ctx.cost = 0.0


def _aggregate(run):
    from django.db.models import Sum

    totals = run.steps.aggregate(p=Sum("prompt_tokens"), c=Sum("completion_tokens"), cost=Sum("cost"))
    run.total_prompt_tokens = totals["p"] or 0
    run.total_completion_tokens = totals["c"] or 0
    run.total_cost = totals["cost"] or 0.0
    run.save(update_fields=["total_prompt_tokens", "total_completion_tokens", "total_cost"])


def _finish(run, status, error=""):
    run.status = status
    if error:
        run.error = error[:4000]
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "error", "finished_at", "outputs"])
