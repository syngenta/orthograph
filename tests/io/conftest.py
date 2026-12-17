"""Portable Enum definition fixtures."""

from collections.abc import Callable
from enum import Enum, Flag, IntEnum, IntFlag, StrEnum
from typing import Any, cast

import pytest
from pydantic_core import PydanticUndefined

from orthograph.definition import GraphDefinition, NodeModel, RelationshipModel


@pytest.fixture(params=["functional", "class"])
def enum_declaration_style(request: pytest.FixtureRequest) -> str:
    """Exercise functional and class-based native declarations."""
    return str(request.param)


@pytest.fixture(params=["enum_str", "enum_int", "str_enum", "int_enum", "strenum"])
def portable_enum(
    request: pytest.FixtureRequest, enum_declaration_style: str
) -> type[Enum]:
    """Supply all supported native Enum kinds with an ordered alias."""
    kind = request.param
    if enum_declaration_style == "class":
        if kind == "enum_str":

            class Status(Enum):
                READY = "ready"
                ALIAS = "ready"
                DONE = "done"

            return Status
        if kind == "enum_int":

            class IntStatus(Enum):
                READY = 1
                ALIAS = 1
                DONE = 2

            return IntStatus
        if kind == "str_enum":

            class StrStatus(str, Enum):
                READY = "ready"
                ALIAS = "ready"
                DONE = "done"

            return StrStatus
        if kind == "int_enum":

            class NativeIntStatus(IntEnum):
                READY = 1
                ALIAS = 1
                DONE = 2

            return NativeIntStatus

        class NativeStrStatus(StrEnum):
            READY = "ready"
            ALIAS = "ready"
            DONE = "done"

        return NativeStrStatus
    members = (
        [("READY", 1), ("ALIAS", 1), ("DONE", 2)]
        if "int" in kind
        else [("READY", "ready"), ("ALIAS", "ready"), ("DONE", "done")]
    )
    if kind == "str_enum":
        return cast(Callable[..., type[Enum]], Enum)("Status", members, type=str)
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

    def build(
        annotation: Any, default: Any = PydanticUndefined, **namespace: Any
    ) -> GraphDefinition:
        """Preserve the supplied annotation and unevaluated default."""
        entity: Any = type(
            "Item",
            (base,),
            {
                "__label__": "Item",
                "__source_label__": "Endpoint",
                "__target_label__": "Endpoint",
                "__annotations__": {"value": annotation},
                "value": default,
                **namespace,
            },
        )
        return GraphDefinition(
            name="Enums",
            node_types=[entity] if base is NodeModel else [Endpoint],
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
    return {
        "type": "enum",
        "required": True,
        "nullable": False,
        "enum": {
            "name": "Status",
            "kind": "enum",
            "value_type": "str",
            "members": [
                {"name": "READY", "value": "ready"},
                {"name": "DONE", "value": "done"},
            ],
        },
    }


@pytest.fixture(
    params=[
        "float",
        "bool",
        "mixed",
        "list",
        "dict",
        "flag",
        "intflag",
        "method",
        "missing",
        "new",
        "config",
    ]
)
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
    members = {
        "float": [("READY", 1.5)],
        "bool": [("READY", True)],
        "mixed": [("READY", "ready"), ("DONE", 2)],
        "list": [("READY", [1])],
        "dict": [("READY", {"key": 1})],
    }.get(kind, [("READY", "ready")])
    if kind in {"flag", "intflag"}:
        factory = cast(Callable[..., type[Enum]], Flag if kind == "flag" else IntFlag)
        return factory("Status", [("READY", 1)])
    result = cast(Callable[..., type[Enum]], Enum)("Status", members)
    if kind == "method":
        setattr(result, "describe", lambda self: "custom")
    elif kind == "missing":
        setattr(result, "_missing_", classmethod(lambda cls, value: cls.READY))
    elif kind == "config":
        setattr(result, "model_config", {"strict": True})
    return result
