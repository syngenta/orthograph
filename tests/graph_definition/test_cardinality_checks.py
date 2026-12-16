"""Regression tests for discriminator nullability in definition-time checks."""

from typing import Any, Literal

import pytest
from pydantic import Field

from orthograph.diagnostics.classification import Severity
from orthograph.diagnostics.result import GraphValidationError
from orthograph.graph_definition.graph_definition import GraphDefinition
from orthograph.graph_definition.models import (
    CardinalitySpec,
    ConditionalCardinality,
    ConditionalRule,
    NodeModel,
    PropMatch,
    RelationshipModel,
)


@pytest.mark.parametrize("side", ["source", "target"])
@pytest.mark.parametrize("endpoint", ["source", "target"])
@pytest.mark.parametrize("attribute", ["code", "severity", "context"])
@pytest.mark.parametrize(
    ("annotation", "default", "nullable"),
    [
        (str, Field(), False),
        (str, Field(default="key"), False),
        (str, Field(default_factory=lambda: "key"), False),
        (str | None, Field(), True),
        (str | None, Field(default="key"), True),
        (Literal["key", None], Field(), True),
        (int | Literal["key", None], Field(default="key"), True),
    ],
)
def test_discriminator_contract_depends_on_nullability(
    side: str,
    endpoint: str,
    annotation: Any,
    default: Any,
    nullable: bool,
    attribute: str,
) -> None:
    """Both absolute endpoints reject nullable discriminators regardless of defaults."""
    discriminator = type(
        "Discriminator",
        (NodeModel,),
        {
            "__label__": "Discriminator",
            "__annotations__": {"kind": annotation},
            "kind": default,
        },
    )

    class Other(NodeModel):
        __label__ = "Other"

    card = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "key"} if endpoint == "source" else {}),
                target=PropMatch({"kind": "key"} if endpoint == "target" else {}),
                spec=CardinalitySpec(min=0, max=1),
            ),
        ),
        default=CardinalitySpec(min=0),
    )
    relationship = type(
        "Link",
        (RelationshipModel,),
        {
            "__label__": "LINK",
            "__source_label__": "Discriminator" if endpoint == "source" else "Other",
            "__target_label__": "Discriminator" if endpoint == "target" else "Other",
            f"__{side}_cardinality__": card,
        },
    )
    try:
        definition = GraphDefinition(
            name="discriminators",
            node_types=[discriminator, Other],
            relationship_types=[relationship],
        )
    except GraphValidationError as error:
        issues = error.issues
    else:
        issues = definition.validate_structure().issues
    expected = {
        "code": "CARDINALITY_DISCRIMINATOR_OPTIONAL",
        "severity": Severity.ERROR,
        "context": {"side": side, "node": "Discriminator", "key": "kind"},
    }
    assert [getattr(issue, attribute) for issue in issues] == (
        [expected[attribute]] if nullable else []
    )
