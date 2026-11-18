"""Pre-run workflow validation, shared by the editor, the Run button and the
public API / webhook entry points."""
from blocks import registry as block_registry
from connectors.models import Credential
from core.dag import CycleError, topo_sort


def validate_workflow(workflow):
    """Pre-run checks surfaced in the editor: unknown blocks, cycles, missing
    credentials, dangling edges."""
    errors, warnings = [], []
    graph = workflow.graph()
    nodes = {n["uid"]: n for n in graph["nodes"]}

    if not nodes:
        errors.append({"code": "empty", "message": "Workflow has no blocks."})
        return {"errors": errors, "warnings": warnings}

    # A blank required credential is fine when Settings provides a default for
    # that capability (the engine falls back to it at run time).
    user_settings = getattr(workflow.user, "aiflow_settings", None)
    defaults = (user_settings.defaults or {}) if user_settings else {}
    default_for = {"chat": defaults.get("default_chat_credential"),
                   "embed": defaults.get("default_embed_credential")}

    for n in graph["nodes"]:
        spec = block_registry.REGISTRY.get(n["type"])
        if not spec:
            errors.append(
                {"code": "unknown_block", "node": n["uid"], "message": f"Unknown block type: {n['type']}"}
            )
            continue
        for field in spec.spec()["config"]:
            if field.get("type") != "credential":
                continue
            cred_id = (n.get("config") or {}).get(field["key"])
            fallback = default_for.get(field.get("capability"))
            if not cred_id and fallback and Credential.objects.filter(id=fallback, user=workflow.user).exists():
                continue
            if field.get("required") and not cred_id:
                errors.append(
                    {
                        "code": "missing_credential",
                        "node": n["uid"],
                        "message": f"{n.get('name') or spec.label}: select a credential for “{field['label']}”.",
                    }
                )
            elif cred_id and not Credential.objects.filter(id=cred_id, user=workflow.user).exists():
                errors.append(
                    {
                        "code": "missing_credential",
                        "node": n["uid"],
                        "message": f"{n.get('name') or spec.label}: credential no longer exists — pick another.",
                    }
                )

    for e in graph["edges"]:
        if e["source"] not in nodes or e["target"] not in nodes:
            warnings.append({"code": "dangling_edge", "message": f"Edge {e['uid']} references a missing block."})

    try:
        topo_sort(list(nodes.keys()), graph["edges"])
    except CycleError:
        errors.append({"code": "cycle", "message": "Workflow contains a cycle — use the Loop block for iteration."})

    has_output = any(n["type"] == "output" for n in graph["nodes"])
    if not has_output:
        warnings.append({"code": "no_output", "message": "No Output block: the run will finish with empty outputs."})

    return {"errors": errors, "warnings": warnings}
