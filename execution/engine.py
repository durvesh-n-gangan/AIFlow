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
import logging
import time
import traceback

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from blocks import registry as block_registry
from blocks.context import BlockError, Ctx, PauseExecution, Services
from connectors.models import Credential
from connectors.registry import ProviderError, get_provider
from core.dag import CycleError, topo_sort, upstream_map
from core.redact import redact

log = logging.getLogger("aiflow.engine")

GENERIC_ERROR = "Internal error while executing this run — see the server logs."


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
    from usage.services import BudgetGate
    from usage.services import record_usage as usage_record

    from .files import open_run_file, save_run_file
    from .models import MemoryStore

    secrets_used = set()

    def _credential(credential_id):
        cred = Credential.objects.filter(id=credential_id, user=user).first()
        if not cred:
            raise BlockError("Credential not found — it may have been deleted. Pick another in the block config.")
        secrets_used.add(cred.secret)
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

    gate = BudgetGate(run) if run is not None else None

    def kb_search(kb_id, query, top_k, min_score, node_uid=""):
        kb = KnowledgeBase.objects.filter(id=kb_id, user=user).first()
        if not kb:
            raise BlockError("Knowledge base not found.")
        on_usage = None
        if kb.embedder == "api":
            # The query embedding is a paid provider call: gate and attribute it.
            check_budget(run)

            def on_usage(provider, model, usage, credential_id):
                record_usage(provider, model, usage, node_uid or "kb_search", credential_id=credential_id)
        try:
            return kb_search_fn(kb, query, top_k=top_k, min_score=min_score, on_usage=on_usage)
        except (ProviderError, RuntimeError) as exc:
            raise BlockError(str(exc))

    def get_credential(credential_id):
        cred = _credential(credential_id)
        return get_provider(cred.provider), cred.secret, cred.config or {}

    def record_usage(provider, model, usage, node_uid, credential_id=None):
        cost = usage_record(
            user=user, run=run, workflow=run.workflow if run else None,
            credential_id=credential_id, provider=provider, model=model,
            node_uid=node_uid, usage=usage or {},
        )
        if gate is not None:
            gate.add(cost)
        return cost

    def check_budget(active_run):
        if active_run is None or gate is None:
            return
        gate.check()

    def run_subworkflow(workflow_id, inputs, sub_depth):
        from pipelines.models import Workflow

        from .services import snapshot_workflow

        max_depth = settings.AIFLOW["MAX_SUBWORKFLOW_DEPTH"]
        if sub_depth > max_depth:
            raise BlockError(f"Sub-workflow nesting deeper than {max_depth} levels — possible recursion.")
        workflow = None
        if str(workflow_id).isdigit():
            workflow = Workflow.objects.filter(id=int(workflow_id), user=user).first()
        else:
            try:
                workflow = Workflow.objects.filter(uuid=str(workflow_id), user=user).first()
            except (ValueError, ValidationError):
                workflow = None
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
        if sub_run.status == "waiting":
            # Pauses can't bubble up through a block call: close the child
            # instead of leaving an orphaned waiting run behind (D8).
            kind = sub_run.steps.filter(status="waiting").values_list("pause_kind", flat=True).first()
            if _transition(sub_run, "cancelled", ["waiting"], finished_at=timezone.now(),
                           error="Paused inside a sub-workflow (not supported)."):
                _close_open_steps(sub_run, "Run cancelled: sub-workflows cannot pause.")
            raise BlockError(
                f"Sub-workflow “{workflow.name}” paused for {kind or 'input'} — approvals and budget "
                "pauses inside sub-workflows aren't supported; move the Approval block into this pipeline.")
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
    us = getattr(user, "aiflow_settings", None)
    if us is not None:
        user_settings = dict(us.defaults or {})

    return Services(
        llm_call=llm_call, embed=embed, generate_image=generate_image,
        kb_search=kb_search, get_credential=get_credential,
        record_usage=record_usage, check_budget=check_budget,
        run_subworkflow=run_subworkflow, send_email=send_email,
        memory=memory, user_settings=user_settings,
        redact=lambda text: redact(text, secrets_used),
        open_file=lambda file_id: open_run_file(user, file_id),
        save_file=lambda name, mime, data: save_run_file(user, name, mime, data, run=run),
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
    """Run (or resume) ``run``. Never raises: anything unexpected marks the run
    failed with a generic message; the traceback goes to the log and the
    running step's log, never to ``run.error`` (which API callers see)."""
    try:
        _execute_inner(run, depth)
    except Exception:  # noqa: BLE001 — containment boundary
        log.exception("Run %s crashed", run.pk)
        try:
            from .models import RunStep

            tb = redact(traceback.format_exc())[-4000:]
            for step in RunStep.objects.filter(run=run, status="running"):
                step.status = "failed"
                step.error = "Internal error."
                step.logs = ((step.logs + "\n") if step.logs else "") + tb
                step.finished_at = timezone.now()
                step.save()
            _finish(run, "failed", error=GENERIC_ERROR)
        except Exception:  # noqa: BLE001
            log.exception("Could not mark run %s as failed", run.pk)


def _execute_inner(run, depth=0):
    from pipelines.models import Variable

    from .models import RunStep

    block_registry.load_builtin()
    limit = settings.AIFLOW["STEP_IO_TRUNCATE"]

    if not _transition(run, "running", ["queued", "waiting"],
                       started_at=run.started_at or timezone.now(), error=""):
        return  # cancelled (or picked up by someone else) before we started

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

    # Existing steps (resume) — replay succeeded outputs (the un-truncated copy
    # when one was kept), find the paused step.
    steps = {s.node_uid: s for s in run.steps.all()}
    emitted = {}      # (node_uid, port) -> value
    done, skipped = set(), set()
    for uid, step in steps.items():
        if step.status == "succeeded":
            done.add(uid)
            source = step.output_full if step.output_full is not None else step.output
            for port, value in (source or {}).items():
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
            run.outputs = _truncate(_jsonable(outputs), limit)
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
            step.finished_at = timezone.now()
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
        delay = config.get("_retry_delay")
        delay = 2.0 if delay in (None, "") else float(delay)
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
                run.outputs = _truncate(_jsonable(outputs), limit)  # D7: keep outputs across the pause
                if not _transition(run, "waiting", ["running"], outputs=run.outputs):
                    _finish(run, "cancelled")  # a cancel arrived while this node ran
                else:
                    log.info("run %s waiting (%s)", run.pk, pause.kind,
                             extra={"run_id": run.pk, "status": "waiting", "pause_kind": pause.kind})
                return
            except (BlockError, Exception) as exc:  # noqa: BLE001 — converted to step error
                _absorb(step, ctx)
                failure = exc
                if not isinstance(exc, BlockError):
                    step.logs = ((step.logs + "\n") if step.logs else "") + \
                        services.redact(traceback.format_exc())[-2000:]
            if failure is None:
                break
            if attempt <= retries:
                step.error = services.redact(f"Attempt {attempt} failed: {failure}")
                step.save()
                time.sleep(min(delay, 60))

        if failure is not None:
            step.status = "failed"
            step.error = services.redact(failure)[:4000]
            step.finished_at = timezone.now()
            step.save()
            _aggregate(run)
            reason = (step.error if isinstance(failure, BlockError)
                      else f"unexpected {failure.__class__.__name__} — see the step log")
            run.outputs = _truncate(_jsonable(outputs), limit)
            _finish(run, "failed", error=f"{step.name}: {reason}")
            return

        # ---- success --------------------------------------------------------
        result = _jsonable(result)
        for port, value in result.items():
            emitted[(uid, port)] = value
        if node["type"] == "output":
            from blocks.builtin.io import OutputBlock

            outputs[OutputBlock.output_key(node)] = result.get("value")
        stored = _truncate(result, limit)
        step.status = "succeeded"
        step.output = stored
        # Keep an exact copy while the run is in flight so a resume after a
        # pause replays real values, not truncated ones (cleared on finish).
        step.output_full = result if stored != result else None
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
        text = ctx.services.redact("\n".join(ctx.logs))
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


# --------------------------------------------------------------------------
# Status transitions — every write is compare-and-set so a cancel request,
# the stale-run reaper and a live worker can never overwrite each other.
# --------------------------------------------------------------------------

def _transition(run, to, from_states, **fields):
    """Move ``run`` to ``to`` only if it is currently in ``from_states``.
    Returns True when this call won the race."""
    from .models import Run

    updated = Run.objects.filter(pk=run.pk, status__in=list(from_states)).update(status=to, **fields)
    if updated:
        run.status = to
        for key, value in fields.items():
            setattr(run, key, value)
    return bool(updated)


def _close_open_steps(run, reason):
    from .models import RunStep

    RunStep.objects.filter(run=run, status__in=["pending", "running", "waiting"]).update(
        status="failed", error=reason, finished_at=timezone.now())


def _clear_resume_copies(run):
    from .models import RunStep

    RunStep.objects.filter(run=run, output_full__isnull=False).update(output_full=None)


def _finish(run, status, error=""):
    """Terminal transition from ``running``. If a cancel request arrived while
    the last node ran, the run ends ``cancelled`` instead of overwriting it."""
    now = timezone.now()
    fields = {"finished_at": now, "outputs": run.outputs or {}}
    if error:
        fields["error"] = error[:4000]
    from_states = ["running", "cancel_requested"] if status == "cancelled" else ["running"]
    if not _transition(run, status, from_states, **fields):
        run.refresh_from_db(fields=["status"])
        if run.status != "cancel_requested":
            return  # already terminal (e.g. reaped) — never overwrite
        if not _transition(run, "cancelled", ["cancel_requested"], finished_at=now,
                           outputs=run.outputs or {}):
            return
        status = "cancelled"
    if status == "cancelled":
        _close_open_steps(run, "Run cancelled.")
    _clear_resume_copies(run)
    log.info("run %s %s", run.pk, status, extra={"run_id": run.pk, "status": status})
