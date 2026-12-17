"""Shared fixtures for Neo4j extension tests."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from orthograph.backends.neo4j.inspector import Neo4jInspector
from orthograph.graph_profile.models import RelationshipTypeProfile

# Import shared backend fixtures from parent conftest
from tests.backends.conftest import make_record, mock_execute_query  # noqa: F401


def without_incoming_evidence(effect: Any) -> Any:
    """Keep outgoing-only mock fixtures honest about their unmeasured side."""

    def execute(query: str, **kwargs: Any) -> Any:
        if "WITH m, count(r) AS degree" in query:
            return mock_execute_query([])
        return effect(query, **kwargs)

    return execute


@pytest.fixture()
def zero_degree_relationship() -> RelationshipTypeProfile:
    """Assemble an observed relationship with outgoing source degrees [1, 0]."""
    driver = MagicMock()
    ordered = iter(
        [
            mock_execute_query([{"cnt": 3}], ["cnt"]),
            mock_execute_query([{"label": "Person"}], ["label"]),
            mock_execute_query(
                [{"relationshipType": "ACTED_IN"}], ["relationshipType"]
            ),
            mock_execute_query(
                [
                    {
                        "relType": ":`ACTED_IN`",
                        "propertyName": "role",
                        "propertyTypes": ["String"],
                    }
                ]
            ),
            mock_execute_query([], []),
            mock_execute_query([], []),
            mock_execute_query(
                [{"source_labels": ["Person"], "target_labels": ["Movie"]}]
            ),
            mock_execute_query([], []),
        ]
    )

    def side_effect(query: str, **kwargs: Any) -> Any:
        if "WITH m, count(r) AS degree" in query:
            return mock_execute_query(
                [
                    {
                        "sample_size": 3,
                        "min_degree": 0,
                        "max_degree": 1,
                        "avg_degree": 1 / 3,
                    }
                ]
            )
        """Supply independent instance counts and the exact-shape degree summary."""
        if "count(n) AS count" in query:
            return mock_execute_query([{"count": 2}], ["count"])
        if "count(r) AS count" in query:
            return mock_execute_query([{"count": 1}], ["count"])
        if "AS sample_size" in query:
            if (
                "MATCH (n:`Person`) OPTIONAL MATCH (n)-[r:`ACTED_IN`]->(m:`Movie`)"
                not in query
            ):
                raise AssertionError(f"Unexpected cardinality query: {query}")
            return mock_execute_query(
                [
                    {
                        "sample_size": 2,
                        "min_degree": 0,
                        "max_degree": 1,
                        "avg_degree": 0.5,
                    }
                ]
            )
        return next(ordered)

    driver.execute_query.side_effect = side_effect
    return Neo4jInspector().inspect(driver).rel_type_profiles["Person:ACTED_IN:Movie"]


def mock_node(
    labels: frozenset[str],
    properties: dict[str, Any],
    element_id: str = "eid:1",
) -> MagicMock:
    """Create a mock neo4j Node."""
    node = MagicMock()
    node.labels = labels
    node.element_id = element_id
    node.__iter__ = MagicMock(return_value=iter(properties.keys()))
    node.__getitem__ = MagicMock(side_effect=properties.__getitem__)
    node.get = MagicMock(side_effect=properties.get)
    node.items = MagicMock(return_value=properties.items())
    node.keys = MagicMock(return_value=properties.keys())
    node.__len__ = MagicMock(return_value=len(properties))
    return node


def mock_rel(
    rel_type: str,
    properties: dict[str, Any],
    start: MagicMock | None = None,
    end: MagicMock | None = None,
    element_id: str = "eid:r1",
) -> MagicMock:
    """Create a mock neo4j Relationship."""
    rel = MagicMock()
    rel.type = rel_type
    rel.element_id = element_id
    rel.start_node = start
    rel.end_node = end
    # Explicitly mark as NOT a node (labels is None, not frozenset)
    rel.labels = None
    rel.__iter__ = MagicMock(return_value=iter(properties.keys()))
    rel.__getitem__ = MagicMock(side_effect=properties.__getitem__)
    rel.get = MagicMock(side_effect=properties.get)
    rel.items = MagicMock(return_value=properties.items())
    rel.keys = MagicMock(return_value=properties.keys())
    rel.__len__ = MagicMock(return_value=len(properties))
    return rel


def mock_record(values: dict[str, Any]) -> MagicMock:
    """Create a mock neo4j Record."""
    record = MagicMock()
    record.__getitem__ = MagicMock(side_effect=values.__getitem__)
    record.keys = MagicMock(return_value=list(values.keys()))
    record.values = MagicMock(return_value=list(values.values()))
    record.items = MagicMock(return_value=list(values.items()))
    return record
