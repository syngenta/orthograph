"""Property specification types for graph model introspection."""

import types
import typing
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, IntEnum, StrEnum

from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined


@dataclass(frozen=True)
class EnumDescriptor:
    """Portable native Enum structure, including ordered alias declarations."""

    name: str
    kind: str
    value_type: str
    members: tuple[tuple[str, str | int], ...]

    def build(self) -> type[Enum]:
        """Reconstruct a native functional Enum without importing user classes."""
        if self.kind == "str_enum":
            factory = typing.cast(typing.Callable[..., type[Enum]], Enum)
            return factory(self.name, self.members, type=str)
        base = {"enum": Enum, "int_enum": IntEnum, "strenum": StrEnum}[self.kind]
        return base(self.name, self.members)


def enum_descriptor(annotation: typing.Any) -> EnumDescriptor | None:
    """Describe a scalar native Enum or nullable Enum without class identity."""
    args = typing.get_args(annotation)
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        non_null = [arg for arg in args if arg is not type(None)]
        if len(non_null) == 1:
            annotation = non_null[0]
    if not isinstance(annotation, type) or not issubclass(annotation, Enum):
        if contains_enum(annotation):
            raise ValueError(
                "Enum collections, constraints and multitype unions are not portable"
            )
        return None
    kind = "enum"
    if issubclass(annotation, StrEnum):
        kind = "strenum"
    elif issubclass(annotation, IntEnum):
        kind = "int_enum"
    elif issubclass(annotation, str):
        kind = "str_enum"
    members = tuple(
        (name, member.value) for name, member in annotation.__members__.items()
    )
    value_types = {type(value) for _, value in members}
    if value_types not in ({str}, {int}):
        raise ValueError("Enum domain must be nonempty homogeneous exact str or int")
    value_type = "int" if value_types == {int} else "str"
    descriptor = EnumDescriptor(annotation.__name__, kind, value_type, members)
    native = descriptor.build()
    if annotation.__bases__ != native.__bases__:
        raise ValueError("Enum bases or kind are not portable native behavior")
    ignored = {
        "__module__",
        "__doc__",
        "__qualname__",
        "__firstlineno__",
        "__static_attributes__",
    }
    if annotation.__dict__.keys() - native.__dict__.keys() - ignored:
        raise ValueError("Enum custom methods or configuration are not portable")
    for key, value in annotation.__dict__.items():
        expected = native.__dict__.get(key)
        if isinstance(value, (classmethod, staticmethod)):
            value = value.__func__
            expected = (
                expected.__func__
                if isinstance(expected, (classmethod, staticmethod))
                else expected
            )
        if (callable(value) or isinstance(value, property)) and value is not expected:
            raise ValueError(f"Enum custom behavior {key!r} is not portable")
    return descriptor


def contains_enum(annotation: typing.Any) -> bool:
    """Recognize Enum-bearing annotations without reducing their structure."""
    return (
        isinstance(annotation, Enum)
        or isinstance(annotation, type)
        and issubclass(annotation, Enum)
        or any(contains_enum(arg) for arg in typing.get_args(annotation))
    )


@dataclass(frozen=True)
class TypeInfo:
    """Completed Pydantic field semantics, without evaluating its default factory."""

    annotation: typing.Any
    python_type: type
    """Concrete type used for database comparisons (first non-null union member)."""
    is_required: bool
    """Whether model input must supply this field."""
    is_nullable: bool
    """Whether the annotation allows None, independently of input requiredness."""
    default: typing.Any = PydanticUndefined
    default_factory: Callable[..., typing.Any] | None = None


def _allows_none(annotation: typing.Any) -> bool:
    """Recognize nullable scalar annotations without inspecting container members."""
    if annotation is typing.Any or annotation is type(None):
        return True
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin is typing.Literal:
        return any(value is None for value in args)
    if origin is typing.Annotated:
        return _allows_none(args[0])
    if origin is typing.Union or origin is types.UnionType:
        return any(_allows_none(member) for member in args)
    return False


def resolve_type_info(field: FieldInfo) -> TypeInfo:
    """Resolve a completed field, preserving its annotation and unevaluated defaults."""
    annotation = field.annotation
    origin = typing.get_origin(annotation)
    nullable = _allows_none(annotation)
    concrete = annotation
    if origin is typing.Union or origin is types.UnionType:
        args = typing.get_args(annotation)
        non_none_args = [a for a in args if a is not type(None)]
        concrete = non_none_args[0] if non_none_args else type(None)
    python_type = typing.get_origin(concrete) or concrete
    if not isinstance(python_type, type):
        python_type = type(python_type)
    return TypeInfo(
        annotation=annotation,
        python_type=python_type,
        is_required=field.is_required(),
        is_nullable=nullable,
        default=field.default,
        default_factory=field.default_factory,
    )
