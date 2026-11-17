"""Block framework.

A block is a class with declarative `inputs`, `outputs`, `config` and a
`run(ctx)` method returning {output_port: value}. Registering a block makes it
appear in the editor palette automatically — the config panel UI is generated
from the schema, so new blocks need zero frontend work.

Port types (drive wire-compatibility checks + colors in the editor):
    text · number · boolean · json · list · file · image · any
"""

PORT_TYPES = ("text", "number", "boolean", "json", "list", "file", "image", "any")

# Config field types the editor knows how to render:
#   text, textarea, number, checkbox, select, json, keyvalue,
#   credential (provider key picker), model (free text w/ suggestions),
#   kb (knowledge base picker), workflow (sub-workflow picker),
#   fields (input-schema designer), routes (router branch list),
#   tools (agent tool designer), agents (inline agent list)
CONFIG_TYPES = (
    "text", "textarea", "number", "checkbox", "select", "json", "keyvalue",
    "credential", "model", "kb", "workflow", "fields", "routes", "tools", "agents",
)


def inp(key, type="any", label=None, required=True, many=False):
    """Declare an input port. many=True gathers a list when several wires land."""
    return {"key": key, "type": type, "label": label or key.replace("_", " ").title(),
            "required": required, "many": many}


def outp(key, type="any", label=None):
    return {"key": key, "type": type, "label": label or key.replace("_", " ").title()}


def cfg(key, type="text", label=None, default=None, required=False, **extra):
    field = {"key": key, "type": type, "label": label or key.replace("_", " ").title(),
             "default": default, "required": required}
    field.update(extra)  # options, placeholder, help, rows, capability, min, max...
    return field


# Advanced fields every block gets (read directly by the engine).
UNIVERSAL_CONFIG = [
    cfg("_retries", "number", "Retries on failure", default=0, min=0, max=5, advanced=True,
        help="Re-run this block up to N times if it raises an error."),
    cfg("_retry_delay", "number", "Retry delay (s)", default=2, min=0, max=60, advanced=True),
]


class Block:
    key = ""               # registry id, e.g. "llm"
    label = ""             # palette label
    category = "General"   # palette group
    description = ""
    icon = "□"             # single glyph shown on the node
    inputs = []
    outputs = []
    config = []
    dynamic_ports = False  # editor recomputes ports from config (router, input...)

    @classmethod
    def spec(cls):
        return {
            "key": cls.key,
            "label": cls.label,
            "category": cls.category,
            "description": cls.description,
            "icon": cls.icon,
            "inputs": list(cls.inputs),
            "outputs": list(cls.outputs),
            "config": list(cls.config) + UNIVERSAL_CONFIG,
            "dynamic_ports": cls.dynamic_ports,
        }

    # Blocks with dynamic_ports override these so the engine sees the real
    # ports for a concrete node config.
    @classmethod
    def runtime_inputs(cls, config):
        return list(cls.inputs)

    @classmethod
    def runtime_outputs(cls, config):
        return list(cls.outputs)

    def run(self, ctx):  # -> {port: value}
        raise NotImplementedError


REGISTRY = {}


def register(cls):
    if not cls.key:
        raise ValueError(f"{cls.__name__} has no key")
    REGISTRY[cls.key] = cls()
    return cls


_loaded = False


def load_builtin():
    global _loaded
    if _loaded:
        return
    _loaded = True
    from .builtin import agents, code, files, flow, http, io, llm, memory, notify, rag  # noqa: F401


def all_specs():
    load_builtin()
    cats = {}
    for block in REGISTRY.values():
        cats.setdefault(block.category, []).append(block.spec())
    order = ["Input / Output", "AI", "Agents", "Logic", "Data", "Knowledge", "Integrations", "Advanced"]
    return {
        "categories": [
            {"name": name, "blocks": cats.pop(name)} for name in order if name in cats
        ] + [{"name": name, "blocks": specs} for name, specs in sorted(cats.items())],
        "port_types": list(PORT_TYPES),
    }
