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


def enum_descriptor(annotation: typing.Any) -> EnumDescriptor | None:
    """Describe a scalar native Enum or nullable Enum without class identity."""
    args = typing.get_args(annotation)
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        non_null = [arg for arg in args if arg is not type(None)]
        if len(non_null) == 1:
            annotation = non_null[0]
    if not isinstance(annotation, type) or not issubclass(annotation, Enum):
        return None
    kind = "enum"
    if issubclass(annotation, StrEnum):
        kind = "strenum"
    elif issubclass(annotation, IntEnum):
        kind = "int_enum"
    elif issubclass(annotation, str):
        kind = "str_enum"
    members = tuple((name, member.value) for name, member in annotation.__members__.items())
    value_type = "int" if members and type(members[0][1]) is int else "str"
    return EnumDescriptor(annotation.__name__, kind, value_type, members)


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
