"""{{ variable }} interpolation used across block configs and prompts.

Resolution order (first hit wins):
  1. ``input.<port>``   — the node's resolved input values
  2. ``trigger.<key>``  — the run's trigger payload / run inputs
  3. ``var.<name>`` or bare ``<name>`` — workflow variables, then global variables
Dotted paths walk into dicts/lists (numeric segments index lists).
Unresolvable references are left as-is so problems are visible, not silent.
"""
import json
import re

_PATTERN = re.compile(r"\{\{\s*([\w\.\-]+)\s*\}\}")


def _walk(value, path):
    for seg in path:
        if isinstance(value, dict):
            if seg not in value:
                return None, False
            value = value[seg]
        elif isinstance(value, (list, tuple)):
            try:
                value = value[int(seg)]
            except (ValueError, IndexError):
                return None, False
        else:
            return None, False
    return value, True


def _stringify(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def render(template, *, inputs=None, trigger=None, variables=None):
    if not isinstance(template, str) or "{{" not in template:
        return template
    inputs = inputs or {}
    trigger = trigger or {}
    variables = variables or {}

    def repl(match):
        ref = match.group(1)
        parts = ref.split(".")
        head, rest = parts[0], parts[1:]
        if head == "input":
            value, ok = _walk(inputs, rest)
        elif head == "trigger":
            value, ok = _walk(trigger, rest)
        elif head == "var":
            value, ok = _walk(variables, rest)
        else:
            value, ok = _walk(variables, parts)
            if not ok:
                value, ok = _walk(inputs, parts)
            if not ok:
                value, ok = _walk(trigger, parts)
        return _stringify(value) if ok else match.group(0)

    return _PATTERN.sub(repl, template)


def render_deep(obj, **ctx):
    """Recursively render strings inside dicts/lists."""
    if isinstance(obj, str):
        return render(obj, **ctx)
    if isinstance(obj, dict):
        return {k: render_deep(v, **ctx) for k, v in obj.items()}
    if isinstance(obj, list):
        return [render_deep(v, **ctx) for v in obj]
    return obj
