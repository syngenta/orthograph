"""Portable Enum definition fixtures."""

from collections.abc import Callable
from enum import Enum, Flag, IntEnum, IntFlag, StrEnum
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError
from pydantic_core import PydanticUndefined

from orthograph.definition import (
    GraphDefinition,
    NodeModel,
    RelationshipModel,
    load_from_file,
    save_to_file,
)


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


@pytest.fixture(
    params=[
        pytest.param((input_kind, nullable), id=f"{input_kind}-{nullable}")
        for input_kind in (
            "ready",
            "member",
            "outside",
            "name",
            "none",
            "missing",
            "numeric_string",
            "bytes",
            "bool",
            "float",
        )
        for nullable in (False, True)
    ]
)
def enum_validation_boundary_results(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    portable_enum: type[Enum],
    enum_definition_factory: Callable[..., GraphDefinition],
) -> tuple[tuple[Any, ...], tuple[Any, ...], bool]:
    """Supply original/restored validation outcomes and expected input acceptance."""
    input_kind, nullable = request.param
    definition = enum_definition_factory(
        portable_enum | None if nullable else portable_enum
    )
    path = tmp_path / "validation.yaml"
    save_to_file(definition, path)
    loaded = load_from_file(path)
    original = (definition.relationship_types or definition.node_types)[0]
    restored = (loaded.relationship_types or loaded.node_types)[0]
    results = []
    for model in (original, restored):
        enum_type = cast(type[Enum], model.get_property_specs()["value"].python_type)
        ready = enum_type.__members__["READY"]
        value = {
            "ready": ready.value,
            "member": ready,
            "outside": "outside",
            "name": "READY",
            "none": None,
            "missing": None,
            "numeric_string": "1",
            "bytes": b"ready",
            "bool": True,
            "float": 1.0,
        }[input_kind]
        try:
            instance = model.model_validate(
                {} if input_kind == "missing" else {"value": value}
            )
            output = getattr(instance, "value")
            results.append(
                ("member", output.name, type(output.value), output.value)
                if isinstance(output, Enum)
                else ("none", output)
            )
        except ValidationError as exc:
            results.append(("error", tuple(error["type"] for error in exc.errors())))
    accepted = input_kind in {"ready", "member"} or input_kind == "none" and nullable
    accepted |= (
        input_kind in {"bool", "float"}
        and type(portable_enum.__members__["READY"].value) is int
    )
    accepted |= input_kind == "numeric_string" and issubclass(portable_enum, int)
    accepted |= input_kind == "bytes" and issubclass(portable_enum, str)
    return results[0], results[1], accepted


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
