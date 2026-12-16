"""Generate GQLAlchemy Node/Relationship classes from an Orthograph model.

Translates Pydantic v2 model definitions to GQLAlchemy-compatible classes at
runtime.  Generated classes are internal; consumers never use them directly.
"""

from copy import copy
from dataclasses import dataclass, field
from typing import Any

from pydantic import AliasChoices, AliasPath, ValidationError
from pydantic_core import InitErrorDetails, PydanticUndefined

from orthograph.dependencies import require
from orthograph.graph_definition.graph_definition import GraphDefinition
from orthograph.graph_definition.models import NodeModel, RelationshipModel


require("gqlalchemy")

from gqlalchemy import Node as GqaNode  # noqa: E402
from gqlalchemy import Relationship as GqaRelationship  # noqa: E402


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GqlAlchemySchema:
    """Generated GQLAlchemy classes indexed by label/type."""

    node_classes: dict[str, type[GqaNode]] = field(default_factory=dict)
    rel_classes: dict[str, type[GqaRelationship]] = field(default_factory=dict)

    def get_node_class(self, label: str) -> type[GqaNode]:
        """Return the generated GQLAlchemy Node class for ``label``.

        Raises
        ------
        KeyError
            If ``label`` is not in the schema.
        """
        try:
            return self.node_classes[label]
        except KeyError:
            raise KeyError(
                f"Unknown node label '{label}'. "
                f"Available: {sorted(self.node_classes.keys())}"
            ) from None

    def get_rel_class(self, rel_type: str) -> type[GqaRelationship]:
        """Return the generated GQLAlchemy Relationship class for ``rel_type``.

        Raises
        ------
        KeyError
            If ``rel_type`` is not in the schema.
        """
        try:
            return self.rel_classes[rel_type]
        except KeyError:
            raise KeyError(
                f"Unknown relationship type '{rel_type}'. "
                f"Available: {sorted(self.rel_classes.keys())}"
            ) from None


def generate_gqlalchemy_classes(
    graph_definition: GraphDefinition,
) -> GqlAlchemySchema:
    """Generate GQLAlchemy Node/Relationship classes from ``graph_definition``."""
    node_classes: dict[str, type[GqaNode]] = {}
    for node_type in graph_definition.node_types:
        cls = _build_node_class(node_type)
        node_classes[node_type.__label__] = cls

    rel_classes: dict[str, type[GqaRelationship]] = {}
    for rel_type in graph_definition.relationship_types:
        cls = _build_rel_class(rel_type)
        rel_classes[rel_type.__label__] = cls

    return GqlAlchemySchema(
        node_classes=node_classes,
        rel_classes=rel_classes,
    )


# ---------------------------------------------------------------------------
# Internal: class builders
# ---------------------------------------------------------------------------


def _build_node_class(node_type: type[NodeModel]) -> type[GqaNode]:
    """Create a GQLAlchemy Node subclass from an Orthograph NodeModel."""
    label = node_type.__label__
    annotations, defaults = _extract_fields(node_type)
    class_name = f"_Gqa_{label}_Node"

    namespace: dict[str, Any] = {
        "__annotations__": annotations,
        "__init__": _init_generated,
        "model_config": {
            key: value
            for key, value in node_type.model_config.items()
            if key in {"populate_by_name", "validate_by_name", "validate_by_alias"}
        },
        **defaults,
    }

    # Use the label= kwarg to set GQLAlchemy's label via its metaclass
    cls = type(class_name, (GqaNode,), namespace)
    setattr(cls, "label", label)
    setattr(cls, "labels", {label})

    return cls


def _build_rel_class(
    rel_type: type[RelationshipModel],
) -> type[GqaRelationship]:
    """Create a GQLAlchemy Relationship subclass from an Orthograph model."""
    rel_label = rel_type.__label__
    annotations, defaults = _extract_fields(rel_type)
    class_name = f"_Gqa_{rel_label}_Rel"

    namespace: dict[str, Any] = {
        "__annotations__": annotations,
        "__init__": _init_generated,
        "model_config": {
            key: value
            for key, value in rel_type.model_config.items()
            if key in {"populate_by_name", "validate_by_name", "validate_by_alias"}
        },
        **defaults,
    }

    cls = type(class_name, (GqaRelationship,), namespace)
    setattr(cls, "type", rel_label)

    return cls


def _has_field_input(
    model_cls: type[GqaNode] | type[GqaRelationship], name: str, data: dict[str, Any]
) -> bool:
    """Check accepted names and alias paths before vendor default insertion."""
    field_info = model_cls.model_fields[name]
    alias = field_info.validation_alias
    if alias is None:
        alias = field_info.alias
    if alias is None:
        return name in data
    config = model_cls.model_config
    if config.get("validate_by_alias", True):
        aliases = alias.choices if isinstance(alias, AliasChoices) else [alias]
        for choice in aliases:
            if isinstance(choice, AliasPath):
                if choice.search_dict_for_path(data) is not PydanticUndefined:
                    return True
            elif choice in data:
                return True
    by_name = config.get(
        "validate_by_name",
        config.get("populate_by_name", not config.get("validate_by_alias", True)),
    )
    return bool(by_name and name in data)


def _init_generated(self: GqaNode | GqaRelationship, **data: Any) -> None:
    """Reject missing required inputs before GQLAlchemy inserts nullable defaults."""
    missing: list[InitErrorDetails] = [
        {"type": "missing", "loc": (name,), "input": data}
        for name, field_info in type(self).model_fields.items()
        if field_info.is_required() and not _has_field_input(type(self), name, data)
    ]
    if missing:
        raise ValidationError.from_exception_data(type(self).__name__, missing)
    if isinstance(self, GqaNode):
        GqaNode.__init__(self, **data)
    else:
        GqaRelationship.__init__(self, **data)


# ---------------------------------------------------------------------------
# Internal: field extraction
# ---------------------------------------------------------------------------


def _extract_fields(
    model_cls: type[NodeModel] | type[RelationshipModel],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(annotations, defaults)`` suitable for a dynamic ``type()`` call.

    Completed fields preserve annotations, requiredness, literal defaults and
    factories. Copying FieldInfo prevents generated models mutating the source;
    no factory is executed during generation.
    """
    specs = model_cls.get_property_specs()
    annotations: dict[str, Any] = {}
    defaults: dict[str, Any] = {}

    for name, info in specs.items():
        annotations[name] = info.annotation
        defaults[name] = copy(model_cls.model_fields[name])

    return annotations, defaults
