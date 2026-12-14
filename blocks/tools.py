"""Tools available to Agent blocks.

Builtin tools are simple, safe functions. Custom tools wrap an HTTP endpoint
the user describes in the agent's config — the agent passes JSON arguments,
the wrapper substitutes them into the URL/body and returns the response text.
"""
import json

from core.safe_eval import UnsafeExpression, safe_eval

from .context import BlockError


def tool_http_get(ctx, args):
    url = str(args.get("url") or "").strip()
    resp = ctx.http("GET", url, label="http_get", headers={"User-Agent": "aiflow-agent/1.0"})
    text = resp.text[:8000]
    return f"HTTP {resp.status_code}\n{text}"


def tool_calculator(ctx, args):
    expr = str(args.get("expression") or "")
    try:
        return str(safe_eval(expr, {}))
    except UnsafeExpression as exc:
        return f"Cannot evaluate: {exc}"
    except Exception as exc:
        return f"Error: {exc}"


def tool_kb_search(ctx, args):
    kb_id = args.get("kb_id") or ctx.config.get("kb")
    if not kb_id:
        return "No knowledge base configured."
    query = str(args.get("query") or "")
    hits = ctx.services.kb_search(kb_id, query, int(args.get("top_k") or 4), 0.0, node_uid=ctx.node_uid)
    if not hits:
        return "No results."
    return "\n---\n".join(f"[{h['score']:.2f}] {h['text']}" for h in hits)


def tool_now(ctx, args):
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


BUILTIN_TOOLS = {
    "http_get": {
        "fn": tool_http_get,
        "description": "Fetch a URL with HTTP GET. Args: {\"url\": string}. Returns status + body text.",
        "args": {"url": "string"},
    },
    "calculator": {
        "fn": tool_calculator,
        "description": "Evaluate a math/logic expression. Args: {\"expression\": string}, e.g. \"(3+4)*2\".",
        "args": {"expression": "string"},
    },
    "kb_search": {
        "fn": tool_kb_search,
        "description": "Search the configured knowledge base. Args: {\"query\": string, \"top_k\": int?}.",
        "args": {"query": "string", "top_k": "integer (optional)"},
    },
    "now": {
        "fn": tool_now,
        "description": "Current UTC date/time. Args: {}.",
        "args": {},
    },
}


def run_custom_tool(ctx, tool_def, args):
    """tool_def: {name, description, method, url, headers{}, body_template, credential?}"""
    method = (tool_def.get("method") or "GET").upper()
    url = str(tool_def.get("url") or "")
    for key, value in (args or {}).items():
        url = url.replace("{" + key + "}", str(value))
    headers = {str(k): str(v) for k, v in (tool_def.get("headers") or {}).items()}
    body = None
    if method in ("POST", "PUT", "PATCH"):
        template = tool_def.get("body_template") or "{}"
        rendered = template
        for key, value in (args or {}).items():
            encoded = json.dumps(value)[1:-1] if isinstance(value, str) else json.dumps(value)
            rendered = rendered.replace("{" + key + "}", encoded)
        try:
            body = json.loads(rendered)
        except json.JSONDecodeError:
            body = rendered
    try:
        resp = ctx.http(
            method, url, credential_id=tool_def.get("credential"), headers=headers, label="Tool request",
            json=body if isinstance(body, (dict, list)) else None,
            data=body if isinstance(body, str) else None,
        )
    except BlockError as exc:
        return str(exc)  # the agent reads this and can try something else
    return f"HTTP {resp.status_code}\n{resp.text[:8000]}"


def tool_catalog(ctx, builtin_keys, custom_tools, kb_id=None):
    """Build the [(name, description, callable)] list for an agent."""
    tools = []
    for key in builtin_keys or []:
        meta = BUILTIN_TOOLS.get(key)
        if not meta:
            continue
        desc = meta["description"]
        if key == "kb_search" and kb_id:
            ctx.config.setdefault("kb", kb_id)
        tools.append((key, desc, meta["fn"]))
    for tool_def in custom_tools or []:
        name = (tool_def.get("name") or "").strip()
        if not name:
            continue
        desc = tool_def.get("description") or f"Call {tool_def.get('url')}"
        args_hint = tool_def.get("args") or {}
        if args_hint:
            desc += f" Args: {json.dumps(args_hint)}"
        tools.append((name, desc, lambda c, a, t=tool_def: run_custom_tool(c, t, a)))
    return tools
