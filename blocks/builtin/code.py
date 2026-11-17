"""Code block — run a short Python snippet to transform data.

Honest caveat (also in the README): this restricts builtins and blocks
imports, but CPython cannot fully sandbox arbitrary code. It is gated by the
ENABLE_CODE_BLOCK setting and intended for a trusted personal install, not for
untrusted multi-tenant users.
"""
import datetime as _datetime
import json as _json
import math as _math
import random as _random
import re as _re
import threading

from django.conf import settings

from ..base import Block, cfg, inp, outp, register
from ..context import BlockError

_SAFE_BUILTINS = {
    "len": len, "str": str, "int": int, "float": float, "bool": bool,
    "dict": dict, "list": list, "set": set, "tuple": tuple, "range": range,
    "enumerate": enumerate, "zip": zip, "sum": sum, "min": min, "max": max,
    "abs": abs, "round": round, "sorted": sorted, "reversed": reversed,
    "map": map, "filter": filter, "any": any, "all": all, "repr": repr,
    "isinstance": isinstance, "type": type, "Exception": Exception,
    "ValueError": ValueError, "KeyError": KeyError, "TypeError": TypeError,
    "True": True, "False": False, "None": None,
}


@register
class CodeBlock(Block):
    key = "code"
    label = "Python Code"
    category = "Advanced"
    description = "Transform data with a Python snippet. Set `result` to emit a value. (Power users.)"
    icon = "λ"
    inputs = [inp("value", "any", required=False)]
    outputs = [outp("value", "any"), outp("stdout", "text")]
    config = [
        cfg("code", "textarea", "Code", rows=12, mono=True,
            default="# `value` holds the wired-in input; `inputs`, `trigger`, `variables` are dicts.\n"
                    "# Available modules: json, re, math, datetime, random. Set `result`.\n"
                    "result = value\n"),
        cfg("timeout", "number", "Timeout (s)", default=10, min=1, max=30),
    ]

    def run(self, ctx):
        if not settings.AIFLOW.get("ENABLE_CODE_BLOCK", True):
            raise BlockError("The Code block is disabled (ENABLE_CODE_BLOCK=false).")
        code = ctx.config.get("code") or ""
        if not code.strip():
            raise BlockError("No code to run.")
        timeout = min(max(int(ctx.config.get("timeout") or 10), 1), 30)

        stdout_lines = []

        def _print(*args, **kwargs):
            stdout_lines.append(" ".join(str(a) for a in args))

        namespace = {
            "__builtins__": dict(_SAFE_BUILTINS, print=_print),
            "json": _json, "re": _re, "math": _math, "datetime": _datetime, "random": _random,
            "value": ctx.inputs.get("value"),
            "inputs": dict(ctx.inputs),
            "trigger": dict(ctx.trigger),
            "variables": dict(ctx.variables),
            "result": None,
        }

        error: list = []

        def target():
            try:
                exec(compile(code, "<code-block>", "exec"), namespace)  # noqa: S102 — see module docstring
            except Exception as exc:  # surfaced to the user
                error.append(exc)

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            raise BlockError(f"Code timed out after {timeout}s (the thread may still be running — "
                             "avoid infinite loops).")
        if error:
            raise BlockError(f"Code raised: {error[0].__class__.__name__}: {error[0]}")
        stdout = "\n".join(stdout_lines)
        if stdout:
            ctx.log(stdout[:2000])
        return {"value": namespace.get("result"), "stdout": stdout[:20000]}
