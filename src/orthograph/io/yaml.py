"""YAML loading and saving for GraphDefinition definitions."""

from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from orthograph.graph_definition.graph_definition import GraphDefinition
from orthograph.graph_definition.models import (
    CardinalitySpec,
    ConditionalCardinality,
    ConditionalRule,
    NodeModel,
    PropMatch,
    RelationshipModel,
)
from orthograph.graph_definition.property_spec import (
    EnumDescriptor,
    TypeInfo,
    contains_enum,
    enum_descriptor,
)


# Map YAML type strings to Python types
_TYPE_MAP: dict[str, type] = {
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "list": list,
    "dict": dict,
}


def load_yaml_string(content: str) -> GraphDefinition:
    """Load a GraphDefinition from a YAML string."""
    data = yaml.safe_load(content)
    return _build_model(data)


def load_yaml_file(path: Path) -> GraphDefinition:
    """Load a GraphDefinition from a YAML file."""
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")
    content = path.read_text(encoding="utf-8")
    return load_yaml_string(content)


def save_yaml_file(graph_definition: GraphDefinition, path: Path) -> None:
    """Save a GraphDefinition to a YAML file."""
    data = _serialize_model(graph_definition)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, default_flow_style=False, sort_keys=False)


def _build_model(data: dict[str, Any]) -> GraphDefinition:
    """Build a GraphDefinition from parsed YAML data."""
    if not isinstance(data, dict):
        raise TypeError(
            f"Expected a YAML mapping at the top level, got {type(data).__name__}. "
            "Pass a Path object to load from a file."
        )
    if "name" not in data:
        raise ValueError("GraphDefinition YAML is missing required field 'name'.")
    name = data["name"]
    version = data.get("version")

    node_types_data = data.get("node_types", {})
    node_classes: dict[str, type[NodeModel]] = {}
    for label, spec in node_types_data.items():
        node_cls = _build_node_class(label, spec)
        node_classes[label] = node_cls

    rel_types_data = data.get("relationship_types", [])
    rel_classes: list[type[RelationshipModel]] = []
    for entry in rel_types_data:
        if "label" not in entry:
            raise ValueError(
                "A relationship_types list entry is missing required field 'label'."
            )
        label = entry["label"]
        rel_cls = _build_rel_class(label, entry)
        rel_classes.append(rel_cls)

    return GraphDefinition(
        name=name,
        version=version,
        node_types=list(node_classes.values()),
        relationship_types=rel_classes,
    )


def _build_node_class(label: str, spec: dict[str, Any]) -> type[NodeModel]:
    """Dynamically create a NodeModel subclass from YAML spec."""
    uid_field = spec.get("uid_field")
    optional = spec.get("optional", True)
    properties = spec.get("properties", {})

    annotations, defaults = _property_fields(properties)

    namespace: dict[str, Any] = {
        "__annotations__": annotations,
        "__label__": label,
        "__uid_field__": uid_field,
        "__optional__": optional,
        "__module__": __name__,
        "__qualname__": label,
    }
    namespace.update(defaults)

    cls = type(label, (NodeModel,), namespace)
    return cls


def _build_rel_class(
    label: str,
    spec: dict[str, Any],
) -> type[RelationshipModel]:
    """Dynamically create a RelationshipModel subclass from YAML spec."""
    if "source" not in spec:
        raise ValueError(
            f"Relationship type '{label}' is missing required field 'source'."
        )
    if "target" not in spec:
        raise ValueError(
            f"Relationship type '{label}' is missing required field 'target'."
        )
    source_label = spec["source"]
    target_label = spec["target"]
    directed = spec.get("directed", True)
    optional = spec.get("optional", True)
    properties = spec.get("properties", {})

    source_cardinality = _parse_cardinality(spec.get("source_cardinality"))
    target_cardinality = _parse_cardinality(spec.get("target_cardinality"))

    annotations, defaults = _property_fields(properties)

    namespace: dict[str, Any] = {
        "__annotations__": annotations,
        "__label__": label,
        "__source_label__": source_label,
        "__target_label__": target_label,
        "__directed__": directed,
        "__optional__": optional,
        "__source_cardinality__": source_cardinality,
        "__target_cardinality__": target_cardinality,
        "__module__": __name__,
        "__qualname__": label,
    }
    namespace.update(defaults)

    cls = type(label, (RelationshipModel,), namespace)
    return cls


def _property_fields(
    properties: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read independent semantics; legacy required:false still defaults to None."""
    annotations: dict[str, Any] = {}
    defaults: dict[str, Any] = {}
    for name, spec in properties.items():
        python_type = _resolve_yaml_type(spec)
        options = spec if isinstance(spec, dict) else {}
        if "default_factory" in options:
            raise ValueError(
                f"Property {name!r}: YAML does not support default_factory"
            )
        required = options.get("required", "default" not in options)
        nullable = options.get("nullable", not required)
        if not isinstance(required, bool) or not isinstance(nullable, bool):
            raise ValueError(
                f"Property {name!r}: required and nullable must be booleans"
            )
        annotations[name] = python_type | None if nullable else python_type
        if required:
            if "default" in options:
                raise ValueError(
                    f"Property {name!r}: required:true cannot have a default"
                )
        elif "default" in options:
            default = options["default"]
            if issubclass(python_type, Enum) and isinstance(default, dict):
                if set(default) != {"member"} or not isinstance(default["member"], str):
                    raise ValueError(f"Property {name!r}: invalid Enum member default")
                try:
                    default = python_type[default["member"]]
                except KeyError as exc:
                    raise ValueError(
                        f"Property {name!r}: unknown Enum member default"
                    ) from exc
            elif (
                issubclass(python_type, Enum)
                and default is not None
                and type(default) not in (str, int, float, bool)
            ):
                raise ValueError(
                    f"Property {name!r}: Enum default must be a scalar or member"
                )
            defaults[name] = default
        elif nullable:
            defaults[name] = None
        else:
            raise ValueError(
                f"Property {name!r}: non-required non-nullable needs a default"
            )
    return annotations, defaults


def _resolve_yaml_type(prop_spec: Any) -> type:
    """Resolve a YAML property spec to a Python type."""
    if isinstance(prop_spec, dict):
        type_str = prop_spec.get("type", "str")
        if "enum" in prop_spec or type_str == "enum":
            if type_str != "enum" or prop_spec.keys() - {
                "type",
                "enum",
                "required",
                "nullable",
                "default",
                "default_factory",
            }:
                raise ValueError(
                    "Enum property requires type: enum and supported field semantics"
                )
        if type_str == "enum":
            return _load_enum(prop_spec.get("enum"))
    elif isinstance(prop_spec, str):
        type_str = prop_spec
        if type_str == "enum":
            raise ValueError("Enum property needs an explicit descriptor")
    else:
        type_str = "str"
    return _TYPE_MAP.get(type_str, str)


def _load_enum(descriptor: Any) -> type[Enum]:
    """Validate the portable schema before constructing a native functional Enum."""
    if not isinstance(descriptor, dict) or set(descriptor) != {
        "name",
        "kind",
        "value_type",
        "members",
    }:
        raise ValueError("Enum descriptor needs name, kind, value_type and members")
    name, kind, value_type = (
        descriptor["name"],
        descriptor["kind"],
        descriptor["value_type"],
    )
    if not isinstance(name, str) or not name:
        raise ValueError("Enum name must be a nonempty string")
    if not isinstance(kind, str) or kind not in {
        "enum",
        "str_enum",
        "int_enum",
        "strenum",
    }:
        raise ValueError("Enum kind is not portable")
    if not isinstance(value_type, str) or value_type not in {"str", "int"}:
        raise ValueError("Enum value_type must be str or int")
    if (
        kind in {"str_enum", "strenum"}
        and value_type != "str"
        or kind == "int_enum"
        and value_type != "int"
    ):
        raise ValueError("Enum kind and value_type disagree")
    entries = descriptor["members"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("Enum members must be a nonempty ordered list")
    members: list[tuple[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"name", "value"}:
            raise ValueError("Enum member needs exactly name and value")
        key, value = entry["name"], entry["value"]
        if (
            not isinstance(key, str)
            or not key
            or key == "mro"
            or key.startswith("_")
            and key.endswith("_")
        ):
            raise ValueError("Enum member name is invalid")
        if (
            key in {key for key, _ in members}
            or type(value) is not _TYPE_MAP[value_type]
        ):
            raise ValueError(
                "Enum member names must be unique and values homogeneous exact scalars"
            )
        members.append((key, value))
    try:
        return EnumDescriptor(name, kind, value_type, tuple(members)).build()
    except (TypeError, ValueError) as exc:
        raise ValueError("Enum descriptor cannot construct a native Enum") from exc


def _parse_cardinality(
    spec: "str | dict[str, Any] | None",
) -> CardinalitySpec | ConditionalCardinality:
    """Parse a cardinality spec from YAML.

    Accepts:
    - ``None`` → default ``0..*``
    - a notation string (``"1..*"``) → parsed via :meth:`CardinalitySpec.parse`
    - the legacy flat ``{min, max}`` dict form (backward-compat)
    - the conditional form ``{conditional: {rules: [...], default: ...}}``
    """
    if spec is None:
        return CardinalitySpec(min=0, max=None)
    if isinstance(spec, str):
        return CardinalitySpec.parse(spec)
    if "conditional" in spec:
        return _parse_conditional_cardinality(spec["conditional"])
    min_val = spec.get("min", 0)
    max_val = spec.get("max")  # None means unbounded
    return CardinalitySpec(min=min_val, max=max_val)


def _parse_conditional_cardinality(
    data: dict[str, Any],
) -> ConditionalCardinality:
    """Parse the ``conditional`` sub-map into a :class:`ConditionalCardinality`.

    The ``default`` and per-rule bound leaves may be either a notation string
    (``"1..*"``) or the legacy ``{min, max}`` dict (backward-compat read path).
    """
    default = _parse_cardinality(data["default"])
    assert isinstance(default, CardinalitySpec)
    rules: list[ConditionalRule] = []
    for entry in data.get("rules", []):
        when = entry.get("when", {})
        source_conds = when.get("source", {}) or {}
        target_conds = when.get("target", {}) or {}
        # Rule bound: notation string takes precedence; fall back to min/max keys.
        if "spec" in entry:
            rule_spec = _parse_cardinality(entry["spec"])
        else:
            rule_spec = CardinalitySpec(min=entry.get("min", 0), max=entry.get("max"))
        assert isinstance(rule_spec, CardinalitySpec)
        rules.append(
            ConditionalRule(
                source=PropMatch(source_conds),
                target=PropMatch(target_conds),
                spec=rule_spec,
            )
        )
    return ConditionalCardinality(rules=tuple(rules), default=default)


def _serialize_model(graph_definition: GraphDefinition) -> dict[str, Any]:
    """Serialize a GraphDefinition to a YAML-compatible dict."""
    data: dict[str, Any] = {
        "name": graph_definition.name,
    }
    if graph_definition.version:
        data["version"] = graph_definition.version

    node_types: dict[str, Any] = {}
    for nt in sorted(graph_definition.node_types, key=lambda node: node.__label__):
        node_spec = _serialize_node_type(nt)
        node_types[nt.__label__] = node_spec
    data["node_types"] = node_types

    rel_types: list[dict[str, Any]] = []
    for rt in sorted(graph_definition.relationship_types, key=lambda r: r.rel_key()):
        rel_spec = _serialize_rel_type(rt)
        rel_spec["label"] = rt.__label__
        # Reorder so label is first for readability
        rel_entry: dict[str, Any] = {"label": rel_spec.pop("label")}
        rel_entry.update(rel_spec)
        rel_types.append(rel_entry)
    data["relationship_types"] = rel_types

    return data


def _serialize_node_type(nt: type[NodeModel]) -> dict[str, Any]:
    """Serialize a NodeModel class to a YAML-compatible dict."""
    _check_enum_model(nt)
    spec: dict[str, Any] = {}
    if nt.__uid_field__:
        spec["uid_field"] = nt.__uid_field__
    if not nt.__optional__:
        spec["optional"] = False

    spec["properties"] = _serialize_properties(nt.get_property_specs())
    return spec


def _serialize_rel_type(
    rt: type[RelationshipModel],
) -> dict[str, Any]:
    """Serialize a RelationshipModel class to a YAML-compatible dict."""
    _check_enum_model(rt)
    spec: dict[str, Any] = {
        "source": rt.__source_label__,
        "target": rt.__target_label__,
        "directed": rt.__directed__,
    }
    if not rt.__optional__:
        spec["optional"] = False

    spec["source_cardinality"] = _serialize_cardinality(rt.source_cardinality())
    spec["target_cardinality"] = _serialize_cardinality(rt.target_cardinality())

    props = _serialize_properties(rt.get_property_specs())
    if props:
        spec["properties"] = props

    return spec


def _check_enum_model(model: type[NodeModel] | type[RelationshipModel]) -> None:
    """Refuse to drop extra field or model semantics around portable Enum fields."""
    fields = [
        field
        for field in model.model_fields.values()
        if contains_enum(field.annotation)
    ]
    if not fields:
        return
    if model.model_config:
        raise ValueError("Enum model configuration is not portable in YAML")
    decorators = model.__pydantic_decorators__
    if any(
        getattr(decorators, key)
        for key in (
            "validators",
            "field_validators",
            "root_validators",
            "field_serializers",
            "model_serializers",
            "model_validators",
            "computed_fields",
        )
    ):
        raise ValueError(
            "Enum model validators and serializers are not portable in YAML"
        )
    for field in fields:
        plain = FieldInfo(
            annotation=field.annotation,
            default=field.default,
            default_factory=field.default_factory,
        )
        if field.asdict() != plain.asdict():
            raise ValueError(
                "Enum field constraints or configuration are not portable in YAML"
            )


def _serialize_properties(specs: dict[str, TypeInfo]) -> dict[str, Any]:
    """Emit independent field semantics, including literal None defaults."""
    properties: dict[str, Any] = {}
    for name, info in sorted(specs.items()):
        if info.default_factory is not None:
            raise ValueError(
                f"Property {name!r}: YAML does not support default_factory"
            )
        options: dict[str, Any] = {
            "type": _reverse_type_map(info.python_type),
            "required": info.is_required,
            "nullable": info.is_nullable,
        }
        descriptor = enum_descriptor(info.annotation)
        if descriptor is not None:
            options["type"] = "enum"
            options["enum"] = {
                "name": descriptor.name,
                "kind": descriptor.kind,
                "value_type": descriptor.value_type,
                "members": [
                    {"name": key, "value": value} for key, value in descriptor.members
                ],
            }
        if info.default is not PydanticUndefined:
            default = info.default
            if descriptor is not None and isinstance(default, Enum):
                if type(default) is not info.python_type:
                    raise ValueError(
                        f"Property {name!r}: default belongs to another Enum"
                    )
                default = {"member": default.name}
            elif (
                descriptor is not None
                and default is not None
                and type(default) not in (str, int, float, bool)
            ):
                raise ValueError(
                    f"Property {name!r}: Enum default must be a scalar or member"
                )
            options["default"] = default
        properties[name] = options
    return properties


def _serialize_cardinality(
    cardinality: CardinalitySpec | ConditionalCardinality,
) -> "str | dict[str, Any]":
    """Serialize a cardinality value to a YAML-compatible form.

    Flat :class:`CardinalitySpec` emits a notation string (``"1..*"``).
    :class:`ConditionalCardinality` emits the ``{conditional: ...}`` dict.
    """
    if isinstance(cardinality, ConditionalCardinality):
        return {"conditional": _serialize_conditional_cardinality(cardinality)}
    return cardinality.notation


def _serialize_conditional_cardinality(
    card: ConditionalCardinality,
) -> dict[str, Any]:
    """Serialize a ConditionalCardinality to the YAML conditional sub-map.

    Per-rule bound leaves and the default are emitted as notation strings.
    """
    rules: list[dict[str, Any]] = []
    for rule in card.rules:
        entry: dict[str, Any] = {
            "when": {
                "source": dict(rule.source.conditions),
                "target": dict(rule.target.conditions),
            },
            "spec": rule.spec.notation,
        }
        rules.append(entry)
    return {
        "rules": rules,
        "default": card.default.notation,
    }


def _reverse_type_map(python_type: type) -> str:
    """Convert a Python type back to a YAML type string."""
    for name, t in _TYPE_MAP.items():
        if t is python_type:
            return name
    return "str"
