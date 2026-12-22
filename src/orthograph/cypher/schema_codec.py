"""JSON-Schema round-trip helpers for CypherQuery Params / Identifiers models.

Two public functions:

* :func:`model_to_json_schema` — serialize a Pydantic model class to a JSON-Schema dict.
* :func:`model_from_json_schema` — reconstruct a Pydantic model from a JSON-Schema dict.

Only scalar types are supported on the file-authored path (int, str, float, bool).
A scalar may be paired with null in a two-branch anyOf. Other unions, nested
objects, arrays, enums, $ref, and allOf/oneOf are rejected with a
:class:`~orthograph.cypher.exceptions.CypherQueryDefinitionError`.
"""

from typing import Annotated, Any

from pydantic import BaseModel, Field, create_model

from orthograph.cypher.exceptions import CypherQueryDefinitionError


# Supported JSON-Schema scalar types → Python types.
_SCALAR_TYPE_MAP: dict[str, type] = {
    "integer": int,
    "string": str,
    "number": float,
    "boolean": bool,
}

_NUMERIC_CONSTRAINTS = {
    "minimum": "ge",
    "exclusiveMinimum": "gt",
    "maximum": "le",
    "exclusiveMaximum": "lt",
    "multipleOf": "multiple_of",
}
_STRING_CONSTRAINTS = {
    "minLength": "min_length",
    "maxLength": "max_length",
    "pattern": "pattern",
}
_METADATA = {"title", "description", "examples", "default", "deprecated"}


def model_to_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Thin wrapper over ``model.model_json_schema()``.

    Exists for symmetry and as a single seam to evolve the wire format later.
    """
    return model.model_json_schema()


def model_from_json_schema(
    schema: dict[str, Any],
    *,
    model_name: str | None = None,
) -> type[BaseModel]:
    """Reconstruct a Pydantic model from a JSON-Schema ``"object"`` dict.

    Field rules
    -----------
    * Field names  ← ``schema["properties"].keys()``
    * Only names in ``required`` must be supplied. Omitted fields use their
      literal default, or ``None`` if no default is specified.
    * Explicit null requires an ``anyOf`` of a scalar and null. Numeric bounds,
      multiples, string lengths and patterns apply to the scalar branch.
    * Model name   ← ``model_name`` arg, else ``schema.get("title")``, else
      ``"ReconstructedParams"``

    JSON-Schema type → Python type (scalar only)
    ---------------------------------------------
    ``"integer"`` → ``int``, ``"string"`` → ``str``,
    ``"number"``  → ``float``, ``"boolean"`` → ``bool``

    Raises
    ------
    CypherQueryDefinitionError
        * ``schema["type"] != "object"`` or ``"properties"`` missing.
        * A property uses an unsupported construct: ``$ref``, ``enum``,
          ``"type": "array"``/``"object"``, general unions, ``allOf``/``oneOf``,
          or a ``"type"`` not in the scalar table.
    """  # NOQA E501
    if schema.get("type") != "object":
        raise CypherQueryDefinitionError(
            f"schema_codec: expected schema type 'object', got {schema.get('type')!r}"
        )
    if "properties" not in schema:
        raise CypherQueryDefinitionError("schema_codec: schema is missing 'properties'")

    name = model_name or schema.get("title") or "ReconstructedParams"
    properties: dict[str, Any] = schema["properties"]
    required_names: set[str] = set(schema.get("required", []))

    field_definitions: dict[str, Any] = {}

    for field_name, prop in properties.items():
        annotation = _field_annotation(field_name, prop)
        default = ... if field_name in required_names else prop.get("default")
        field_definitions[field_name] = (annotation, default)

    return create_model(name, **field_definitions)


def _field_annotation(field_name: str, prop: dict[str, Any]) -> Any:
    """Decode a scalar or Pydantic's nullable scalar without widening unions."""
    prefix = f"schema_codec: field {field_name!r}"
    nullable = "anyOf" in prop
    scalar = prop
    if nullable:
        branches = prop["anyOf"]
        if (
            not isinstance(branches, list)
            or len(branches) != 2
            or {"type": "null"} not in branches
            or prop.keys() - _METADATA - {"anyOf"}
        ):
            raise CypherQueryDefinitionError(f"{prefix} uses unsupported anyOf")
        scalar = branches[1] if branches[0] == {"type": "null"} else branches[0]

    raw_type = scalar.get("type") if isinstance(scalar, dict) else None
    if not isinstance(raw_type, str) or raw_type not in _SCALAR_TYPE_MAP:
        raise CypherQueryDefinitionError(f"{prefix} uses unsupported type {raw_type!r}")

    constraints: dict[str, str] = {}
    if raw_type in ("integer", "number"):
        constraints = _NUMERIC_CONSTRAINTS
    elif raw_type == "string":
        constraints = _STRING_CONSTRAINTS

    unsupported = scalar.keys() - _METADATA - {"type"} - constraints.keys()
    if unsupported:
        raise CypherQueryDefinitionError(
            f"{prefix} uses unsupported constructs {sorted(unsupported)}"
        )

    annotation: Any = _SCALAR_TYPE_MAP[raw_type]
    options = {arg: scalar[key] for key, arg in constraints.items() if key in scalar}
    if options:
        annotation = Annotated[annotation, Field(**options)]
    return annotation | None if nullable else annotation
