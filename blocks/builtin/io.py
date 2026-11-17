"""Input / Output blocks — they define the pipeline's external contract.

The Input block's `fields` config doubles as the run-form schema (browser
mode) and the API schema (API mode). The engine collects every Output block's
value into the run's `outputs` dict.
"""
from ..base import Block, cfg, outp, inp, register
from ..context import BlockError


@register
class InputBlock(Block):
    key = "input"
    label = "Input"
    category = "Input / Output"
    description = "Declares the pipeline's inputs. Each field becomes an output port and a form/API field."
    icon = "▷"
    dynamic_ports = True
    inputs = []
    outputs = [outp("value", "any")]
    config = [
        cfg("fields", "fields", "Input fields",
            default=[{"key": "value", "type": "text", "label": "Value", "required": True, "default": ""}],
            help="Each field appears in the run form / API schema and as an output port."),
    ]

    @classmethod
    def runtime_outputs(cls, config):
        fields = (config or {}).get("fields") or []
        ports = [outp(f.get("key") or "value", f.get("type") or "text", f.get("label"))
                 for f in fields if f.get("key")]
        return ports or [outp("value", "text")]

    def run(self, ctx):
        out = {}
        for field in self.runtime_fields(ctx.config):
            key = field["key"]
            value = ctx.trigger.get(key, None)
            if value is None:
                value = field.get("default")
            if value in (None, "") and field.get("required"):
                raise BlockError(f"Missing required input “{key}”.")
            out[key] = _coerce(value, field.get("type") or "text")
        return out

    @staticmethod
    def runtime_fields(config):
        fields = (config or {}).get("fields") or []
        cleaned = [f for f in fields if f.get("key")]
        return cleaned or [{"key": "value", "type": "text", "label": "Value", "required": False}]


def _coerce(value, ftype):
    if value is None:
        return None
    try:
        if ftype == "number":
            return float(value) if "." in str(value) else int(value)
        if ftype == "boolean":
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in ("1", "true", "yes", "on")
        if ftype in ("json", "list") and isinstance(value, str):
            import json

            return json.loads(value)
    except Exception:
        return value
    return value


@register
class OutputBlock(Block):
    key = "output"
    label = "Output"
    category = "Input / Output"
    description = "Marks a value as a pipeline output. Use several for multiple named outputs."
    icon = "◁"
    inputs = [inp("value", "any")]
    outputs = []
    config = [
        cfg("key", "text", "Output name", placeholder="defaults to the block name",
            help="Key under which this value appears in the run's outputs."),
    ]

    def run(self, ctx):
        # The engine reads "value" from this return and files it under the
        # configured key (or the node name).
        return {"value": ctx.inputs.get("value")}

    @staticmethod
    def output_key(node):
        cfg_key = (node.get("config") or {}).get("key")
        return (cfg_key or node.get("name") or "output").strip() or "output"
