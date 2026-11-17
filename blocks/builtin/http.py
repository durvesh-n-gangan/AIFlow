import json

import requests
from django.conf import settings

from ..base import Block, cfg, inp, outp, register
from ..context import BlockError


@register
class HttpRequestBlock(Block):
    key = "http_request"
    label = "HTTP Request"
    category = "Integrations"
    description = "Call any REST API. Optional credential for auth (Bearer or a Custom API credential)."
    icon = "⇌"
    inputs = [inp("body", "any", required=False), inp("url", "text", required=False)]
    outputs = [outp("status", "number"), outp("json", "json"), outp("body", "text"), outp("headers", "json")]
    config = [
        cfg("method", "select", "Method", default="GET",
            options=[{"value": m, "label": m} for m in ("GET", "POST", "PUT", "PATCH", "DELETE")]),
        cfg("url", "text", "URL", placeholder="https://api.example.com/v1/things/{{input.url}}"),
        cfg("headers", "keyvalue", "Headers", default={}),
        cfg("params", "keyvalue", "Query params", default={}),
        cfg("body_type", "select", "Body", default="none", options=[
            {"value": "none", "label": "None"},
            {"value": "json", "label": "JSON"},
            {"value": "raw", "label": "Raw text"},
        ]),
        cfg("body", "textarea", "Body content", rows=5,
            help="JSON or raw text; {{references}} are interpolated. A wired-in body overrides this."),
        cfg("credential", "credential", "Credential", required=False, capability="http",
            help="“Custom API” credentials apply their configured auth; other credentials are sent as Bearer."),
        cfg("fail_on_error", "checkbox", "Fail on non-2xx", default=False),
    ]

    def run(self, ctx):
        url = (ctx.inputs.get("url") or ctx.conf("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise BlockError("URL must start with http:// or https://")
        method = (ctx.config.get("method") or "GET").upper()
        headers = {str(k): ctx.render(str(v)) for k, v in (ctx.config.get("headers") or {}).items()}
        params = {str(k): ctx.render(str(v)) for k, v in (ctx.config.get("params") or {}).items()}

        cred_id = ctx.config.get("credential")
        if cred_id:
            provider, secret, config = ctx.services.get_credential(cred_id)
            if hasattr(provider, "apply_auth"):
                provider.apply_auth(secret, config, headers, params)
            else:
                headers.setdefault("Authorization", f"Bearer {secret}")

        body_type = ctx.config.get("body_type") or "none"
        json_body, data_body = None, None
        wired = ctx.inputs.get("body")
        if wired is not None:
            if isinstance(wired, (dict, list)):
                json_body = wired
            else:
                data_body = str(wired)
        elif body_type != "none":
            raw = ctx.conf("body") or ""
            if body_type == "json":
                try:
                    json_body = json.loads(raw) if raw.strip() else {}
                except json.JSONDecodeError as exc:
                    raise BlockError(f"Body is not valid JSON: {exc}")
            else:
                data_body = raw

        try:
            resp = requests.request(
                method, url, headers=headers, params=params,
                json=json_body, data=data_body,
                timeout=settings.AIFLOW["HTTP_BLOCK_TIMEOUT"],
            )
        except requests.RequestException as exc:
            raise BlockError(f"Request failed: {exc}")

        if ctx.config.get("fail_on_error") and not (200 <= resp.status_code < 300):
            raise BlockError(f"HTTP {resp.status_code}: {resp.text[:500]}")

        text = resp.text
        try:
            parsed = resp.json()
        except ValueError:
            parsed = None
        ctx.log(f"{method} {url} → {resp.status_code} ({len(text)} bytes)")
        return {
            "status": resp.status_code,
            "json": parsed,
            "body": text[:200000],
            "headers": dict(resp.headers),
        }
