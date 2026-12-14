import pytest

from core.dag import CycleError, topo_sort, upstream_map


def test_upstream_map_groups_by_target_port():
    edges = [
        {"source": "a", "source_port": "text", "target": "b", "target_port": "prompt"},
        {"source": "c", "source_port": "value", "target": "b", "target_port": "context"},
    ]
    up = upstream_map(edges)
    assert up["b"] == {"prompt": [("a", "text")], "context": [("c", "value")]}


def test_upstream_map_many_sources_same_port():
    edges = [
        {"source": "a", "source_port": "x", "target": "m", "target_port": "value"},
        {"source": "b", "source_port": "y", "target": "m", "target_port": "value"},
    ]
    assert upstream_map(edges)["m"] == {"value": [("a", "x"), ("b", "y")]}


def test_upstream_map_unknown_target_is_empty():
    assert upstream_map([]).get("zzz", {}) == {}


def test_topo_sort_orders_and_detects_cycles():
    assert topo_sort(["a", "b", "c"], [("a", "b"), ("b", "c")]) == ["a", "b", "c"]
    with pytest.raises(CycleError):
        topo_sort(["a", "b"], [("a", "b"), ("b", "a")])


def test_topo_sort_ignores_edges_to_unknown_nodes():
    assert topo_sort(["a"], [{"source": "a", "target": "ghost"}]) == ["a"]
