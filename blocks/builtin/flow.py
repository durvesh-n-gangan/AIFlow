"""Control-flow blocks.

The graph itself is a DAG (no cycles); iteration is done by the Loop block,
which maps a list through a saved sub-workflow. The Router emits its input on
exactly one output port; downstream branches whose inputs never arrive are
skipped by the engine.
"""
import json

from ..base import Block, cfg, inp, outp, register
from ..context import BlockError, PauseExecution
from .llm import parse_json_loose


@register
class RouterBlock(Block):
    key = "conditional"
    label = "Router (If / Else)"
    category = "Logic"
    description = "Send the value down exactly one branch — by expression or by LLM classification."
    icon = "⑂"
    dynamic_ports = True
    inputs = [inp("value", "any")]
    outputs = [outp("else", "any")]
    config = [
        cfg("mode", "select", "Mode", default="expression", options=[
            {"value": "expression", "label": "Expressions"},
            {"value": "llm", "label": "LLM classifier"},
        ]),
        cfg("routes", "routes", "Branches", default=[
            {"key": "yes", "label": "Yes", "expression": "value == true",
             "description": "The affirmative case"},
        ], help="Expression mode: first branch whose expression is true wins "
                "(namespace: value, input, trigger, var). LLM mode: branch descriptions "
                "guide the classifier."),
        cfg("credential", "credential", "Credential (LLM mode)", required=False, capability="chat"),
        cfg("model", "model", "Model (LLM mode)", required=False, capability="chat"),
    ]

    @classmethod
    def runtime_outputs(cls, config):
        routes = (config or {}).get("routes") or []
        ports = [outp(r["key"], "any", r.get("label") or r["key"]) for r in routes if r.get("key")]
        ports.append(outp("else", "any", "Else"))
        return ports

    def run(self, ctx):
        value = ctx.inputs.get("value")
        routes = [r for r in (ctx.config.get("routes") or []) if r.get("key")]
        mode = ctx.config.get("mode") or "expression"
        chosen = None
        if mode == "llm":
            chosen = self._classify(ctx, value, routes)
        else:
            from core.safe_eval import UnsafeExpression, safe_eval

            namespace = {"value": value, "input": ctx.inputs, "trigger": ctx.trigger, "var": ctx.variables}
            for route in routes:
                expr = (route.get("expression") or "").strip()
                if not expr:
                    continue
                try:
                    if safe_eval(expr, namespace):
                        chosen = route["key"]
                        break
                except UnsafeExpression as exc:
                    raise BlockError(f"Branch “{route['key']}”: {exc}")
                except Exception as exc:
                    ctx.log(f"Branch “{route['key']}” expression error: {exc}")
        chosen = chosen or "else"
        ctx.log(f"Routed to “{chosen}”.")
        return {chosen: value}

    def _classify(self, ctx, value, routes):
        if not routes:
            return None
        options = "\n".join(f"- {r['key']}: {r.get('description') or r.get('label') or r['key']}"
                            for r in routes)
        prompt = (
            "Classify the following input into exactly one category.\n\n"
            f"Categories:\n{options}\n- else: none of the above\n\n"
            f"Input:\n{value if isinstance(value, str) else json.dumps(value, default=str)[:4000]}\n\n"
            'Respond ONLY with JSON: {"category": "<key>"}'
        )
        res = ctx.llm(ctx.config.get("credential"), ctx.config.get("model"),
                      [{"role": "user", "content": prompt}], {"temperature": 0, "max_tokens": 100})
        parsed = parse_json_loose(res.get("text") or "") or {}
        key = str(parsed.get("category") or "").strip()
        return key if key in {r["key"] for r in routes} else None


@register
class LoopBlock(Block):
    key = "loop"
    label = "Loop"
    category = "Logic"
    description = "Run a saved sub-workflow once per item in a list and collect the results."
    icon = "↻"
    inputs = [inp("items", "list")]
    outputs = [outp("results", "list"), outp("count", "number")]
    config = [
        cfg("workflow", "workflow", "Sub-workflow", required=True),
        cfg("input_key", "text", "Item input name", default="item",
            help="The sub-workflow input that receives each item."),
        cfg("collect", "text", "Collect output", placeholder="leave blank for all outputs",
            help="Name of the sub-workflow output to collect per item."),
        cfg("max_items", "number", "Max items", default=100, min=1, max=1000),
        cfg("stop_on_error", "checkbox", "Stop on first error", default=True),
    ]

    def run(self, ctx):
        items = ctx.inputs.get("items")
        if items is None:
            items = []
        if not isinstance(items, list):
            raise BlockError("The items input must be a list.")
        wf_id = ctx.require("workflow", "Pick a sub-workflow to run per item.")
        input_key = (ctx.config.get("input_key") or "item").strip() or "item"
        collect = (ctx.config.get("collect") or "").strip()
        limit = int(ctx.config.get("max_items") or 100)
        results = []
        for i, item in enumerate(items[:limit]):
            try:
                outputs = ctx.services.run_subworkflow(wf_id, {input_key: item, "index": i}, ctx.depth + 1)
            except PauseExecution:
                raise BlockError("Sub-workflows inside a Loop can't pause (approval/budget) — "
                                 "remove approval blocks from the sub-workflow.")
            except Exception as exc:
                if ctx.config.get("stop_on_error", True):
                    raise BlockError(f"Item {i}: {exc}")
                ctx.log(f"Item {i} failed: {exc}")
                results.append({"error": str(exc), "index": i})
                continue
            results.append(outputs.get(collect) if collect else outputs)
        ctx.log(f"Looped over {len(results)} item(s).")
        return {"results": results, "count": len(results)}


@register
class MergeBlock(Block):
    key = "merge"
    label = "Merge"
    category = "Logic"
    description = "Join branches back together: first value to arrive, a list of all, or a joined string."
    icon = "⑃"
    inputs = [
        inp("a", "any", required=False),
        inp("b", "any", required=False),
        inp("c", "any", required=False),
        inp("d", "any", required=False),
    ]
    outputs = [outp("value", "any")]
    config = [
        cfg("strategy", "select", "Strategy", default="first", options=[
            {"value": "first", "label": "First non-empty"},
            {"value": "list", "label": "List of all values"},
            {"value": "join", "label": "Join as text"},
        ]),
        cfg("separator", "text", "Join separator", default="\n\n"),
    ]

    def run(self, ctx):
        values = [ctx.inputs.get(k) for k in ("a", "b", "c", "d")]
        present = [v for v in values if v is not None]
        strategy = ctx.config.get("strategy") or "first"
        if strategy == "list":
            return {"value": present}
        if strategy == "join":
            sep = ctx.config.get("separator")
            sep = "\n\n" if sep is None else sep
            return {"value": sep.join(v if isinstance(v, str) else json.dumps(v, default=str)
                                      for v in present)}
        return {"value": present[0] if present else None}


@register
class SubworkflowBlock(Block):
    key = "subworkflow"
    label = "Sub-workflow"
    category = "Logic"
    description = "Run another saved pipeline as a single block."
    icon = "▤"
    inputs = [inp("value", "any", required=False)]
    outputs = [outp("outputs", "json"), outp("value", "any")]
    config = [
        cfg("workflow", "workflow", "Workflow", required=True),
        cfg("inputs", "keyvalue", "Input mapping", default={},
            help="Sub-workflow input → value. Values support {{input.value}}, {{trigger.*}}, {{vars}}."),
    ]

    def run(self, ctx):
        wf_id = ctx.require("workflow")
        mapping = {k: ctx.render(v) if isinstance(v, str) else v
                   for k, v in (ctx.config.get("inputs") or {}).items()}
        if "value" not in mapping and ctx.inputs.get("value") is not None:
            mapping["value"] = ctx.inputs["value"]
        outputs = ctx.services.run_subworkflow(wf_id, mapping, ctx.depth + 1)
        single = next(iter(outputs.values())) if len(outputs) == 1 else None
        return {"outputs": outputs, "value": single}


@register
class ApprovalBlock(Block):
    key = "approval"
    label = "Approval (Human-in-the-loop)"
    category = "Logic"
    description = "Pause the run until you approve, edit, or reject the value on the run page."
    icon = "✋"
    inputs = [inp("value", "any")]
    outputs = [outp("approved", "any"), outp("rejected", "any")]
    config = [
        cfg("message", "textarea", "Message to reviewer", rows=2,
            placeholder="Please review this draft before it is published."),
        cfg("allow_edit", "checkbox", "Reviewer may edit the value", default=True),
    ]

    def run(self, ctx):
        value = ctx.inputs.get("value")
        if ctx.approval:
            decision = ctx.approval.get("decision")
            final = ctx.approval.get("value", value) if ctx.config.get("allow_edit", True) else value
            ctx.log(f"Reviewer decision: {decision}")
            if decision == "approve":
                return {"approved": final}
            return {"rejected": final}
        preview = value if isinstance(value, str) else json.dumps(value, default=str, indent=2)
        raise PauseExecution("approval", {
            "message": ctx.render(ctx.config.get("message") or "Approval required."),
            "value": (preview or "")[:4000],
            "allow_edit": bool(ctx.config.get("allow_edit", True)),
        })
