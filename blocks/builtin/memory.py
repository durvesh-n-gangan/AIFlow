import json

from ..base import Block, cfg, inp, outp, register
from ..context import BlockError


@register
class MemoryBlock(Block):
    key = "memory"
    label = "Memory"
    category = "Data"
    description = "A persistent buffer (per user + key) for conversation history or rolling context across runs."
    icon = "◷"
    inputs = [inp("value", "any", required=False)]
    outputs = [outp("history", "list"), outp("text", "text")]
    config = [
        cfg("action", "select", "Action", default="append", options=[
            {"value": "append", "label": "Append value, then read"},
            {"value": "read", "label": "Read only"},
            {"value": "clear", "label": "Clear"},
        ]),
        cfg("key", "text", "Memory key", default="default",
            help="Buffers are stored per user — same key across pipelines shares one buffer."),
        cfg("max_items", "number", "Keep last N items", default=20, min=1, max=200),
    ]

    def run(self, ctx):
        if ctx.services.memory is None:
            raise BlockError("Memory service unavailable.")
        action = ctx.config.get("action") or "append"
        key = (ctx.conf("key") or "default").strip() or "default"
        max_items = int(ctx.config.get("max_items") or 20)
        value = ctx.inputs.get("value")
        if action == "append" and value is None:
            action = "read"
        history = ctx.services.memory(action, key, value, max_items) or []
        text = "\n".join(h if isinstance(h, str) else json.dumps(h, default=str) for h in history)
        return {"history": history, "text": text}
