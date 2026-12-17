"""Shared fixtures for Memgraph extension tests."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from orthograph.backends.memgraph.inspector import MemgraphInspector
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
            mock_execute_query([], []),
            mock_execute_query(
                [
                    {
                        "nodeType": ":`Person`",
                        "nodeLabels": ["Person"],
                        "mandatory": False,
                        "propertyName": None,
                        "propertyTypes": [],
                    }
                ]
            ),
            mock_execute_query(
                [
                    {
                        "relType": ":`ACTED_IN`",
                        "mandatory": False,
                        "propertyName": None,
                        "propertyTypes": [],
                    }
                ],
                [],
            ),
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
            return mock_execute_query([{"count": 1}])
        if "labels(src)" in query and "labels(tgt)" in query:
            return mock_execute_query(
                [{"source_labels": ["Person"], "target_labels": ["Movie"]}],
                ["source_labels", "target_labels"],
            )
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
    return (
        MemgraphInspector().inspect(driver).rel_type_profiles["Person:ACTED_IN:Movie"]
    )
