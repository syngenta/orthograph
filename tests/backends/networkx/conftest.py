"""Shared fixtures for NetworkX backend tests."""

import networkx as nx
import pytest

from orthograph.graph_profile.models import RelationshipTypeProfile
from orthograph.profile import inspect_networkx


@pytest.fixture()
def zero_degree_relationship() -> RelationshipTypeProfile:
    """Inspect an exact shape with a zero-degree source and an unrelated target."""
    graph: nx.MultiDiGraph[str] = nx.MultiDiGraph()
    graph.add_node("op1", __label__="Operation", uid="op1", kind="producer")
    graph.add_node("op2", __label__="Operation", uid="op2", kind="producer")
    graph.add_node("s1", __label__="Sample", uid="s1", kind="output")
    graph.add_edge("op1", "s1", __label__="HAS_OUTPUT", weight=7)
    graph.add_node("city", __label__="City")
    graph.add_edge("op2", "city", __label__="HAS_OUTPUT", weight=99)
    return inspect_networkx(graph, value_counts_top_n=10).rel_type_profiles[
        "Operation:HAS_OUTPUT:Sample"
    ]
