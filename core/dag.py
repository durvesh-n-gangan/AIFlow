"""Framework-free DAG helpers for the execution engine."""
from collections import defaultdict, deque


class CycleError(Exception):
    pass


def topo_sort(node_ids, edges):
    """Kahn's algorithm. `edges` is an iterable of (src, dst) pairs or dicts
    with "source"/"target" keys (the graph-snapshot shape).

    Returns node ids in a valid execution order. Raises CycleError on cycles.
    Nodes referenced in edges but absent from node_ids are ignored.
    """
    node_ids = list(node_ids)
    known = set(node_ids)
    indeg = {n: 0 for n in node_ids}
    out = defaultdict(list)
    for e in edges:
        if isinstance(e, dict):
            src, dst = e.get("source"), e.get("target")
        else:
            src, dst = e
        if src not in known or dst not in known:
            continue
        out[src].append(dst)
        indeg[dst] += 1
    queue = deque([n for n in node_ids if indeg[n] == 0])
    order = []
    while queue:
        n = queue.popleft()
        order.append(n)
        for m in out[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                queue.append(m)
    if len(order) != len(node_ids):
        cyclic = sorted(set(node_ids) - set(order))
        raise CycleError(f"Pipeline graph contains a cycle involving: {', '.join(cyclic)}")
    return order


def upstream_map(edges):
    """target -> {target_port: [(source, source_port), ...]} in edge order.

    This is the shape the engine consumes when gathering a node's inputs:
    several wires landing on the same port become a list for ``many`` ports.
    """
    up = defaultdict(lambda: defaultdict(list))
    for e in edges:
        up[e["target"]][e.get("target_port", "in")].append((e["source"], e.get("source_port", "out")))
    return {target: dict(ports) for target, ports in up.items()}
