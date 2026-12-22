"""Tests for src/orthograph/cypher/schema_codec.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel, Field, ValidationError

from orthograph import queries
from orthograph.cypher.bindings import NoParams
from orthograph.cypher.exceptions import CypherQueryDefinitionError
from orthograph.cypher.query import CypherQuery
from orthograph.cypher.schema_codec import model_from_json_schema, model_to_json_schema


# ---------------------------------------------------------------------------
# Round-trip helpers
# ---------------------------------------------------------------------------


def test_round_trip_required_and_optional_int() -> None:
    """Round-trip: one required int, one optional int with default 10."""

    class SomeParams(BaseModel):
        released: int
        limit: int = 10

    schema = model_to_json_schema(SomeParams)
    rebuilt = model_from_json_schema(schema)

    assert set(rebuilt.model_fields) == {"released", "limit"}
    assert rebuilt.model_fields["released"].is_required()
    assert not rebuilt.model_fields["limit"].is_required()
    assert rebuilt.model_fields["limit"].default == 10


def test_round_trip_no_params() -> None:
    """Round-trip NoParams → zero-field model."""
    schema = model_to_json_schema(NoParams)
    rebuilt = model_from_json_schema(schema)
    assert rebuilt.model_fields == {}


def test_round_trip_scalar_types() -> None:
    """Each scalar type survives the round-trip."""

    class AllScalars(BaseModel):
        a: int
        b: str
        c: float
        d: bool

    schema = model_to_json_schema(AllScalars)
    rebuilt = model_from_json_schema(schema)
    assert set(rebuilt.model_fields) == {"a", "b", "c", "d"}


def test_required_optional_split_in_validate() -> None:
    """Required field must be supplied; optional field can be omitted."""

    class Params(BaseModel):
        a: int
        b: int = 5

    schema = model_to_json_schema(Params)
    rebuilt = model_from_json_schema(schema)

    # Can construct with only required field.
    instance = rebuilt.model_validate({"a": 42})
    assert instance.a == 42  # type: ignore[attr-defined]
    # Optional field uses the default from the schema (5).
    assert instance.b == 5  # type: ignore[attr-defined]

    # Required field missing → ValidationError.
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        rebuilt.model_validate({})


def test_model_name_from_argument() -> None:
    """model_name argument takes priority over schema title."""

    class Foo(BaseModel):
        x: int

    schema = model_to_json_schema(Foo)
    rebuilt = model_from_json_schema(schema, model_name="CustomName")
    assert rebuilt.__name__ == "CustomName"


def test_model_name_from_schema_title() -> None:
    """Falls back to schema title when model_name not given."""

    class MyParams(BaseModel):
        x: int

    schema = model_to_json_schema(MyParams)
    rebuilt = model_from_json_schema(schema)
    assert rebuilt.__name__ == "MyParams"


def test_model_name_default() -> None:
    """Falls back to 'ReconstructedParams' when no title and no model_name."""
    schema = {"type": "object", "properties": {}}
    rebuilt = model_from_json_schema(schema)
    assert rebuilt.__name__ == "ReconstructedParams"


# ---------------------------------------------------------------------------
# Unsupported construct errors
# ---------------------------------------------------------------------------


def test_error_nested_object() -> None:
    schema = {
        "type": "object",
        "properties": {"nested": {"type": "object", "properties": {}}},
    }
    with pytest.raises(CypherQueryDefinitionError, match="nested"):
        model_from_json_schema(schema)


def test_error_array() -> None:
    schema = {
        "type": "object",
        "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
    }
    with pytest.raises(CypherQueryDefinitionError, match="tags"):
        model_from_json_schema(schema)


def test_error_enum() -> None:
    schema = {
        "type": "object",
        "properties": {"status": {"type": "string", "enum": ["active", "inactive"]}},
    }
    with pytest.raises(CypherQueryDefinitionError, match="status"):
        model_from_json_schema(schema)


def test_error_ref() -> None:
    schema = {
        "type": "object",
        "properties": {"item": {"$ref": "#/$defs/Item"}},
    }
    with pytest.raises(CypherQueryDefinitionError, match="item"):
        model_from_json_schema(schema)


def test_error_unknown_scalar_type() -> None:
    schema = {
        "type": "object",
        "properties": {"ts": {"type": "datetime"}},
    }
    with pytest.raises(CypherQueryDefinitionError, match="ts"):
        model_from_json_schema(schema)


def test_error_not_object_type() -> None:
    schema = {"type": "string"}
    with pytest.raises(CypherQueryDefinitionError):
        model_from_json_schema(schema)


def test_error_missing_properties() -> None:
    schema = {"type": "object"}
    with pytest.raises(CypherQueryDefinitionError):
        model_from_json_schema(schema)


@pytest.mark.parametrize("source", ["model", "json", "yaml"])
def test_nullable_query_parameters_round_trip(source: str, tmp_path: Path) -> None:
    class Params(BaseModel):
        count: int
        limit: int | None = Field(ge=1)
        offset: int | None = None
        label: str | None = Field("abc", min_length=2)
        enabled: bool = True

    query = CypherQuery(
        query_id="page",
        cypher_template="RETURN $count, $limit, $offset, $label, $enabled",
        params_schema=Params,
    )
    if source == "model":
        restored = CypherQuery.model_validate(query.model_dump())
    else:
        path = tmp_path / f"catalogue.{source}"
        dump = json.dumps if source == "json" else yaml.safe_dump
        path.write_text(dump([query.model_dump(mode="json")]), encoding="utf-8")
        (restored,) = queries.load_catalogue(path).queries()
        assert isinstance(restored, CypherQuery)

    rebuilt = restored.params_schema
    for data in (
        {"count": 2, "limit": None},
        {"count": 2, "limit": 1, "offset": 0, "label": None},
    ):
        assert (
            rebuilt.model_validate(data).model_dump()
            == Params.model_validate(data).model_dump()
        )

    for invalid in (
        {"count": 2},
        {"count": None, "limit": 1},
        {"count": 2, "limit": 0},
        {"count": 2, "limit": 1, "label": "x"},
        {"count": 2, "limit": None, "enabled": None},
    ):
        with pytest.raises(ValidationError):
            rebuilt.model_validate(invalid)


@pytest.mark.parametrize(
    "branches",
    [
        [{"type": "integer"}, {"type": "string"}],
        [{"type": "integer"}, {"type": "null"}, {"type": "string"}],
        [{"type": "array"}, {"type": "null"}],
        [{"type": "string", "enum": ["abc"]}, {"type": "null"}],
        [{"type": "null"}, {"type": "null"}],
    ],
)
def test_unsupported_unions(branches: list[dict[str, object]]) -> None:
    schema = {"type": "object", "properties": {"x": {"anyOf": branches}}}
    with pytest.raises(CypherQueryDefinitionError, match="field 'x'"):
        model_from_json_schema(schema)


def test_default_does_not_make_a_scalar_nullable() -> None:
    class Params(BaseModel):
        limit: int = 5

    rebuilt = model_from_json_schema(model_to_json_schema(Params))
    assert rebuilt().model_dump() == {"limit": 5}
    with pytest.raises(ValidationError):
        rebuilt.model_validate({"limit": None})
