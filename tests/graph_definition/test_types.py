"""Tests for orthograph.graph_definition -- CardinalitySpec, Cardinality, TypeInfo."""

from enum import Enum, IntEnum, StrEnum
from typing import Any, Literal, Optional, cast

import pytest
from pydantic import Field, ValidationError, create_model
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from orthograph.diagnostics.classification import EntityType, Severity
from orthograph.graph_definition.models import (
    CardinalitySpec,
    NodeModel,
    RelationshipModel,
)
from orthograph.graph_definition.property_spec import resolve_type_info


@pytest.mark.parametrize("base", [NodeModel, RelationshipModel])
@pytest.mark.parametrize("kind", [Enum, IntEnum, StrEnum])
@pytest.mark.parametrize("nullable", [False, True])
@pytest.mark.parametrize("default_kind", ["absent", "member", "scalar", "none"])
def test_enum_metadata_preserves_completed_field_contract(
    base: type[NodeModel] | type[RelationshipModel],
    kind: Any,
    nullable: bool,
    default_kind: str,
) -> None:
    """Enum metadata retains exact annotation, defaults and independent input flags."""
    members = (
        [("READY", 1), ("ALIAS", 1)]
        if kind is IntEnum
        else [("READY", "ready"), ("ALIAS", "ready")]
    )
    enum_type = kind("Status", members)
    annotation = enum_type | None if nullable else enum_type
    default = {
        "absent": PydanticUndefined,
        "member": enum_type.ALIAS,
        "scalar": "outside",
        "none": None,
    }[default_kind]
    model: Any = type(
        "Item",
        (base,),
        {
            "__label__": "Item",
            "__source_label__": "Item",
            "__target_label__": "Item",
            "__annotations__": {"value": annotation},
            "value": default,
        },
    )
    info = model.get_property_specs()["value"]
    assert (
        info.annotation,
        info.python_type,
        info.default,
        info.is_required,
        info.is_nullable,
    ) == (annotation, enum_type, default, default_kind == "absent", nullable)


@pytest.mark.parametrize("base", [NodeModel, RelationshipModel])
@pytest.mark.parametrize(
    "aspect", ["annotation", "is_required", "is_nullable", "default"]
)
@pytest.mark.parametrize(
    ("annotation", "default", "required", "nullable"),
    [
        (str, PydanticUndefined, True, False),
        (str | None, PydanticUndefined, True, True),
        (str, "ready", False, False),
        (str | None, None, False, True),
        (Literal["key", None], PydanticUndefined, True, True),
        (Literal["key", None], "key", False, True),
        (Literal["key", None] | int, PydanticUndefined, True, True),
        (int | Literal["key", None], PydanticUndefined, True, True),
        (Literal["key"], PydanticUndefined, True, False),
        (list[Literal["key", None]], PydanticUndefined, True, False),
    ],
)
def test_completed_fields_separate_requiredness_and_nullability(
    base: type[NodeModel] | type[RelationshipModel],
    annotation: Any,
    default: object,
    required: bool,
    nullable: bool,
    aspect: str,
) -> None:
    """Both model kinds expose independent Pydantic input and stored-value semantics."""
    parent = type(
        "Parent",
        (base,),
        {"__label__": "Item", "__source_label__": "Item", "__target_label__": "Item"},
    )
    model = cast(
        type[NodeModel] | type[RelationshipModel],
        create_model("Item", __base__=parent, value=(annotation, Field(default))),
    )
    info = model.get_property_specs()["value"]
    expected = {
        "annotation": annotation,
        "is_required": required,
        "is_nullable": nullable,
        "default": default,
    }
    assert getattr(info, aspect) == expected[aspect]


def test_introspection_never_executes_factories(
    field_semantics_model: tuple[type[NodeModel] | type[RelationshipModel], list[str]],
) -> None:
    """Repeated completed-field inspection leaves factories unevaluated."""
    model, calls = field_semantics_model
    model.get_property_specs()
    model.get_property_specs()
    assert calls == []


@pytest.mark.parametrize(
    ("name", "annotation", "concrete", "nullable"),
    [
        ("generic", list[str], list, False),
        ("mapping", dict[str, int], dict, False),
        ("union", str | int | None, str, True),
        ("overridden", str, str, False),
        ("inherited", int, int, False),
    ],
)
@pytest.mark.parametrize("aspect", ["annotation", "python_type", "is_nullable"])
def test_completed_fields_preserve_annotations_and_overrides(
    field_semantics_model: tuple[type[NodeModel] | type[RelationshipModel], list[str]],
    name: str,
    annotation: object,
    concrete: type,
    nullable: bool,
    aspect: str,
) -> None:
    """Generic, union, inherited and overridden fields retain their effective types."""
    model, _ = field_semantics_model
    info = model.get_property_specs()[name]
    expected = {
        "annotation": annotation,
        "python_type": concrete,
        "is_nullable": nullable,
    }
    assert getattr(info, aspect) == expected[aspect]


def test_required_names_follow_input_not_nullability(
    field_semantics_model: tuple[type[NodeModel] | type[RelationshipModel], list[str]],
) -> None:
    """A nullable field without a default remains required in model input."""
    model, _ = field_semantics_model
    assert model.get_required_property_names() == {
        "inherited",
        "nullable_required",
        "anything",
    }


@pytest.mark.parametrize("data", [{}, {"inherited": 1, "anything": None}])
def test_required_nullable_field_rejects_omission(
    field_semantics_model: tuple[type[NodeModel] | type[RelationshipModel], list[str]],
    data: dict[str, object],
) -> None:
    """Pydantic still rejects an omitted nullable-required input."""
    model, _ = field_semantics_model
    with pytest.raises(ValidationError):
        model.model_validate(data)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("overridden", "ready"),
        ("factory_value", "generated"),
        ("nullable_default", None),
    ],
)
def test_real_validation_applies_defaults_and_factories(
    field_semantics_model: tuple[type[NodeModel] | type[RelationshipModel], list[str]],
    name: str,
    expected: object,
) -> None:
    """Instance validation accepts explicit None and applies non-nullable defaults."""
    model, _ = field_semantics_model
    instance = model.model_validate(
        {"inherited": 1, "nullable_required": None, "anything": None}
    )
    data = instance.model_dump()
    assert data[name] == expected


# --- CardinalitySpec tests ---


def test_cardinality_spec_create_with_min_and_max():
    spec = CardinalitySpec(min=1, max=5)
    assert spec.min == 1
    assert spec.max == 5


def test_cardinality_spec_create_with_unbounded_max():
    spec = CardinalitySpec(min=0, max=None)
    assert spec.min == 0
    assert spec.max is None


def test_cardinality_spec_min_cannot_be_negative():
    with pytest.raises(ValidationError):
        CardinalitySpec(min=-1, max=5)


def test_cardinality_spec_max_cannot_be_less_than_min():
    with pytest.raises(ValidationError):
        CardinalitySpec(min=3, max=2)


def test_cardinality_spec_max_zero_only_if_min_zero():
    spec = CardinalitySpec(min=0, max=0)
    assert spec.min == 0
    assert spec.max == 0


def test_cardinality_spec_equality():
    a = CardinalitySpec(min=1, max=5)
    b = CardinalitySpec(min=1, max=5)
    c = CardinalitySpec(min=0, max=5)
    assert a == b
    assert a != c


def test_cardinality_spec_repr():
    spec = CardinalitySpec(min=1, max=None)
    r = repr(spec)
    assert "1" in r


def test_cardinality_spec_frozen():
    spec = CardinalitySpec(min=1, max=5)
    with pytest.raises(ValidationError):
        spec.min = 2  # type: ignore[misc,unused-ignore]


def test_cardinality_spec_contains_count_within_bounds():
    spec = CardinalitySpec(min=1, max=5)
    assert spec.contains(1)
    assert spec.contains(3)
    assert spec.contains(5)


def test_cardinality_spec_contains_count_outside_bounds():
    spec = CardinalitySpec(min=1, max=5)
    assert not spec.contains(0)
    assert not spec.contains(6)


def test_cardinality_spec_contains_unbounded():
    spec = CardinalitySpec(min=1, max=None)
    assert spec.contains(1)
    assert spec.contains(999999)
    assert not spec.contains(0)


# --- Cardinality tests ---


def test_cardinality_zero_or_one():
    spec = CardinalitySpec.parse("0..1")
    assert spec.min == 0
    assert spec.max == 1


def test_cardinality_one():
    spec = CardinalitySpec.parse("1..1")
    assert spec.min == 1
    assert spec.max == 1


def test_cardinality_zero_or_more():
    spec = CardinalitySpec.parse("0..*")
    assert spec.min == 0
    assert spec.max is None


def test_cardinality_zero_or_more_accepts_zero():
    """ZERO_OR_MORE (0..*) must accept count=0 -- participation is optional."""
    spec = CardinalitySpec.parse("0..*")
    assert spec.contains(0)
    assert spec.contains(1)
    assert spec.contains(999)


def test_cardinality_one_or_more():
    spec = CardinalitySpec.parse("1..*")
    assert spec.min == 1
    assert spec.max is None


def test_cardinality_one_or_more_rejects_zero():
    """ONE_OR_MORE (1..*) must reject count=0 -- participation is mandatory."""
    spec = CardinalitySpec.parse("1..*")
    assert not spec.contains(0)
    assert spec.contains(1)
    assert spec.contains(999)


def test_cardinality_zero_or_more_vs_one_or_more():
    """The semantic difference: both accept high counts, but only ZERO_OR_MORE
    accepts zero.  This is the core distinction between optional and mandatory
    participation."""
    zero_plus = CardinalitySpec.parse("0..*")
    one_plus = CardinalitySpec.parse("1..*")

    # Both accept count > 0
    assert zero_plus.contains(5)
    assert one_plus.contains(5)

    # Only ZERO_OR_MORE accepts count = 0
    assert zero_plus.contains(0)
    assert not one_plus.contains(0)


def test_cardinality_custom():
    custom = CardinalitySpec(min=2, max=5)
    assert custom.min == 2
    assert custom.max == 5
    assert custom.contains(3)
    assert not custom.contains(1)


# --- EntityType tests ---


def test_entity_type_node_value():
    assert EntityType.NODE.value == "node"


def test_entity_type_relationship_value():
    assert EntityType.RELATIONSHIP.value == "relationship"


# --- Severity tests ---


def test_severity_levels():
    assert Severity.ERROR.value == "error"
    assert Severity.WARNING.value == "warning"
    assert Severity.INFO.value == "info"


def test_severity_ordering():
    # ERROR is more severe than WARNING
    assert Severity.ERROR.value < Severity.WARNING.value  # alphabetical


# --- PropertyRequired / resolve_type_info tests ---


@pytest.mark.parametrize(
    ("aspect", "expected"),
    [("python_type", str), ("is_required", True), ("default", PydanticUndefined)],
)
def test_resolve_type_info_required_str(aspect: str, expected: object) -> None:
    """A required string keeps its concrete type and absent default."""
    info = resolve_type_info(FieldInfo(annotation=str))
    assert getattr(info, aspect) is expected


@pytest.mark.parametrize(
    ("aspect", "expected"), [("python_type", str), ("is_required", False)]
)
def test_resolve_type_info_optional_str(aspect: str, expected: object) -> None:
    """A defaulted optional string is not required in input."""
    info = resolve_type_info(FieldInfo(annotation=Optional[str], default=None))
    assert getattr(info, aspect) is expected


@pytest.mark.parametrize(
    ("aspect", "expected"), [("python_type", int), ("is_required", True)]
)
def test_resolve_type_info_int(aspect: str, expected: object) -> None:
    """A required integer keeps its concrete type."""
    info = resolve_type_info(FieldInfo(annotation=int))
    assert getattr(info, aspect) is expected


@pytest.mark.parametrize(
    ("aspect", "expected"), [("python_type", list), ("is_required", True)]
)
def test_resolve_type_info_list_of_str(aspect: str, expected: object) -> None:
    """A required parameterized list resolves to the list comparison type."""
    info = resolve_type_info(FieldInfo(annotation=list[str]))
    assert getattr(info, aspect) is expected


@pytest.mark.parametrize(
    ("aspect", "expected"), [("python_type", int), ("is_required", False)]
)
def test_resolve_type_info_optional_int(aspect: str, expected: object) -> None:
    """A defaulted optional integer is not required in input."""
    info = resolve_type_info(FieldInfo(annotation=Optional[int], default=None))
    assert getattr(info, aspect) is expected


@pytest.mark.parametrize(
    ("aspect", "expected"), [("python_type", str), ("is_required", False)]
)
def test_resolve_type_info_union_none(aspect: str, expected: object) -> None:
    """Native nullable union syntax preserves defaulted input semantics."""
    info = resolve_type_info(FieldInfo(annotation=str | None, default=None))
    assert getattr(info, aspect) is expected
