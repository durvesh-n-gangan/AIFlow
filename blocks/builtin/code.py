"""Code block — run a short Python snippet to transform data.

Defence in depth (also in the README): CPython cannot fully sandbox arbitrary
code, so the block is OFF by default in production (ENABLE_CODE_BLOCK). When
enabled, snippets are statically checked before running:

* no imports, no ``__dunder__`` names;
* no attribute whose name starts with ``_`` (closes ``__globals__``,
  ``__class__``, ``random._os`` ...) and no frame/traceback/format attributes
  (closes ``gi_frame.f_back`` and ``"{0.__class__}".format`` escapes);
* modules are exposed as namespaces of plain functions, never module objects
  (``re.enum.sys.modules`` would otherwise reach ``os``).
"""
import ast
import datetime as _datetime
import json as _json
import math as _math
import random as _random
import re as _re
import threading
from types import SimpleNamespace

from django.conf import settings

from ..base import Block, cfg, inp, outp, register
from ..context import BlockError

_SAFE_BUILTINS = {
    "len": len, "str": str, "int": int, "float": float, "bool": bool,
    "dict": dict, "list": list, "set": set, "tuple": tuple, "range": range,
    "enumerate": enumerate, "zip": zip, "sum": sum, "min": min, "max": max,
    "abs": abs, "round": round, "sorted": sorted, "reversed": reversed,
    "map": map, "filter": filter, "any": any, "all": all, "repr": repr,
    "isinstance": isinstance, "Exception": Exception,
    "ValueError": ValueError, "KeyError": KeyError, "TypeError": TypeError,
    "True": True, "False": False, "None": None,
}


# Attribute names that expose frames, code objects or the formatter's own
# attribute lookup. Anything starting with "_" is rejected separately.
_FORBIDDEN_ATTRS = frozenset({
    "gi_frame", "gi_code", "gi_yieldfrom", "cr_frame", "cr_code", "cr_await",
    "ag_frame", "ag_code", "f_back", "f_globals", "f_locals", "f_builtins", "f_code",
    "tb_frame", "tb_next", "format", "format_map", "mro",
})


def _namespace(module, names):
    return SimpleNamespace(**{n: getattr(module, n) for n in names})


_JSON = _namespace(_json, ["loads", "dumps", "JSONDecodeError"])
_RE = _namespace(_re, ["search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split",
                       "compile", "escape", "IGNORECASE", "MULTILINE", "DOTALL", "I", "M", "S"])
_MATH = _namespace(_math, [n for n in dir(_math) if not n.startswith("_")])
_DATETIME = _namespace(_datetime, ["datetime", "date", "time", "timedelta", "timezone"])
_RANDOM = _namespace(_random, ["random", "randint", "randrange", "choice", "choices", "shuffle",
                               "sample", "uniform", "gauss", "seed"])


def check_code(code):
    """Reject constructs that can climb out of the restricted namespace."""
    try:
        tree = ast.parse(code, "<code-block>", "exec")
    except SyntaxError as exc:
        raise BlockError(f"Syntax error on line {exc.lineno}: {exc.msg}")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            raise BlockError("Imports are not allowed; json, re, math, datetime and random are available.")
        if isinstance(node, ast.Attribute) and (node.attr.startswith("_") or node.attr in _FORBIDDEN_ATTRS):
            raise BlockError(f"Access to attribute “{node.attr}” is not allowed in the Code block.")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise BlockError(f"Name “{node.id}” is not allowed in the Code block.")
        if isinstance(node, ast.MatchClass):
            for attr in node.kwd_attrs:
                if attr.startswith("_") or attr in _FORBIDDEN_ATTRS:
                    raise BlockError(f"Pattern attribute “{attr}” is not allowed in the Code block.")
    return tree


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
                    "# Available: json, re, math, datetime, random (no imports, no _private attributes).\n"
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
        tree = check_code(code)

        stdout_lines = []

        def _print(*args, **kwargs):
            stdout_lines.append(" ".join(str(a) for a in args))

        namespace = {
            "__builtins__": dict(_SAFE_BUILTINS, print=_print),
            "json": _JSON, "re": _RE, "math": _MATH, "datetime": _DATETIME, "random": _RANDOM,
            "value": ctx.inputs.get("value"),
            "inputs": dict(ctx.inputs),
            "trigger": dict(ctx.trigger),
            "variables": dict(ctx.variables),
            "result": None,
        }

        error: list = []

        def target():
            try:
                exec(compile(tree, "<code-block>", "exec"), namespace)  # noqa: S102 — see module docstring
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
