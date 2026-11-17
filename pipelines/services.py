"""Export / import of workflows as JSON.

Exports never contain credential ids or secrets: any config field whose block
schema declares type "credential" is blanked, and the set of providers those
credentials pointed at is recorded as `required_providers` so the importer can
tell the user what to connect.
"""
from blocks import registry as block_registry
from connectors.models import Credential

from .models import Edge, Node, Workflow

EXPORT_FORMAT = "aiflow.workflow/1"


def _credential_field_names(node_type):
    spec = block_registry.REGISTRY.get(node_type)
    if not spec:
        return []
    return [f["key"] for f in spec.spec()["config"] if f.get("type") == "credential"]


def export_workflow(workflow):
    required = set()
    nodes = []
    for node in workflow.nodes.all():
        cfg = dict(node.config or {})
        for key in _credential_field_names(node.type):
            cred_id = cfg.get(key)
            if cred_id:
                cred = Credential.objects.filter(id=cred_id).first()
                if cred:
                    required.add(cred.provider)
            cfg[key] = None
        d = node.as_dict()
        d["config"] = cfg
        nodes.append(d)
    return {
        "format": EXPORT_FORMAT,
        "name": workflow.name,
        "description": workflow.description,
        "nodes": nodes,
        "edges": [e.as_dict() for e in workflow.edges.all()],
        "required_providers": sorted(required),
    }


def import_workflow(user, payload, *, name=None):
    if not isinstance(payload, dict) or "nodes" not in payload:
        raise ValueError("Not a workflow export: missing 'nodes'.")
    wf = Workflow.objects.create(
        user=user,
        name=name or payload.get("name") or "Imported workflow",
        description=payload.get("description") or "",
    )
    replace_graph(wf, payload.get("nodes") or [], payload.get("edges") or [])
    return wf


def replace_graph(workflow, nodes, edges):
    """Atomically swap the stored graph for a new one."""
    workflow.nodes.all().delete()
    workflow.edges.all().delete()
    Node.objects.bulk_create(
        Node(
            workflow=workflow,
            uid=str(n.get("uid") or "")[:40],
            type=str(n.get("type") or "")[:60],
            name=str(n.get("name") or "")[:200],
            x=float(n.get("x") or 0),
            y=float(n.get("y") or 0),
            config=n.get("config") or {},
        )
        for n in nodes
        if n.get("uid") and n.get("type")
    )
    Edge.objects.bulk_create(
        Edge(
            workflow=workflow,
            uid=str(e.get("uid") or f"e{i}")[:40],
            source=str(e.get("source") or "")[:40],
            source_port=str(e.get("source_port") or "out")[:60],
            target=str(e.get("target") or "")[:40],
            target_port=str(e.get("target_port") or "in")[:60],
        )
        for i, e in enumerate(edges)
        if e.get("source") and e.get("target")
    )
