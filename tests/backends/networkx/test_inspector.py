"""Tests for NetworkxInspector."""

import networkx as nx
import pytest

from orthograph.backends.networkx.inspector import NetworkxInspector
from orthograph.compare import profile_to_definition
from orthograph.diagnostics.result import ValidationResult
from orthograph.graph_definition.graph_definition import GraphDefinition
from orthograph.graph_definition.models import (
    CardinalitySpec,
    ConditionalCardinality,
    ConditionalRule,
    NodeModel,
    PropMatch,
    RelationshipModel,
)
from orthograph.graph_profile.models import (
    BoundedDistribution,
    CardinalityStats,
    PartitionedCardinalityRow,
    PartitionKey,
    RelationshipTypeProfile,
    RelTypeKey,
)
from orthograph.profile import inspect_networkx


def _make_graph() -> "nx.MultiDiGraph[str]":
    """Helper to create a fresh empty MultiDiGraph."""
    return nx.MultiDiGraph()


def _zero_degree_graph() -> "nx.MultiDiGraph[str]":
    """Build two eligible sources with exact-shape degrees one and zero."""
    graph = _make_graph()
    graph.add_node("op1", __label__="Operation", uid="op1", kind="producer")
    graph.add_node("op2", __label__="Operation", uid="op2", kind="producer")
    graph.add_node("s1", __label__="Sample", uid="s1", kind="output")
    graph.add_edge("op1", "s1", __label__="HAS_OUTPUT", weight=7)
    return graph


def test_cardinality_includes_zero_degree_sources() -> None:
    """Every source-label node contributes to the observed shape's population."""
    profile = inspect_networkx(_zero_degree_graph())
    assert profile.rel_type_profiles[
        "Operation:HAS_OUTPUT:Sample"
    ].source_cardinality_stats == CardinalityStats(
        count=2, min=0, max=1, mean=0.5, variance=0.25
    )


def test_incoming_cardinality_includes_isolated_targets() -> None:
    """An observed shape counts parallel edges and zero-degree target nodes."""
    graph = _zero_degree_graph()
    graph.add_node("s2", __label__="Sample")
    graph.add_edge("op1", "s1", __label__="HAS_OUTPUT")
    graph.add_node("other", __label__="Other")
    graph.add_edge("other", "s2", __label__="HAS_OUTPUT")
    graph.add_edge("op2", "s2", __label__="UNRELATED")
    assert inspect_networkx(graph).rel_type_profiles[
        "Operation:HAS_OUTPUT:Sample"
    ].target_cardinality_stats == CardinalityStats(
        count=2, min=0, max=2, mean=1, variance=1
    )


def _incoming_zero_and_two_comparison() -> ValidationResult:
    """Compare incoming degrees zero and two against an exactly-one declaration."""

    class Operation(NodeModel):
        __label__ = "Operation"

    class Sample(NodeModel):
        __label__ = "Sample"

    class HasOutput(RelationshipModel):
        __label__ = "HAS_OUTPUT"
        __source_label__ = "Operation"
        __target_label__ = "Sample"
        __source_cardinality__ = CardinalitySpec(min=0)
        __target_cardinality__ = CardinalitySpec(min=1, max=1)

    graph = _zero_degree_graph()
    graph.add_node("s2", __label__="Sample")
    graph.add_edge("op2", "s1", __label__="HAS_OUTPUT")
    definition = GraphDefinition(
        name="Incoming", node_types=[Operation, Sample], relationship_types=[HasOutput]
    )
    return profile_to_definition(inspect_networkx(graph), definition)


def test_incoming_zero_and_two_violate_one_through_public_comparison() -> None:
    """Public comparison diagnoses incoming degrees zero and two at the exact shape."""
    result = _incoming_zero_and_two_comparison()
    violations = [i for i in result.issues if i.code == "CARDINALITY_VIOLATION"]
    assert [
        (
            i.entity_id,
            i.context["side"],
            i.context["observed_min"],
            i.context["observed_max"],
        )
        for i in violations
    ] == [("Operation:HAS_OUTPUT:Sample", "target", 0, 2)]


def test_incoming_degree_breach_makes_public_comparison_invalid() -> None:
    """An incoming exactly-one breach invalidates the public comparison result."""
    result = _incoming_zero_and_two_comparison()
    assert not result.is_valid


@pytest.mark.parametrize(
    ("source_cardinality", "expected_addresses"),
    [("1..*", ["Operation:HAS_OUTPUT:Sample"]), ("0..*", [])],
)
def test_zero_degree_public_comparison(
    source_cardinality: str, expected_addresses: list[str]
) -> None:
    """Public inspection exposes zero degrees to constant source-bound checks."""
    definition = _operation_sample_model(source_cardinality)
    result = profile_to_definition(inspect_networkx(_zero_degree_graph()), definition)
    assert [
        issue.entity_id
        for issue in result.issues
        if issue.code == "CARDINALITY_VIOLATION"
    ] == expected_addresses


@pytest.mark.parametrize(
    ("nodes", "edges", "address", "expected"),
    [
        (
            [("p1", "Person"), ("p2", "Person"), ("p3", "Person")],
            [("p1", "p2", "KNOWS")],
            "Person:KNOWS:Person",
            CardinalityStats(count=3, min=0, max=1, mean=1 / 3, variance=2 / 9),
        ),
        (
            [("p1", "Person"), ("p2", "Person")],
            [("p1", "p1", "KNOWS")],
            "Person:KNOWS:Person",
            CardinalityStats(count=2, min=0, max=1, mean=0.5, variance=0.25),
        ),
        (
            [("p1", "Person"), ("p2", "Person")],
            [("p1", "p2", "KNOWS"), ("p1", "p2", "KNOWS")],
            "Person:KNOWS:Person",
            CardinalityStats(count=2, min=0, max=2, mean=1, variance=1),
        ),
        (
            [("p1", "Person"), ("p2", "Person"), ("m", "Movie"), ("c", "City")],
            [("p1", "m", "LIKES"), ("p2", "c", "LIKES"), ("p2", "m", "SEES")],
            "Person:LIKES:Movie",
            CardinalityStats(count=2, min=0, max=1, mean=0.5, variance=0.25),
        ),
        (
            [("p", "Person"), ("m", "Movie"), ("c1", "Company"), ("c2", "Company")],
            [("p", "m", "LIKES"), ("c1", "c2", "LIKES")],
            "Company:LIKES:Company",
            CardinalityStats(count=2, min=0, max=1, mean=0.5, variance=0.25),
        ),
    ],
    ids=[
        "target-only-sources",
        "self-loop",
        "parallel",
        "other-target-and-label",
        "other-source",
    ],
)
def test_cardinality_exact_triple_population(
    nodes: list[tuple[str, str]],
    edges: list[tuple[str, str, str]],
    address: str,
    expected: CardinalityStats,
) -> None:
    """Only exact-triple outgoing edge instances count over all eligible sources."""
    graph = _make_graph()
    for node, label in nodes:
        graph.add_node(node, __label__=label)
    for source, target, label in edges:
        graph.add_edge(source, target, __label__=label)
    stats = inspect_networkx(graph).rel_type_profiles[address].source_cardinality_stats
    assert stats is not None and stats.model_dump() == pytest.approx(
        expected.model_dump()
    )


@pytest.mark.parametrize("self_loop", [False, True])
def test_incoming_equal_labels_and_parallel_self_loops(self_loop: bool) -> None:
    """Equal labels include source-only nodes and count each loop once incoming."""
    graph = _make_graph()
    for node in ("p1", "p2", "isolated"):
        graph.add_node(node, __label__="Person")
    target = "p1" if self_loop else "p2"
    graph.add_edge("p1", target, __label__="KNOWS")
    graph.add_edge("p1", target, __label__="KNOWS")
    stats = (
        inspect_networkx(graph)
        .rel_type_profiles["Person:KNOWS:Person"]
        .target_cardinality_stats
    )
    assert stats is not None and stats.model_dump() == pytest.approx(
        CardinalityStats(count=3, min=0, max=2, mean=2 / 3, variance=8 / 9).model_dump()
    )


def test_zero_degree_preserves_relationship_count(
    zero_degree_relationship: RelationshipTypeProfile,
) -> None:
    """Zero-degree sources do not dilute the exact-triple relationship count."""
    assert zero_degree_relationship.count == 1


def test_zero_degree_preserves_property_present_count(
    zero_degree_relationship: RelationshipTypeProfile,
) -> None:
    """Zero-degree sources do not dilute exact-triple property presence counts."""
    assert zero_degree_relationship.property_profiles["weight"].present_count == 1


def test_zero_degree_preserves_property_total_count(
    zero_degree_relationship: RelationshipTypeProfile,
) -> None:
    """Property totals count exact-triple edges rather than eligible source nodes."""
    assert zero_degree_relationship.property_profiles["weight"].total_count == 1


def test_zero_degree_preserves_property_type_counts(
    zero_degree_relationship: RelationshipTypeProfile,
) -> None:
    """Unrelated endpoint shapes do not contribute to property type counts."""
    assert zero_degree_relationship.property_profiles[
        "weight"
    ].observed_type_counts == {"int": 1}


def test_zero_degree_preserves_property_value_distribution(
    zero_degree_relationship: RelationshipTypeProfile,
) -> None:
    """Unrelated endpoint shapes do not contribute to property value distributions."""
    assert zero_degree_relationship.property_profiles[
        "weight"
    ].value_distribution == BoundedDistribution(count=1, histogram={"7": 1})


@pytest.mark.parametrize("source_cardinality", ["0..*", "1..*"])
@pytest.mark.parametrize("include_nodes", [False, True])
def test_absent_shapes_remain_observed_only(
    source_cardinality: str, include_nodes: bool
) -> None:
    """Absent declared shapes create neither synthetic profiles nor distributions."""
    graph = _zero_degree_graph() if include_nodes else _make_graph()
    graph.remove_edges_from(list(graph.edges(keys=True)))
    profile = inspect_networkx(
        graph, graph_definition=_operation_sample_model(source_cardinality)
    )
    assert profile.rel_type_profiles == {}


@pytest.mark.parametrize("source_cardinality", ["0..*", "1..*"])
def test_absent_optional_shape_comparison_policy(source_cardinality: str) -> None:
    """Absent optional shapes still report missing type, not cardinality findings."""
    graph = _zero_degree_graph()
    graph.remove_edges_from(list(graph.edges(keys=True)))
    result = profile_to_definition(
        inspect_networkx(graph), _operation_sample_model(source_cardinality)
    )
    assert [
        (issue.code, issue.entity_id)
        for issue in result.issues
        if issue.code == "MISSING_REL_TYPE" or issue.code.startswith("CARDINALITY_")
    ] == [("MISSING_REL_TYPE", "Operation:HAS_OUTPUT:Sample")]


def _by_key(
    rows: list[PartitionedCardinalityRow] | None,
) -> dict[str, BoundedDistribution]:
    """Index a partitioned-cardinality row list by ``str(key)``.

    ``PartitionKey`` carries ``dict`` fields and is therefore unhashable, so its
    deterministic display ``str`` is used as the lookup key in tests.
    """
    assert rows is not None
    return {str(row.key): row.stats for row in rows}


def test_inspect_empty_graph():
    g = _make_graph()
    profile = NetworkxInspector().inspect(g)

    assert profile.source == "networkx"
    assert profile.node_type_profiles == {}
    assert profile.rel_type_profiles == {}


def test_inspect_nodes_only():
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice", age=30)
    g.add_node("b", __label__="Movie", title="Inception", year=2010)

    profile = NetworkxInspector().inspect(g)

    assert "Person" in profile.node_type_profiles
    assert "Movie" in profile.node_type_profiles
    assert profile.rel_type_profiles == {}


def test_inspect_node_count():
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")
    g.add_node("b", __label__="Person", name="Bob")
    g.add_node("c", __label__="Person", name="Charlie")
    g.add_node("m1", __label__="Movie", title="X")

    profile = NetworkxInspector().inspect(g)

    assert profile.node_type_profiles["Person"].count == 3
    assert profile.node_type_profiles["Movie"].count == 1


def test_inspect_property_completeness():
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice", age=30, email="a@b.com")
    g.add_node("b", __label__="Person", name="Bob", age=25)
    g.add_node("c", __label__="Person", name="Charlie")

    profile = NetworkxInspector().inspect(g)
    props = profile.node_type_profiles["Person"].property_profiles

    assert props["name"].present_count == 3
    assert props["name"].total_count == 3
    assert props["name"].completeness == 1.0

    assert props["age"].present_count == 2
    assert props["age"].total_count == 3

    assert props["email"].present_count == 1
    assert props["email"].total_count == 3
    assert props["email"].completeness == pytest.approx(1 / 3)


def test_inspect_property_types():
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice", age=30)
    g.add_node("b", __label__="Person", name="Bob", age=25)

    profile = NetworkxInspector().inspect(g)
    props = profile.node_type_profiles["Person"].property_profiles

    assert "str" in props["name"].observed_types
    assert "int" in props["age"].observed_types


def test_inspect_explicit_null_not_present():
    """An explicit ``None`` value is not counted as present."""
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice", nickname="Al")
    g.add_node("b", __label__="Person", name="Bob", nickname=None)
    g.add_node("c", __label__="Person", name="Charlie", nickname=None)

    profile = NetworkxInspector().inspect(g)
    props = profile.node_type_profiles["Person"].property_profiles

    # nickname is set on all three but null on two → only one is present.
    assert props["nickname"].present_count == 1
    assert props["nickname"].total_count == 3
    # null values contribute no observed type.
    assert props["nickname"].observed_types == ["str"]


def test_inspect_constraint_required_is_none():
    """NetworkX has no DB constraints → constraint_required is None."""
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")

    profile = NetworkxInspector().inspect(g)
    name = profile.node_type_profiles["Person"].property_profiles["name"]
    assert name.constraint_required is None


def test_inspect_relationships():
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")
    g.add_node("m1", __label__="Movie", title="X")
    g.add_node("m2", __label__="Movie", title="Y")
    g.add_edge("a", "m1", __label__="ACTED_IN", role="Lead")
    g.add_edge("a", "m2", __label__="ACTED_IN", role="Extra")
    g.add_edge("a", "m1", __label__="DIRECTED")

    profile = NetworkxInspector().inspect(g)

    acted_in = str(
        RelTypeKey(source_label="Person", label="ACTED_IN", target_label="Movie")
    )
    directed = str(
        RelTypeKey(source_label="Person", label="DIRECTED", target_label="Movie")
    )
    assert acted_in in profile.rel_type_profiles
    assert directed in profile.rel_type_profiles
    assert profile.rel_type_profiles[acted_in].count == 2
    assert profile.rel_type_profiles[directed].count == 1


def test_inspect_rel_source_target_labels():
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")
    g.add_node("m1", __label__="Movie", title="X")
    g.add_edge("a", "m1", __label__="ACTED_IN", role="Lead")

    profile = NetworkxInspector().inspect(g)
    acted_in = str(
        RelTypeKey(source_label="Person", label="ACTED_IN", target_label="Movie")
    )
    rel = profile.rel_type_profiles[acted_in]

    assert rel.source_label == "Person"
    assert rel.target_label == "Movie"


def test_inspect_distinct_profile_per_endpoint_shape():
    """Same label, different endpoints → two distinct, un-blended profiles (E50.4)."""
    g = _make_graph()
    # Person-KNOWS->Person (3 edges from p1) and Company-KNOWS->Company (1 edge).
    g.add_node("p1", __label__="Person", name="Alice")
    g.add_node("p2", __label__="Person", name="Bob")
    g.add_node("p3", __label__="Person", name="Cara")
    g.add_node("p4", __label__="Person", name="Dan")
    g.add_node("c1", __label__="Company", name="Acme")
    g.add_node("c2", __label__="Company", name="Globex")
    g.add_edge("p1", "p2", __label__="KNOWS", weight=1)
    g.add_edge("p1", "p3", __label__="KNOWS", weight=2)
    g.add_edge("p1", "p4", __label__="KNOWS", weight=3)
    g.add_edge("c1", "c2", __label__="KNOWS", weight=9)

    profile = NetworkxInspector().inspect(g)
    person = str(
        RelTypeKey(source_label="Person", label="KNOWS", target_label="Person")
    )
    company = str(
        RelTypeKey(source_label="Company", label="KNOWS", target_label="Company")
    )

    # Two distinct profiles, one per endpoint shape.
    assert profile.relationship_types == {person, company}

    # Counts are NOT blended.
    assert profile.rel_type_profiles[person].count == 3
    assert profile.rel_type_profiles[company].count == 1

    # cardinality_stats are NOT blended (Person side: one source with degree 3).
    person_stats = profile.rel_type_profiles[person].source_cardinality_stats
    company_stats = profile.rel_type_profiles[company].source_cardinality_stats
    assert person_stats is not None
    assert person_stats.max == 3
    assert company_stats is not None
    assert company_stats.max == 1

    # property_profiles are NOT blended (Person 'weight' present 3×, Company 1×).
    assert (
        profile.rel_type_profiles[person].property_profiles["weight"].present_count == 3
    )
    assert (
        profile.rel_type_profiles[company].property_profiles["weight"].present_count
        == 1
    )

    # Scalar endpoints are correct on each.
    assert profile.rel_type_profiles[person].source_label == "Person"
    assert profile.rel_type_profiles[person].target_label == "Person"
    assert profile.rel_type_profiles[company].source_label == "Company"
    assert profile.rel_type_profiles[company].target_label == "Company"


def test_inspect_single_shape_one_profile_regression():
    """A graph with only one endpoint shape still yields one profile (regression)."""
    g = _make_graph()
    g.add_node("p1", __label__="Person", name="Alice")
    g.add_node("p2", __label__="Person", name="Bob")
    g.add_edge("p1", "p2", __label__="KNOWS")

    profile = NetworkxInspector().inspect(g)
    person = str(
        RelTypeKey(source_label="Person", label="KNOWS", target_label="Person")
    )
    assert profile.relationship_types == {person}
    assert profile.rel_type_profiles[person].count == 1


def test_inspect_edge_with_unlabelled_endpoint_skipped():
    """An edge whose endpoint lacks __label__ cannot form a triple → skipped."""
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")
    g.add_node("b")  # no __label__
    g.add_edge("a", "b", __label__="KNOWS")

    profile = NetworkxInspector().inspect(g)
    # No valid identity triple → no relationship profile.
    assert profile.rel_type_profiles == {}


def test_inspect_cardinality_stats():
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")
    g.add_node("b", __label__="Person", name="Bob")
    g.add_node("m1", __label__="Movie", title="X")
    g.add_node("m2", __label__="Movie", title="Y")
    g.add_node("m3", __label__="Movie", title="Z")
    # Alice -> 3 movies, Bob -> 1 movie
    g.add_edge("a", "m1", __label__="ACTED_IN")
    g.add_edge("a", "m2", __label__="ACTED_IN")
    g.add_edge("a", "m3", __label__="ACTED_IN")
    g.add_edge("b", "m1", __label__="ACTED_IN")

    profile = NetworkxInspector().inspect(g)
    acted_in = str(
        RelTypeKey(source_label="Person", label="ACTED_IN", target_label="Movie")
    )
    stats = profile.rel_type_profiles[acted_in].source_cardinality_stats

    assert stats is not None
    assert stats.min == 1
    assert stats.max == 3
    assert stats.mean == pytest.approx(2.0)
    assert stats.count == 2


def test_inspect_full_graph():
    g = _make_graph()
    # Nodes
    g.add_node("a", __label__="Person", name="Alice", age=30)
    g.add_node("b", __label__="Person", name="Bob", age=25)
    g.add_node("m1", __label__="Movie", title="Inception", year=2010)
    g.add_node("m2", __label__="Movie", title="Matrix", year=1999)
    g.add_node("c1", __label__="City", name="London")
    # Edges
    g.add_edge("a", "m1", __label__="ACTED_IN", role="Cobb")
    g.add_edge("a", "m2", __label__="ACTED_IN", role="Trinity")
    g.add_edge("b", "m1", __label__="ACTED_IN", role="Arthur")
    g.add_edge("a", "m1", __label__="DIRECTED")
    g.add_edge("a", "c1", __label__="LIVES_IN")

    profile = NetworkxInspector().inspect(g)

    # Node profiles
    assert set(profile.node_labels) == {"Person", "Movie", "City"}
    assert profile.node_type_profiles["Person"].count == 2
    assert profile.node_type_profiles["Movie"].count == 2
    assert profile.node_type_profiles["City"].count == 1

    # Relationship profiles
    acted_in = str(
        RelTypeKey(source_label="Person", label="ACTED_IN", target_label="Movie")
    )
    directed = str(
        RelTypeKey(source_label="Person", label="DIRECTED", target_label="Movie")
    )
    lives_in = str(
        RelTypeKey(source_label="Person", label="LIVES_IN", target_label="City")
    )
    assert set(profile.relationship_types) == {acted_in, directed, lives_in}
    assert profile.rel_type_profiles[acted_in].count == 3
    assert profile.rel_type_profiles[directed].count == 1
    assert profile.rel_type_profiles[lives_in].count == 1

    # Property profile on relationships
    acted_in_props = profile.rel_type_profiles[acted_in].property_profiles
    assert "role" in acted_in_props
    assert acted_in_props["role"].present_count == 3

    # Cardinality
    acted_in_stats = profile.rel_type_profiles[acted_in].source_cardinality_stats
    assert acted_in_stats is not None
    assert acted_in_stats.min == 1  # Bob has 1
    assert acted_in_stats.max == 2  # Alice has 2


# --- value_distribution ---


def test_inspect_value_distribution_low_cardinality():
    """Low-cardinality property: full histogram, sample_complete=True."""
    g = _make_graph()
    g.add_node("a", __label__="Person", status="active")
    g.add_node("b", __label__="Person", status="inactive")
    g.add_node("c", __label__="Person", status="active")
    g.add_node("d", __label__="Person", status="active")

    profile = NetworkxInspector().inspect(g)
    dist = (
        profile.node_type_profiles["Person"]
        .property_profiles["status"]
        .value_distribution
    )

    assert dist is not None
    assert dist.sample_complete is True
    assert dist.histogram == {"active": 3, "inactive": 1}
    assert dist.count == 4
    assert dist.other_count == 0


def test_inspect_value_distribution_high_cardinality_truncated():
    """High-cardinality property (> top_n distinct) is truncated."""
    g = _make_graph()
    # 15 distinct values — exceeds the default top_n of 10
    for i in range(15):
        g.add_node(str(i), __label__="Item", uid=f"uid-{i:03d}")

    profile = NetworkxInspector().inspect(g)
    dist = (
        profile.node_type_profiles["Item"].property_profiles["uid"].value_distribution
    )

    assert dist is not None
    assert dist.sample_complete is False
    assert dist.limit == 10  # default VALUE_COUNTS_TOP_N
    assert len(dist.histogram) == 10  # type: ignore[arg-type]
    assert dist.other_count == 5  # 15 - 10 remaining


def test_inspect_value_distribution_top_n_none_disables():
    """top_n=None disables value_distribution entirely."""
    g = _make_graph()
    g.add_node("a", __label__="X", val=1)
    g.add_node("b", __label__="X", val=2)

    profile = NetworkxInspector(value_counts_top_n=None).inspect(g)
    props = profile.node_type_profiles["X"].property_profiles
    dist = props["val"].value_distribution

    assert dist is None


def test_inspect_value_distribution_top_n_zero_disables():
    """top_n=0 disables value_distribution."""
    g = _make_graph()
    g.add_node("a", __label__="X", val=1)

    profile = NetworkxInspector(value_counts_top_n=0).inspect(g)
    props = profile.node_type_profiles["X"].property_profiles
    dist = props["val"].value_distribution

    assert dist is None


def test_inspect_value_distribution_null_values_excluded():
    """Null values are excluded from the histogram."""
    g = _make_graph()
    g.add_node("a", __label__="X", colour="red")
    g.add_node("b", __label__="X", colour=None)
    g.add_node("c", __label__="X", colour="blue")

    profile = NetworkxInspector().inspect(g)
    dist = (
        profile.node_type_profiles["X"].property_profiles["colour"].value_distribution
    )

    assert dist is not None
    assert "red" in (dist.histogram or {})
    assert "blue" in (dist.histogram or {})
    assert None not in (dist.histogram or {})
    assert dist.count == 2  # only non-null


# --- observed_type_counts ---


def test_inspect_observed_type_counts_single_type():
    """A uniformly-typed property reports one type key with the full count."""
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")
    g.add_node("b", __label__="Person", name="Bob")
    g.add_node("c", __label__="Person", name="Charlie")

    profile = NetworkxInspector().inspect(g)
    name = profile.node_type_profiles["Person"].property_profiles["name"]

    assert name.observed_type_counts == {"str": 3}


def test_inspect_observed_type_counts_mixed_type_split():
    """A mixed-type property reports the exact per-type split (int vs float)."""
    g = _make_graph()
    # 3 ints, 1 float on the same property.
    g.add_node("a", __label__="Reading", value=1)
    g.add_node("b", __label__="Reading", value=2)
    g.add_node("c", __label__="Reading", value=3)
    g.add_node("d", __label__="Reading", value=4.5)

    profile = NetworkxInspector().inspect(g)
    value = profile.node_type_profiles["Reading"].property_profiles["value"]

    assert value.observed_type_counts == {"int": 3, "float": 1}


def test_inspect_observed_type_counts_subset_of_observed_types():
    """ADR-035 §3: set(observed_type_counts) ⊆ set(observed_types)."""
    g = _make_graph()
    g.add_node("a", __label__="Reading", value=1)
    g.add_node("b", __label__="Reading", value=4.5)

    profile = NetworkxInspector().inspect(g)
    value = profile.node_type_profiles["Reading"].property_profiles["value"]

    assert set(value.observed_type_counts) <= set(value.observed_types)


def test_inspect_observed_type_counts_reconciliation_invariant():
    """ADR-035 §2: sum(type counts) == value_distribution.count == present_count."""
    g = _make_graph()
    g.add_node("a", __label__="Reading", value=1)
    g.add_node("b", __label__="Reading", value=2)
    g.add_node("c", __label__="Reading", value=4.5)
    g.add_node("d", __label__="Reading")  # value absent → not present

    profile = NetworkxInspector().inspect(g)
    value = profile.node_type_profiles["Reading"].property_profiles["value"]

    total = sum(value.observed_type_counts.values())
    assert value.value_distribution is not None
    assert total == value.value_distribution.count == value.present_count == 3


def test_inspect_observed_type_counts_null_values_excluded():
    """An explicit ``None`` contributes no type count (parity with present_count)."""
    g = _make_graph()
    g.add_node("a", __label__="Person", nickname="Al")
    g.add_node("b", __label__="Person", nickname=None)

    profile = NetworkxInspector().inspect(g)
    nickname = profile.node_type_profiles["Person"].property_profiles["nickname"]

    assert nickname.observed_type_counts == {"str": 1}


def test_inspect_observed_type_counts_on_relationships():
    """Relationship properties carry type counts too."""
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")
    g.add_node("m1", __label__="Movie", title="X")
    g.add_node("m2", __label__="Movie", title="Y")
    g.add_edge("a", "m1", __label__="ACTED_IN", role="Lead")
    g.add_edge("a", "m2", __label__="ACTED_IN", role="Extra")

    profile = NetworkxInspector().inspect(g)
    acted_in = str(
        RelTypeKey(source_label="Person", label="ACTED_IN", target_label="Movie")
    )
    role = profile.rel_type_profiles[acted_in].property_profiles["role"]

    assert role.observed_type_counts == {"str": 2}


def test_inspect_observed_type_counts_disabled_when_top_n_none():
    """top_n=None disables the value scan ⇒ observed_type_counts == {} (ADR-035 §1)."""
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")

    profile = NetworkxInspector(value_counts_top_n=None).inspect(g)
    name = profile.node_type_profiles["Person"].property_profiles["name"]

    assert name.observed_type_counts == {}
    assert name.value_distribution is None


def test_inspect_observed_type_counts_disabled_when_top_n_zero():
    """top_n=0 disables the value scan ⇒ observed_type_counts == {}."""
    g = _make_graph()
    g.add_node("a", __label__="Person", name="Alice")

    profile = NetworkxInspector(value_counts_top_n=0).inspect(g)
    name = profile.node_type_profiles["Person"].property_profiles["name"]

    assert name.observed_type_counts == {}


# --- partitioned_cardinality ---


def _operation_sample_model(
    source_cardinality: ConditionalCardinality | CardinalitySpec | str,
) -> GraphDefinition:
    """Build the ADR-029 Operation -[HAS_OUTPUT]-> Sample model.

    Both endpoints are discriminated by ``kind``; the HAS_OUTPUT source side
    carries the supplied cardinality (constant or conditional).
    """

    class Operation(NodeModel):
        __label__ = "Operation"
        __uid_field__ = "uid"
        uid: str
        kind: str

    class Sample(NodeModel):
        __label__ = "Sample"
        __uid_field__ = "uid"
        uid: str
        kind: str

    class HasOutput(RelationshipModel):
        __label__ = "HAS_OUTPUT"
        __source_label__ = "Operation"
        __target_label__ = "Sample"
        __source_cardinality__ = source_cardinality
        __target_cardinality__ = "0..*"

    return GraphDefinition(
        name="OperationSample",
        node_types=[Operation, Sample],
        relationship_types=[HasOutput],
    )


def _deciding_conditional() -> ConditionalCardinality:
    """The ADR-029 deciding scenario: subsampling→subsampling is 1..2."""
    return ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "subsampling"}),
                target=PropMatch({"kind": "subsampling"}),
                spec=CardinalitySpec(min=1, max=2),
            ),
        ),
        default="0..*",
    )


def test_inspect_partitioned_cardinality_deciding_scenario():
    """The deciding scenario yields the two expected partitions with correct degrees.

    op1 (subsampling) -> 2 subsampling Samples (s1, s2) and 1 nothing Sample (s3),
    so the (subsampling, subsampling) partition has degree 2 and the
    (subsampling, nothing) partition has degree 1.
    """
    gd = _operation_sample_model(_deciding_conditional())
    g = _make_graph()
    g.add_node("op1", __label__="Operation", uid="op1", kind="subsampling")
    g.add_node("s1", __label__="Sample", uid="s1", kind="subsampling")
    g.add_node("s2", __label__="Sample", uid="s2", kind="subsampling")
    g.add_node("s3", __label__="Sample", uid="s3", kind="nothing")
    g.add_edge("op1", "s1", __label__="HAS_OUTPUT")
    g.add_edge("op1", "s2", __label__="HAS_OUTPUT")
    g.add_edge("op1", "s3", __label__="HAS_OUTPUT")

    profile = NetworkxInspector().inspect(g, graph_definition=gd)
    has_output = str(
        RelTypeKey(source_label="Operation", label="HAS_OUTPUT", target_label="Sample")
    )
    partitions = profile.rel_type_profiles[has_output].source_partitioned_cardinality

    assert partitions is not None
    sub_sub = PartitionKey(
        source={"kind": "subsampling"}, target={"kind": "subsampling"}
    )
    sub_nothing = PartitionKey(
        source={"kind": "subsampling"}, target={"kind": "nothing"}
    )
    by_key = _by_key(partitions)
    assert set(by_key) == {str(sub_sub), str(sub_nothing)}

    assert by_key[str(sub_sub)].min == 2
    assert by_key[str(sub_sub)].max == 2
    assert by_key[str(sub_sub)].count == 1

    assert by_key[str(sub_nothing)].min == 1
    assert by_key[str(sub_nothing)].max == 1
    assert by_key[str(sub_nothing)].count == 1


def test_inspect_partitioned_cardinality_constant_is_none():
    """A relationship with constant cardinality leaves partitioned_cardinality None."""
    gd = _operation_sample_model("0..*")
    g = _make_graph()
    g.add_node("op1", __label__="Operation", uid="op1", kind="subsampling")
    g.add_node("s1", __label__="Sample", uid="s1", kind="subsampling")
    g.add_edge("op1", "s1", __label__="HAS_OUTPUT")

    profile = NetworkxInspector().inspect(g, graph_definition=gd)
    has_output = str(
        RelTypeKey(source_label="Operation", label="HAS_OUTPUT", target_label="Sample")
    )
    rel = profile.rel_type_profiles[has_output]

    assert rel.source_partitioned_cardinality is None
    assert rel.target_partitioned_cardinality is None
    # The simple aggregate is still gathered.
    assert rel.source_cardinality_stats is not None


def test_inspect_partitioned_cardinality_without_definition_is_none():
    """Without a GraphDefinition the breakdown is not computed (graceful None)."""
    g = _make_graph()
    g.add_node("op1", __label__="Operation", uid="op1", kind="subsampling")
    g.add_node("s1", __label__="Sample", uid="s1", kind="subsampling")
    g.add_edge("op1", "s1", __label__="HAS_OUTPUT")

    profile = NetworkxInspector().inspect(g)

    has_output = str(
        RelTypeKey(source_label="Operation", label="HAS_OUTPUT", target_label="Sample")
    )
    rel = profile.rel_type_profiles[has_output]
    assert rel.source_partitioned_cardinality is None
    assert rel.target_partitioned_cardinality is None


def test_inspect_partitioned_cardinality_zero_output_partition_absent():
    """An Operation with no outputs of a declared pair leaves that partition absent.

    Only observed (src_kind, tgt_kind) pairs become partitions; the missing-partition
    convention (matching the in-memory ``observed.get(partition, 0)``) treats an
    unobserved declared pair as degree 0 at comparison time, so the inspector need
    not synthesise zero-degree partitions.
    """
    gd = _operation_sample_model(_deciding_conditional())
    g = _make_graph()
    # op1 only produces subsampling outputs -> no (subsampling, nothing) partition.
    g.add_node("op1", __label__="Operation", uid="op1", kind="subsampling")
    g.add_node("s1", __label__="Sample", uid="s1", kind="subsampling")
    g.add_node("s2", __label__="Sample", uid="s2", kind="subsampling")
    g.add_edge("op1", "s1", __label__="HAS_OUTPUT")
    g.add_edge("op1", "s2", __label__="HAS_OUTPUT")

    profile = NetworkxInspector().inspect(g, graph_definition=gd)
    has_output = str(
        RelTypeKey(source_label="Operation", label="HAS_OUTPUT", target_label="Sample")
    )
    partitions = profile.rel_type_profiles[has_output].source_partitioned_cardinality

    assert partitions is not None
    sub_sub = PartitionKey(
        source={"kind": "subsampling"}, target={"kind": "subsampling"}
    )
    by_key = _by_key(partitions)
    assert set(by_key) == {str(sub_sub)}
    assert by_key[str(sub_sub)].min == 2
    assert by_key[str(sub_sub)].max == 2


def test_inspect_partitioned_cardinality_target_side():
    """A target-side conditional partitions a target's incoming edges by source kind.

    Symmetric to the source side: the partition key is still
    (source-label node kind, target-label node kind) per the absolute convention
    (ADR-032 §1a); the counted degree is the target node's incoming degree.
    """

    class Producer(NodeModel):
        __label__ = "Producer"
        __uid_field__ = "uid"
        uid: str
        kind: str

    class Artifact(NodeModel):
        __label__ = "Artifact"
        __uid_field__ = "uid"
        uid: str
        kind: str

    card = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "assembler"}),
                target=PropMatch({"kind": "final"}),
                spec=CardinalitySpec(min=2, max=2),
            ),
        ),
        default="0..*",
    )

    class Produces(RelationshipModel):
        __label__ = "PRODUCES"
        __source_label__ = "Producer"
        __target_label__ = "Artifact"
        __target_cardinality__ = card

    gd = GraphDefinition(
        name="ProducerArtifact",
        node_types=[Producer, Artifact],
        relationship_types=[Produces],
    )
    g = _make_graph()
    g.add_node("p1", __label__="Producer", uid="p1", kind="assembler")
    g.add_node("p2", __label__="Producer", uid="p2", kind="assembler")
    g.add_node("a1", __label__="Artifact", uid="a1", kind="final")
    g.add_edge("p1", "a1", __label__="PRODUCES")
    g.add_edge("p2", "a1", __label__="PRODUCES")

    profile = NetworkxInspector().inspect(g, graph_definition=gd)
    produces = str(
        RelTypeKey(source_label="Producer", label="PRODUCES", target_label="Artifact")
    )
    rtp = profile.rel_type_profiles[produces]
    partitions = rtp.target_partitioned_cardinality

    assert partitions is not None
    # A target-side-only conditional leaves the source-side breakdown None.
    assert rtp.source_partitioned_cardinality is None
    assembler_final = PartitionKey(
        source={"kind": "assembler"}, target={"kind": "final"}
    )
    by_key = _by_key(partitions)
    assert set(by_key) == {str(assembler_final)}
    # a1 has 2 incoming edges from assembler producers.
    assert by_key[str(assembler_final)].min == 2
    assert by_key[str(assembler_final)].max == 2
    assert by_key[str(assembler_final)].count == 1


def test_inspect_partitioned_cardinality_both_sides():
    """A relationship conditional on BOTH endpoints populates both breakdowns (E41.7).

    op1 (assembler) -[MAKES]-> a1 (final), a2 (final).  The source side counts
    op1's outgoing degree by (src_kind, tgt_kind); the target side counts each
    artifact's incoming degree by the same absolute pair.  Both breakdowns must
    be present and correct — the source-only first cut dropped the target side.
    """

    class Operation(NodeModel):
        __label__ = "Operation"
        __uid_field__ = "uid"
        uid: str
        kind: str

    class Sample(NodeModel):
        __label__ = "Sample"
        __uid_field__ = "uid"
        uid: str
        kind: str

    source_card = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "assembler"}),
                target=PropMatch({"kind": "final"}),
                spec=CardinalitySpec(min=2, max=2),
            ),
        ),
        default="0..*",
    )
    target_card = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "assembler"}),
                target=PropMatch({"kind": "final"}),
                spec=CardinalitySpec(min=1, max=1),
            ),
        ),
        default="0..*",
    )

    class Makes(RelationshipModel):
        __label__ = "MAKES"
        __source_label__ = "Operation"
        __target_label__ = "Sample"
        __source_cardinality__ = source_card
        __target_cardinality__ = target_card

    gd = GraphDefinition(
        name="BothSides",
        node_types=[Operation, Sample],
        relationship_types=[Makes],
    )
    g = _make_graph()
    g.add_node("op1", __label__="Operation", uid="op1", kind="assembler")
    g.add_node("a1", __label__="Sample", uid="a1", kind="final")
    g.add_node("a2", __label__="Sample", uid="a2", kind="final")
    g.add_edge("op1", "a1", __label__="MAKES")
    g.add_edge("op1", "a2", __label__="MAKES")

    profile = NetworkxInspector().inspect(g, graph_definition=gd)
    makes = str(
        RelTypeKey(source_label="Operation", label="MAKES", target_label="Sample")
    )
    rtp = profile.rel_type_profiles[makes]
    pair = PartitionKey(source={"kind": "assembler"}, target={"kind": "final"})

    # Source side: op1 has outgoing degree 2 in the (assembler, final) partition.
    assert rtp.source_partitioned_cardinality is not None
    source_by_key = _by_key(rtp.source_partitioned_cardinality)
    assert set(source_by_key) == {str(pair)}
    assert source_by_key[str(pair)].min == 2
    assert source_by_key[str(pair)].max == 2
    assert source_by_key[str(pair)].count == 1

    # Target side: a1 and a2 each have incoming degree 1 in the same partition.
    assert rtp.target_partitioned_cardinality is not None
    target_by_key = _by_key(rtp.target_partitioned_cardinality)
    assert set(target_by_key) == {str(pair)}
    assert target_by_key[str(pair)].min == 1
    assert target_by_key[str(pair)].max == 1
    assert target_by_key[str(pair)].count == 2


# --- E49 T2: one-sided (wildcard) discriminator ---


def test_inspect_partitioned_cardinality_one_sided_target_keyed():
    """IS_INPUT: target keyed on Operation.type, source Sample is a wildcard.

    The one-sided shape ADR-032 made enforceable: only the (target) Operation
    endpoint carries the ``type`` discriminator; the source Sample endpoint is a
    wildcard ``PropMatch()``.  The breakdown must be produced (not None), with each
    row keyed by ``source={} target={"type": <type>}`` per the absolute
    convention — the wildcard source carries no discriminator (``{}``).
    """

    class Sample(NodeModel):
        __label__ = "Sample"
        __uid_field__ = "uid"
        uid: str

    class Operation(NodeModel):
        __label__ = "Operation"
        __uid_field__ = "uid"
        uid: str
        type: str

    target_card = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch(),  # wildcard source endpoint
                target=PropMatch({"type": "combine"}),
                spec=CardinalitySpec(min=2, max=4),
            ),
            ConditionalRule(
                source=PropMatch(),
                target=PropMatch({"type": "split"}),
                spec=CardinalitySpec(min=1, max=1),
            ),
        ),
        default="0..*",
    )

    class IsInput(RelationshipModel):
        __label__ = "IS_INPUT"
        __source_label__ = "Sample"
        __target_label__ = "Operation"
        __target_cardinality__ = target_card

    gd = GraphDefinition(
        name="SampleOperation",
        node_types=[Sample, Operation],
        relationship_types=[IsInput],
    )
    g = _make_graph()
    # combine op receives 2 inputs; split op receives 1 input.
    g.add_node("c", __label__="Operation", uid="c", type="combine")
    g.add_node("sp", __label__="Operation", uid="sp", type="split")
    g.add_node("s1", __label__="Sample", uid="s1")
    g.add_node("s2", __label__="Sample", uid="s2")
    g.add_node("s3", __label__="Sample", uid="s3")
    g.add_edge("s1", "c", __label__="IS_INPUT")
    g.add_edge("s2", "c", __label__="IS_INPUT")
    g.add_edge("s3", "sp", __label__="IS_INPUT")

    profile = NetworkxInspector().inspect(g, graph_definition=gd)
    is_input = str(
        RelTypeKey(source_label="Sample", label="IS_INPUT", target_label="Operation")
    )
    rtp = profile.rel_type_profiles[is_input]
    partitions = rtp.target_partitioned_cardinality

    assert partitions is not None
    assert rtp.source_partitioned_cardinality is None
    combine = PartitionKey(source={}, target={"type": "combine"})
    split = PartitionKey(source={}, target={"type": "split"})
    by_key = _by_key(partitions)
    assert set(by_key) == {str(combine), str(split)}
    # Wildcard source endpoint carries no discriminator ({} on every row).
    assert all(row.key.source == {} for row in partitions)
    # combine op has incoming degree 2; split op has incoming degree 1.
    assert by_key[str(combine)].min == 2
    assert by_key[str(combine)].max == 2
    assert by_key[str(split)].min == 1
    assert by_key[str(split)].max == 1


# --- E54.1: multi-property discriminator maps ---
# The old test_inspect_partitioned_cardinality_multi_property_declines is
# superseded by these two tests: E54.1 lifts the len(keys) != 1 restriction so
# multi-property endpoints produce a real breakdown instead of collapsing to {}.


def test_inspect_partitioned_cardinality_multi_property_source():
    """E54.1: a two-property source discriminator produces a real breakdown.

    source=PropMatch({"kind": "heavy", "tier": "1"}) must yield a partition key
    with source={"kind": "heavy", "tier": "1"} (sorted) — not the former empty-map
    collapse — and correct min/max/count.
    """

    class Producer(NodeModel):
        __label__ = "Producer"
        __uid_field__ = "uid"
        uid: str
        kind: str
        tier: str

    class Artifact(NodeModel):
        __label__ = "Artifact"
        __uid_field__ = "uid"
        uid: str

    card = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "heavy", "tier": "1"}),  # 2 props
                target=PropMatch(),
                spec=CardinalitySpec(min=1, max=3),
            ),
        ),
        default="0..*",
    )

    class Produces(RelationshipModel):
        __label__ = "PRODUCES"
        __source_label__ = "Producer"
        __target_label__ = "Artifact"
        __source_cardinality__ = card

    gd = GraphDefinition(
        name="MultiProp",
        node_types=[Producer, Artifact],
        relationship_types=[Produces],
    )
    g = _make_graph()
    g.add_node("p1", __label__="Producer", uid="p1", kind="heavy", tier="1")
    g.add_node("p2", __label__="Producer", uid="p2", kind="light", tier="2")
    g.add_node("a1", __label__="Artifact", uid="a1")
    g.add_node("a2", __label__="Artifact", uid="a2")
    g.add_node("a3", __label__="Artifact", uid="a3")
    # p1 (heavy, tier=1) → 2 artifacts; p2 (light, tier=2) → 1 artifact.
    g.add_edge("p1", "a1", __label__="PRODUCES")
    g.add_edge("p1", "a2", __label__="PRODUCES")
    g.add_edge("p2", "a3", __label__="PRODUCES")

    profile = NetworkxInspector().inspect(g, graph_definition=gd)
    produces = str(
        RelTypeKey(source_label="Producer", label="PRODUCES", target_label="Artifact")
    )
    rtp = profile.rel_type_profiles[produces]
    partitions = rtp.source_partitioned_cardinality

    # Breakdown must be produced — not None, not a single empty-map row.
    assert partitions is not None
    # Keys are sorted: "kind" < "tier".
    heavy_1 = PartitionKey(source={"kind": "heavy", "tier": "1"}, target={})
    light_2 = PartitionKey(source={"kind": "light", "tier": "2"}, target={})
    by_key = _by_key(partitions)
    assert set(by_key) == {str(heavy_1), str(light_2)}

    # p1 has degree 2 in its partition; p2 has degree 1.
    assert by_key[str(heavy_1)].min == 2
    assert by_key[str(heavy_1)].max == 2
    assert by_key[str(heavy_1)].count == 1

    assert by_key[str(light_2)].min == 1
    assert by_key[str(light_2)].max == 1
    assert by_key[str(light_2)].count == 1


def test_inspect_partitioned_cardinality_multi_property_mixed_endpoints():
    """E54.1: two source-discriminator properties + one target property.

    source=PropMatch({"type": "combine", "stage": "final"}) (2 props, sorted:
    stage < type) and target=PropMatch({"kind": "output"}) (1 prop).  Both maps
    must be populated correctly and the source key must use sorted property order.
    """

    class Operation(NodeModel):
        __label__ = "Operation"
        __uid_field__ = "uid"
        uid: str
        type: str
        stage: str

    class Sample(NodeModel):
        __label__ = "Sample"
        __uid_field__ = "uid"
        uid: str
        kind: str

    card = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"type": "combine", "stage": "final"}),
                target=PropMatch({"kind": "output"}),
                spec=CardinalitySpec(min=1, max=2),
            ),
        ),
        default="0..*",
    )

    class HasOutput(RelationshipModel):
        __label__ = "HAS_OUTPUT"
        __source_label__ = "Operation"
        __target_label__ = "Sample"
        __source_cardinality__ = card

    gd = GraphDefinition(
        name="MixedProps",
        node_types=[Operation, Sample],
        relationship_types=[HasOutput],
    )
    g = _make_graph()
    g.add_node("op1", __label__="Operation", uid="op1", type="combine", stage="final")
    g.add_node("s1", __label__="Sample", uid="s1", kind="output")
    g.add_node("s2", __label__="Sample", uid="s2", kind="output")
    g.add_edge("op1", "s1", __label__="HAS_OUTPUT")
    g.add_edge("op1", "s2", __label__="HAS_OUTPUT")

    profile = NetworkxInspector().inspect(g, graph_definition=gd)
    has_output = str(
        RelTypeKey(source_label="Operation", label="HAS_OUTPUT", target_label="Sample")
    )
    rtp = profile.rel_type_profiles[has_output]
    partitions = rtp.source_partitioned_cardinality

    assert partitions is not None
    # Source map: sorted keys → "stage" before "type".
    expected_key = PartitionKey(
        source={"stage": "final", "type": "combine"},
        target={"kind": "output"},
    )
    by_key = _by_key(partitions)
    assert set(by_key) == {str(expected_key)}
    # op1 has outgoing degree 2 in this partition.
    assert by_key[str(expected_key)].min == 2
    assert by_key[str(expected_key)].max == 2
    assert by_key[str(expected_key)].count == 1


def test_inspect_partitioned_cardinality_multi_property_null_value_preserved():
    """E54.1: a missing/None property on a multi-key endpoint is {k: None}, not dropped.

    An endpoint with kind=None (explicit null) must produce {kind: None} for that
    key — the key is present in the map, value is None.
    """

    class Producer(NodeModel):
        __label__ = "Producer"
        __uid_field__ = "uid"
        uid: str
        kind: str
        tier: str

    class Artifact(NodeModel):
        __label__ = "Artifact"
        __uid_field__ = "uid"
        uid: str

    card = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "heavy", "tier": "1"}),
                target=PropMatch(),
                spec=CardinalitySpec(min=1, max=3),
            ),
        ),
        default="0..*",
    )

    class Produces(RelationshipModel):
        __label__ = "PRODUCES"
        __source_label__ = "Producer"
        __target_label__ = "Artifact"
        __source_cardinality__ = card

    gd = GraphDefinition(
        name="MultiPropNull",
        node_types=[Producer, Artifact],
        relationship_types=[Produces],
    )
    g = _make_graph()
    # p1 has kind=None (missing); tier="1" → key.source = {"kind": None, "tier": "1"}
    g.add_node("p1", __label__="Producer", uid="p1", tier="1")
    g.add_node("a1", __label__="Artifact", uid="a1")
    g.add_edge("p1", "a1", __label__="PRODUCES")

    profile = NetworkxInspector().inspect(g, graph_definition=gd)
    produces = str(
        RelTypeKey(source_label="Producer", label="PRODUCES", target_label="Artifact")
    )
    rtp = profile.rel_type_profiles[produces]
    partitions = rtp.source_partitioned_cardinality

    assert partitions is not None
    assert len(partitions) == 1
    # kind is absent → None value preserved in the map.
    assert partitions[0].key.source == {"kind": None, "tier": "1"}
    assert partitions[0].key.target == {}
