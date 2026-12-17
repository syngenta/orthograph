"""Shared node/relationship classes and pytest fixtures for graph_definition tests."""

from typing import Any, Optional, cast

import pytest
from pydantic import Field, create_model

from orthograph.graph_definition.graph_definition import GraphDefinition
from orthograph.graph_definition.models import (
    CardinalitySpec,
    ConditionalCardinality,
    NodeModel,
    RelationshipModel,
)


@pytest.fixture(params=[NodeModel, RelationshipModel])
def field_semantics_model(
    request: pytest.FixtureRequest,
) -> tuple[type[NodeModel] | type[RelationshipModel], list[str]]:
    """Supply inherited fields and unevaluated factories for both model kinds."""
    calls: list[str] = []

    def make_value() -> str:
        """Record actual instance defaulting, never metadata inspection."""
        calls.append("factory")
        return "generated"

    parent = type(
        "SemanticsParent",
        (request.param,),
        {
            "__label__": "Item",
            "__source_label__": "Item",
            "__target_label__": "Item",
            "__annotations__": {"inherited": int, "overridden": str | None},
            "overridden": None,
        },
    )
    model: Any = create_model(
        "SemanticsChild",
        __base__=parent,
        overridden=(str, "ready"),
        nullable_required=(str | None, ...),
        nullable_default=(str | None, None),
        factory_value=(str, Field(default_factory=make_value)),
        generic=(list[str], Field(default_factory=list)),
        mapping=(dict[str, int], Field(default_factory=dict)),
        union=(str | int | None, None),
        anything=(Any, ...),
    )
    return cast(type[NodeModel] | type[RelationshipModel], model), calls


class IdentitySource(NodeModel):
    """Source node with raw scalar UID variants and a discriminator."""

    __label__ = "Source"
    __uid_field__ = "uid"
    uid: str | int | float | bool
    kind: str
    score: int = 0


class IdentityTarget(IdentitySource):
    """Target node sharing the UID property contract but not its label."""

    __label__ = "Target"


class IdentityOther(IdentitySource):
    """Third endpoint label for overloaded relationship shapes."""

    __label__ = "Other"


@pytest.fixture(params=[False, True], ids=["declared", "reversed"])
def overloaded_definition(request: pytest.FixtureRequest) -> GraphDefinition:
    """Supply required same-label shapes with disjoint fields and different bounds."""

    class TargetLink(RelationshipModel):
        __label__ = "LINK"
        __source_label__ = "Source"
        __target_label__ = "Target"
        __optional__ = False
        __source_cardinality__ = "0..1"
        weight: int

    class OtherLink(RelationshipModel):
        __label__ = "LINK"
        __source_label__ = "Source"
        __target_label__ = "Other"
        __optional__ = False
        __source_cardinality__ = "0..2"
        credit: str

    shapes: list[type[RelationshipModel]] = [TargetLink, OtherLink]
    return GraphDefinition(
        name="Overloaded",
        node_types=[IdentitySource, IdentityTarget, IdentityOther],
        relationship_types=list(reversed(shapes)) if request.param else shapes,
    )


@pytest.fixture()
def overloaded_nodes() -> list[dict[str, Any]]:
    """Supply a shared source and unambiguous targets for both LINK shapes."""
    return [
        {"__label__": label, "uid": uid, "kind": "node"}
        for label, uid in (
            ("Source", "s"),
            ("Target", "t"),
            ("Other", "o1"),
            ("Other", "o2"),
        )
    ]


@pytest.fixture()
def overloaded_conditional_nodes() -> list[dict[str, Any]]:
    """Supply four nodes with equal cross-label UIDs for conditional LINK counts."""
    return [
        {"__label__": label, "uid": uid, "kind": "node"}
        for label, uid in (
            ("Source", "same"),
            ("Target", "same"),
            ("Other", "o1"),
            ("Other", "o2"),
        )
    ]


@pytest.fixture()
def overloaded_collision_nodes() -> list[dict[str, Any]]:
    """Supply distinct endpoint labels sharing the same raw UID for LINK ambiguity."""
    return [
        {"__label__": label, "uid": "same", "kind": "node"}
        for label in ("Source", "Target", "Other")
    ]


def identity_definition(
    shapes: tuple[tuple[str, str, bool], ...] = (("Source", "Target", True),),
    source_cardinality: str | CardinalitySpec | ConditionalCardinality = "0..*",
    target_cardinality: str | CardinalitySpec | ConditionalCardinality = "0..*",
) -> GraphDefinition:
    """Build label-scoped UID tests with configurable relationship shapes and bounds."""
    relationships = [
        type(
            f"IdentityLink{index}",
            (RelationshipModel,),
            {
                "__label__": "LINK",
                "__source_label__": source,
                "__target_label__": target,
                "__directed__": directed,
                "__source_cardinality__": source_cardinality,
                "__target_cardinality__": target_cardinality,
                "__annotations__": {"weight": int},
                "weight": 0,
            },
        )
        for index, (source, target, directed) in enumerate(shapes)
    ]
    return GraphDefinition(
        name="Identity",
        node_types=[IdentitySource, IdentityTarget, IdentityOther],
        relationship_types=relationships,
    )


# ---------------------------------------------------------------------------
# Node models
# ---------------------------------------------------------------------------


class Person(NodeModel):
    __label__ = "Person"
    __uid_field__ = "name"
    name: str
    age: int
    email: Optional[str] = None


class Movie(NodeModel):
    __label__ = "Movie"
    __uid_field__ = "title"
    title: str
    year: int


class City(NodeModel):
    __label__ = "City"
    __uid_field__ = "name"
    name: str


# ---------------------------------------------------------------------------
# Relationship models
# (ActedIn uses explicit cardinalities; Directed / LivesIn are
#  the same on all three test files so defined once here.)
# ---------------------------------------------------------------------------


class ActedIn(RelationshipModel):
    __label__ = "ACTED_IN"
    __source_label__ = "Person"
    __target_label__ = "Movie"
    __source_cardinality__ = "0..*"
    __target_cardinality__ = "0..*"

    role: str


class Directed(RelationshipModel):
    __label__ = "DIRECTED"
    __source_label__ = "Person"
    __target_label__ = "Movie"


class LivesIn(RelationshipModel):
    __label__ = "LIVES_IN"
    __source_label__ = "Person"
    __target_label__ = "City"
    __source_cardinality__ = "1..1"
    __target_cardinality__ = "0..*"


# ---------------------------------------------------------------------------
# Undirected-relationship models (used by both graph_definition and
# validation tests for the undirected test sections)
# ---------------------------------------------------------------------------


class Company(NodeModel):
    __label__ = "Company"
    __uid_field__ = "name"
    name: str


class FriendOf(RelationshipModel):
    __label__ = "FRIEND_OF"
    __source_label__ = "Person"
    __target_label__ = "Person"
    __directed__ = False
    __source_cardinality__ = "0..*"


class Collaborates(RelationshipModel):
    __label__ = "COLLABORATES"
    __source_label__ = "Person"
    __target_label__ = "Company"
    __directed__ = False


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def filmography_model() -> GraphDefinition:
    """Minimal filmography: Person + Movie, ActedIn + Directed (no City/LivesIn)."""
    return GraphDefinition(
        name="Filmography",
        node_types=[Person, Movie],
        relationship_types=[ActedIn, Directed],
    )


@pytest.fixture()
def full_model() -> GraphDefinition:
    """Full filmography: Person + Movie + City, ActedIn + Directed + LivesIn."""
    return GraphDefinition(
        name="Full",
        node_types=[Person, Movie, City],
        relationship_types=[ActedIn, Directed, LivesIn],
    )


@pytest.fixture()
def social_model() -> GraphDefinition:
    """Social graph: Person + FriendOf (undirected, self-referencing)."""
    return GraphDefinition(
        name="Social",
        node_types=[Person],
        relationship_types=[FriendOf],
    )


@pytest.fixture()
def cross_undirected_model() -> GraphDefinition:
    """Cross-type undirected graph: Person + Company, Collaborates."""
    return GraphDefinition(
        name="CrossUndirected",
        node_types=[Person, Company],
        relationship_types=[Collaborates],
    )
