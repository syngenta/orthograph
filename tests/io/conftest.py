"""Portable Enum definition fixtures."""

from enum import Enum, Flag, IntEnum, IntFlag, StrEnum
from collections.abc import Callable
from typing import Any

import pytest
from pydantic_core import PydanticUndefined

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
def enum_definition_factory(
    request: pytest.FixtureRequest,
) -> Callable[..., GraphDefinition]:
    """Build an Enum field contract for either entity kind."""
    base = request.param

    class Endpoint(NodeModel):
        __label__ = "Endpoint"

    def build(annotation: Any, default: Any = PydanticUndefined, **namespace: Any) -> GraphDefinition:
        """Preserve the supplied annotation and unevaluated default."""
        entity: Any = type("Item", (base,), {
            "__label__": "Item", "__source_label__": "Endpoint",
            "__target_label__": "Endpoint", "__annotations__": {"value": annotation},
            "value": default, **namespace,
        })
        return GraphDefinition(
            name="Enums", node_types=[entity] if base is NodeModel else [Endpoint],
            relationship_types=[entity] if base is RelationshipModel else [],
        )

    return build


@pytest.fixture
def enum_definition(
    enum_definition_factory: Callable[..., GraphDefinition], portable_enum: type[Enum]
) -> GraphDefinition:
    """Supply a required native Enum property."""
    return enum_definition_factory(portable_enum)


@pytest.fixture
def enum_yaml_property() -> dict[str, Any]:
    """Supply the explicit portable native Enum schema."""
    return {"type": "enum", "required": True, "nullable": False, "enum": {
        "name": "Status", "kind": "enum", "value_type": "str",
        "members": [{"name": "READY", "value": "ready"}, {"name": "DONE", "value": "done"}],
    }}


@pytest.fixture(params=["float", "bool", "mixed", "list", "dict", "flag", "intflag", "method", "missing", "new", "config"])
def unsupported_enum(request: pytest.FixtureRequest) -> type[Enum]:
    """Supply Enum domains and behavior that portable persistence cannot represent."""
    kind = request.param
    if kind == "new":
        class Custom(Enum):
            def __new__(cls, value: str) -> "Custom":
                obj = object.__new__(cls)
                obj._value_ = value
                return obj

            READY = "ready"

        return Custom
    members = {"float": [("READY", 1.5)], "bool": [("READY", True)],
               "mixed": [("READY", "ready"), ("DONE", 2)], "list": [("READY", [1])],
               "dict": [("READY", {"key": 1})]}.get(kind, [("READY", "ready")])
    if kind in {"flag", "intflag"}:
        return (Flag if kind == "flag" else IntFlag)("Status", [("READY", 1)])
    result = Enum("Status", members)
    if kind == "method":
        result.describe = lambda self: "custom"
    elif kind == "missing":
        result._missing_ = classmethod(lambda cls, value: cls.READY)
    elif kind == "config":
        result.model_config = {"strict": True}
    return result
