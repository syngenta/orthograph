"""Portable Enum definition fixtures."""

from enum import Enum, IntEnum, StrEnum
from typing import Any

import pytest

from orthograph.definition import GraphDefinition, NodeModel, RelationshipModel


@pytest.fixture(params=["enum_str", "enum_int", "str_enum", "int_enum", "strenum"])
def portable_enum(request: pytest.FixtureRequest) -> type[Enum]:
    """Supply all supported native Enum kinds with an ordered alias."""
    kind = request.param
    members = [("READY", 1), ("ALIAS", 1), ("DONE", 2)] if "int" in kind else [
        ("READY", "ready"), ("ALIAS", "ready"), ("DONE", "done")
    ]
    if kind == "str_enum":
        return Enum("Status", members, type=str)
    base = {"int_enum": IntEnum, "strenum": StrEnum}.get(kind, Enum)
    return base("Status", members)


@pytest.fixture(params=[NodeModel, RelationshipModel])
def enum_definition(
    request: pytest.FixtureRequest, portable_enum: type[Enum]
) -> GraphDefinition:
    """Declare an Enum property through either public entity base."""
    base = request.param
    entity: Any = type("Item", (base,), {
        "__label__": "Item", "__source_label__": "Endpoint",
        "__target_label__": "Endpoint", "__annotations__": {"value": portable_enum},
    })

    class Endpoint(NodeModel):
        __label__ = "Endpoint"

    return GraphDefinition(
        name="Enums", node_types=[entity] if base is NodeModel else [Endpoint],
        relationship_types=[entity] if base is RelationshipModel else [],
    )
