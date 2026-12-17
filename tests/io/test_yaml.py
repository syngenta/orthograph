"""Tests for orthograph.io.yaml -- YAML config loading/saving."""

from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, cast

import pytest
import yaml
from pydantic import Field, ValidationError, field_serializer, field_validator
from pydantic_core import PydanticUndefined

from orthograph.compare import definitions
from orthograph.definition import load_from_file, save_to_file
from orthograph.graph_definition.graph_definition import GraphDefinition
from orthograph.graph_definition.models import (
    CardinalitySpec,
    ConditionalCardinality,
    ConditionalRule,
    NodeModel,
    PropMatch,
    RelationshipModel,
)
from orthograph.io.yaml import load_yaml_file, load_yaml_string, save_yaml_file


def test_public_enum_roundtrip_preserves_members(
    tmp_path: Path, enum_definition: GraphDefinition
) -> None:
    """Public persistence retains native Enum names, ordered members and aliases."""
    path = tmp_path / "enums.yaml"
    save_to_file(enum_definition, path)
    loaded = load_from_file(path)
    original = (enum_definition.relationship_types or enum_definition.node_types)[0]
    restored = (loaded.relationship_types or loaded.node_types)[0]
    before = cast(type[Enum], original.get_property_specs()["value"].python_type)
    after = cast(type[Enum], restored.get_property_specs()["value"].python_type)
    assert (after.__name__, list(after.__members__.items())) == (
        before.__name__,
        [(name, after(member.value)) for name, member in before.__members__.items()],
    )


@pytest.mark.parametrize(
    "default_kind", ["member", "scalar", "outside", "none", "absent"]
)
@pytest.mark.parametrize("nullable", [False, True])
def test_public_enum_roundtrip_preserves_default_semantics(
    tmp_path: Path,
    portable_enum: type[Enum],
    enum_definition_factory: Callable[..., GraphDefinition],
    default_kind: str,
    nullable: bool,
) -> None:
    """Keep member, scalar, null and absent defaults distinct."""
    member = portable_enum.__members__["READY"]
    default = {
        "member": member,
        "scalar": member.value,
        "outside": "outside",
        "none": None,
        "absent": PydanticUndefined,
    }[default_kind]
    definition = enum_definition_factory(
        portable_enum | None if nullable else portable_enum, default
    )
    path = tmp_path / "default.yaml"
    save_to_file(definition, path)
    loaded = load_from_file(path)
    model = (loaded.relationship_types or loaded.node_types)[0]
    info = model.get_property_specs()["value"]
    actual: Any = info.default
    expected: Any
    if default_kind == "member":
        actual = (type(actual) is info.python_type, actual.name, actual.value)
        expected = (True, member.name, member.value)
    else:
        actual = (type(actual), actual)
        expected = (type(default), default)
    assert (actual, info.is_required, info.is_nullable) == (
        expected,
        default_kind == "absent",
        nullable,
    )


@pytest.mark.parametrize(
    "descriptor",
    [
        None,
        {},
        {"name": "Status"},
        {"kind": "flag"},
        {"kind": "str_enum", "value_type": "int"},
        {"value_type": "float"},
        {"name": 1},
        {"name": ""},
        {"members": []},
        {"members": {}},
        {"members": [None]},
        {"members": [{"name": "READY"}]},
        {"members": [{"name": "READY", "value": True}]},
        {"members": [{"name": "READY", "value": 1}]},
        {"members": [{"name": "READY", "value": ["ready"]}]},
        {
            "members": [
                {"name": "READY", "value": "ready"},
                {"name": "READY", "value": "done"},
            ]
        },
        {"members": [{"name": "_missing_", "value": "ready"}]},
        {"members": [{"name": "READY", "value": "ready", "extra": 1}]},
        {"custom": "behavior"},
    ],
)
def test_enum_yaml_rejects_malformed_descriptors(
    enum_yaml_property: dict[str, Any],
    descriptor: Any,
) -> None:
    """Invalid Enum descriptors fail explicitly rather than degrading to strings."""
    if isinstance(descriptor, dict):
        enum_yaml_property["enum"].update(descriptor)
        if descriptor == {} or set(descriptor) == {"name"}:
            enum_yaml_property["enum"] = descriptor
    else:
        enum_yaml_property["enum"] = descriptor
    with pytest.raises(ValueError, match="Enum"):
        load_yaml_string(
            yaml.safe_dump(
                {
                    "name": "Enums",
                    "node_types": {
                        "Item": {"properties": {"value": enum_yaml_property}}
                    },
                }
            )
        )


def test_enum_yaml_rejects_unsupported_native_domains_and_behavior(
    tmp_path: Path,
    unsupported_enum: type[Enum],
    enum_definition_factory: Callable[..., GraphDefinition],
) -> None:
    """Nonportable Enum domains and custom behavior cannot be silently approximated."""
    definition = enum_definition_factory(unsupported_enum)
    with pytest.raises(ValueError, match="Enum"):
        save_to_file(definition, tmp_path / "unsupported.yaml")


@pytest.mark.parametrize(
    "shape", ["list", "dict", "tuple", "union", "reverse_union", "annotated"]
)
def test_enum_yaml_rejects_unsupported_annotation_shapes(
    tmp_path: Path,
    portable_enum: type[Enum],
    enum_definition_factory: Callable[..., GraphDefinition],
    shape: str,
) -> None:
    """Reject Enum collections, multitype unions and constraints."""
    enum_type: Any = portable_enum
    annotation = {
        "list": list[enum_type],
        "dict": dict[str, enum_type],
        "tuple": tuple[enum_type, ...],
        "union": portable_enum | str,
        "reverse_union": str | portable_enum,
        "annotated": Annotated[portable_enum, Field(strict=True)],
    }[shape]
    with pytest.raises(ValueError, match="Enum"):
        save_to_file(enum_definition_factory(annotation), tmp_path / "shape.yaml")


@pytest.mark.parametrize(
    "custom",
    [
        "alias",
        "strict",
        "validate_default",
        "schema",
        "config",
        "validator",
        "serializer",
    ],
)
def test_enum_yaml_rejects_nonportable_field_and_model_behavior(
    tmp_path: Path,
    portable_enum: type[Enum],
    enum_definition_factory: Callable[..., GraphDefinition],
    custom: str,
) -> None:
    """Reject extra Pydantic semantics on Enum fields."""
    namespace: dict[str, Any] = {}
    field_options: dict[str, dict[str, Any]] = {
        "alias": {"alias": "status"},
        "strict": {"strict": True},
        "validate_default": {"validate_default": True},
        "schema": {"json_schema_extra": {"custom": 1}},
    }
    options = field_options.get(custom, {})
    if custom == "config":
        namespace["model_config"] = {"use_enum_values": True}
    elif custom == "validator":

        @field_validator("value")
        def validate_value(cls: Any, value: Any) -> Any:
            """Provide custom model behavior that cannot be exported."""
            return value

        namespace["validate_value"] = validate_value
    elif custom == "serializer":

        @field_serializer("value")
        def serialize_value(self: Any, value: Any) -> Any:
            """Provide custom model serialization that cannot be exported."""
            return value.value

        namespace["serialize_value"] = serialize_value
    with pytest.raises(ValueError, match="Enum"):
        save_to_file(
            enum_definition_factory(portable_enum, Field(**options), **namespace),
            tmp_path / "behavior.yaml",
        )


def test_enum_yaml_is_stable_across_registration_order(
    tmp_path: Path,
    portable_enum: type[Enum],
) -> None:
    """Registration order does not affect node, relationship or property YAML text."""
    texts = []
    for reverse in (False, True):
        annotations = {"z_value": portable_enum, "a_value": str}
        if reverse:
            annotations = dict(reversed(list(annotations.items())))
        nodes = [
            type(
                label,
                (NodeModel,),
                {"__label__": label, "__annotations__": annotations},
            )
            for label in ("Z", "A")
        ]
        rels = [
            type(
                label,
                (RelationshipModel,),
                {
                    "__label__": label,
                    "__source_label__": "A",
                    "__target_label__": "Z",
                    "__annotations__": annotations,
                },
            )
            for label in ("Z_LINK", "A_LINK")
        ]
        if reverse:
            nodes.reverse()
            rels.reverse()
        path = tmp_path / f"order-{reverse}.yaml"
        save_to_file(
            GraphDefinition(name="Enums", node_types=nodes, relationship_types=rels),
            path,
        )
        texts.append(path.read_text(encoding="utf-8"))
    assert texts[0] == texts[1]


@pytest.mark.parametrize(
    "input_kind",
    [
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
    ],
)
@pytest.mark.parametrize("nullable", [False, True])
def test_public_enum_roundtrip_validation_boundaries(
    tmp_path: Path,
    portable_enum: type[Enum],
    enum_definition_factory: Callable[..., GraphDefinition],
    input_kind: str,
    nullable: bool,
) -> None:
    """Preserve Pydantic acceptance, coercion and Enum member outputs."""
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
    assert (results[0] == results[1], results[1][0] != "error") == (True, accepted)


@pytest.mark.parametrize("default", ["outside", 99, 1.25, True, None])
def test_public_enum_roundtrip_keeps_unvalidated_scalar_defaults(
    tmp_path: Path,
    portable_enum: type[Enum],
    enum_definition_factory: Callable[..., GraphDefinition],
    default: Any,
) -> None:
    """Omitted input retains scalar defaults, including out-of-domain values."""
    path = tmp_path / "literal.yaml"
    save_to_file(enum_definition_factory(portable_enum, default), path)
    loaded = load_from_file(path)
    value = getattr(
        (loaded.relationship_types or loaded.node_types)[0].model_validate({}), "value"
    )
    assert (type(value), value) == (type(default), default)


def test_public_enum_yaml_text_is_idempotent(
    tmp_path: Path,
    enum_definition: GraphDefinition,
) -> None:
    """YAML1 to definition to YAML2 keeps identical text in this runtime."""
    first, second = tmp_path / "first.yaml", tmp_path / "second.yaml"
    save_to_file(enum_definition, first)
    save_to_file(load_from_file(first), second)
    assert first.read_text(encoding="utf-8") == second.read_text(encoding="utf-8")


def test_public_enum_roundtrip_has_no_definition_type_drift(
    tmp_path: Path,
    enum_definition: GraphDefinition,
) -> None:
    """Reconstructed native Enum definitions do not report false property type drift."""
    path = tmp_path / "comparison.yaml"
    save_to_file(enum_definition, path)
    assert definitions(enum_definition, load_from_file(path)).issues == []


def test_enum_yaml_rejects_factories_without_execution(
    tmp_path: Path,
    portable_enum: type[Enum],
    enum_definition_factory: Callable[..., GraphDefinition],
) -> None:
    """Enum export never evaluates a default factory."""
    calls: list[str] = []

    def factory() -> Enum:
        """Record forbidden factory evaluation."""
        calls.append("called")
        return portable_enum.__members__["READY"]

    definition = enum_definition_factory(portable_enum, Field(default_factory=factory))
    with pytest.raises(ValueError, match="default_factory"):
        save_to_file(definition, tmp_path / "factory.yaml")
    assert calls == []


@pytest.mark.parametrize("default_kind", ["foreign", "list", "dict"])
def test_enum_yaml_rejects_nonportable_native_defaults(
    tmp_path: Path,
    portable_enum: type[Enum],
    enum_definition_factory: Callable[..., GraphDefinition],
    default_kind: str,
) -> None:
    """Reject foreign members and container defaults."""
    foreign_type = cast(Callable[..., type[Enum]], Enum)("Other", {"READY": "ready"})
    foreign = foreign_type["READY"]
    default = {"foreign": foreign, "list": ["ready"], "dict": {"member": "READY"}}[
        default_kind
    ]
    with pytest.raises(ValueError, match="Enum"):
        save_to_file(
            enum_definition_factory(portable_enum, default), tmp_path / "bad.yaml"
        )


def test_enum_yaml_alias_default_resolves_to_native_member(
    enum_yaml_property: dict[str, Any],
) -> None:
    """Explicit alias defaults resolve canonically without validating bare scalars."""
    enum_yaml_property["enum"]["members"].insert(1, {"name": "ALIAS", "value": "ready"})
    enum_yaml_property.update(required=False, default={"member": "ALIAS"})
    loaded = load_yaml_string(
        yaml.safe_dump(
            {
                "name": "Enums",
                "node_types": {"Item": {"properties": {"value": enum_yaml_property}}},
            }
        )
    )
    info = loaded.node_types[0].get_property_specs()["value"]
    assert (type(info.default), info.default.name, info.default.value) == (
        info.python_type,
        "READY",
        "ready",
    )


@pytest.mark.parametrize(
    "options",
    [
        {"default": {"member": "MISSING"}, "required": False},
        {"default": {"member": 1}, "required": False},
        {"default": {"member": "READY", "extra": 1}, "required": False},
        {"default": {"value": "ready"}, "required": False},
        {"default": ["ready"], "required": False},
        {"enum": None},
        {"type": "list"},
        {"type": "str"},
        {"constraints": {"strict": True}},
        {"items": "str"},
        {"default_factory": "builtins.str"},
    ],
)
def test_enum_yaml_rejects_unsupported_property_representations(
    enum_yaml_property: dict[str, Any],
    options: dict[str, Any],
) -> None:
    """Enum property configuration and defaults cannot be reduced silently."""
    enum_yaml_property.update(options)
    with pytest.raises(ValueError):
        load_yaml_string(
            yaml.safe_dump(
                {
                    "name": "Enums",
                    "node_types": {
                        "Item": {"properties": {"value": enum_yaml_property}}
                    },
                }
            )
        )


@pytest.mark.parametrize("base", [NodeModel, RelationshipModel])
def test_yaml_rejects_factories_without_execution(
    tmp_path: Path, base: type[NodeModel] | type[RelationshipModel]
) -> None:
    """YAML rejects factory-backed fields rather than executing or losing them."""

    def forbidden_factory() -> str:
        """Fail if serialization attempts to materialize a default."""
        raise AssertionError("factory executed")

    model: Any = type(
        "Item",
        (base,),
        {
            "__label__": "Item",
            "__source_label__": "Endpoint",
            "__target_label__": "Endpoint",
            "__annotations__": {"value": str},
            "value": Field(default_factory=forbidden_factory),
        },
    )

    class Endpoint(NodeModel):
        __label__ = "Endpoint"

    definition = GraphDefinition(
        name="semantics",
        node_types=[model] if base is NodeModel else [Endpoint],
        relationship_types=[model] if base is RelationshipModel else [],
    )
    with pytest.raises(ValueError, match="value.*default_factory"):
        save_yaml_file(definition, tmp_path / "factory.yaml")


@pytest.mark.parametrize("factory", ["builtins.str", "null", "{callable: os.system}"])
def test_yaml_rejects_factory_loading(factory: str) -> None:
    """Safe YAML never treats a factory name or mapping as a loadable callable."""
    with pytest.raises(ValueError, match="value.*default_factory"):
        load_yaml_string(
            "name: semantics\nnode_types:\n  Item:\n    properties:\n"
            f"      value: {{type: str, default_factory: {factory}}}\n"
        )


@pytest.mark.parametrize(
    "spec",
    [
        "{type: str, required: false, nullable: false}",
        "{type: str, required: true, default: ready}",
        "{type: str, required: nope}",
        "{type: str, nullable: nope}",
    ],
)
def test_yaml_rejects_inconsistent_field_semantics(spec: str) -> None:
    """Invalid requiredness/default combinations cannot change the contract silently."""
    with pytest.raises(ValueError, match="value"):
        load_yaml_string(
            "name: semantics\nnode_types:\n  Item:\n    properties:\n"
            f"      value: {spec}\n"
        )


@pytest.mark.parametrize("data", [{}, {"value": None}, {"value": None, "uid": None}])
@pytest.mark.parametrize(("name", "expected"), [("value", None), ("uid", "ready")])
def test_yaml_models_validate_required_nullable_and_defaulted_uid(
    data: dict[str, object],
    name: str,
    expected: object,
) -> None:
    """YAML models enforce input requiredness independently of UID defaults."""
    definition = load_yaml_string(
        "name: semantics\nnode_types:\n  Item:\n    uid_field: uid\n    properties:\n"
        "      uid: {type: str, required: false, nullable: false, default: ready}\n"
        "      value: {type: int, required: true, nullable: true}\n"
    )
    model = definition.node_types[0]
    if data == {"value": None}:
        assert model.model_validate(data).model_dump()[name] == expected
    else:
        with pytest.raises(ValidationError):
            model.model_validate(data)


@pytest.mark.parametrize(
    ("name", "expected"), [("values", ["ready"]), ("mapping", {"count": 5})]
)
def test_yaml_roundtrip_literal_collection_defaults(
    tmp_path: Path, name: str, expected: object
) -> None:
    """Safe YAML round-trips list and mapping defaults without nullable widening."""

    class Item(NodeModel):
        __label__ = "Item"
        values: list[str] = ["ready"]
        mapping: dict[str, int] = {"count": 5}

    path = tmp_path / "collections.yaml"
    save_yaml_file(
        GraphDefinition(name="semantics", node_types=[Item], relationship_types=[]),
        path,
    )
    assert (
        load_yaml_file(path).node_types[0].model_validate({}).model_dump()[name]
        == expected
    )


@pytest.mark.parametrize("kind", ["node", "relationship"])
@pytest.mark.parametrize("aspect", ["is_required", "is_nullable", "default"])
@pytest.mark.parametrize("roundtrip", [False, True])
@pytest.mark.parametrize(
    ("spec", "required", "nullable", "default"),
    [
        (
            "{type: int, required: true, nullable: false}",
            True,
            False,
            PydanticUndefined,
        ),
        ("{type: int, required: true, nullable: true}", True, True, PydanticUndefined),
        ("{type: int, required: false, nullable: false, default: 5}", False, False, 5),
        (
            "{type: int, required: false, nullable: true, default: null}",
            False,
            True,
            None,
        ),
    ],
)
def test_yaml_roundtrip_independent_field_semantics(
    tmp_path: Path,
    kind: str,
    spec: str,
    required: bool,
    nullable: bool,
    default: object,
    aspect: str,
    roundtrip: bool,
) -> None:
    """Both entity kinds round-trip independent input and stored semantics."""
    properties = f"    properties:\n      value: {spec}\n"
    content = "name: semantics\nnode_types:\n  Item:\n"
    if kind == "node":
        content += properties
    else:
        content = "name: semantics\nnode_types:\n  Item: {}\n" + (
            "relationship_types:\n  - label: LINK\n    source: Item\n    target: Item\n"
            + properties
        )
    definition = load_yaml_string(content)
    path = tmp_path / "semantics.yaml"
    save_yaml_file(definition, path)
    reloaded = load_yaml_file(path)
    graph = reloaded if roundtrip else definition
    model = graph.node_types[0] if kind == "node" else graph.relationship_types[0]
    info = model.get_property_specs()["value"]
    expected = {"is_required": required, "is_nullable": nullable, "default": default}
    assert getattr(info, aspect) == expected[aspect]


@pytest.fixture()
def simple_yaml_content() -> str:
    return """\
name: "Filmography"
version: "1.0.0"

node_types:
  Person:
    uid_field: name
    properties:
      name: {type: str, required: true}
      age: {type: int, required: true}
      email: {type: str, required: false}

  Movie:
    uid_field: title
    properties:
      title: {type: str, required: true}
      year: {type: int, required: true}

relationship_types:
  - label: ACTED_IN
    source: Person
    target: Movie
    directed: true
    source_cardinality: {min: 0, max: null}
    target_cardinality: {min: 0, max: null}
    properties:
      role: {type: str, required: true}

  - label: DIRECTED
    source: Person
    target: Movie
    directed: true
"""


@pytest.fixture()
def simple_yaml_file(tmp_path: Path, simple_yaml_content: str) -> Path:
    p = tmp_path / "schema.yaml"
    p.write_text(simple_yaml_content)
    return p


# --- YAML loading tests ---


def test_yaml_load_from_string(simple_yaml_content: str) -> None:
    graph_definition = load_yaml_string(simple_yaml_content)
    assert isinstance(graph_definition, GraphDefinition)
    assert graph_definition.name == "Filmography"
    assert graph_definition.version == "1.0.0"


def test_yaml_load_node_types(simple_yaml_content: str) -> None:
    graph_definition = load_yaml_string(simple_yaml_content)
    assert graph_definition.node_labels == {"Person", "Movie"}


def test_yaml_node_uid_field(simple_yaml_content: str) -> None:
    graph_definition = load_yaml_string(simple_yaml_content)
    person = graph_definition.get_node_type("Person")
    assert person is not None
    assert person.__uid_field__ == "name"


def test_yaml_node_properties(simple_yaml_content: str) -> None:
    graph_definition = load_yaml_string(simple_yaml_content)
    person = graph_definition.get_node_type("Person")
    assert person is not None
    props = person.get_all_property_names()
    assert props == {"name", "age", "email"}


def test_yaml_required_vs_optional_properties(simple_yaml_content: str) -> None:
    graph_definition = load_yaml_string(simple_yaml_content)
    person = graph_definition.get_node_type("Person")
    assert person is not None
    required = person.get_required_property_names()
    assert "name" in required
    assert "age" in required
    assert "email" not in required


def test_yaml_load_relationship_types(simple_yaml_content: str) -> None:
    graph_definition = load_yaml_string(simple_yaml_content)
    assert graph_definition.relationship_labels == {"ACTED_IN", "DIRECTED"}


def test_yaml_relationship_endpoints(simple_yaml_content: str) -> None:
    graph_definition = load_yaml_string(simple_yaml_content)
    acted_in = graph_definition.get_relationship_types_by_label("ACTED_IN")[0]
    assert acted_in is not None
    assert acted_in.__source_label__ == "Person"
    assert acted_in.__target_label__ == "Movie"


def test_yaml_relationship_cardinality(simple_yaml_content: str) -> None:
    graph_definition = load_yaml_string(simple_yaml_content)
    acted_in = graph_definition.get_relationship_types_by_label("ACTED_IN")[0]
    assert acted_in is not None
    assert acted_in.__source_cardinality__ == CardinalitySpec(min=0, max=None)
    assert acted_in.__target_cardinality__ == CardinalitySpec(min=0, max=None)


def test_yaml_relationship_default_cardinality(simple_yaml_content: str) -> None:
    graph_definition = load_yaml_string(simple_yaml_content)
    directed = graph_definition.get_relationship_types_by_label("DIRECTED")[0]
    assert directed is not None
    # Default cardinality when not specified
    assert directed.__source_cardinality__ == CardinalitySpec(min=0, max=None)
    assert directed.__target_cardinality__ == CardinalitySpec(min=0, max=None)


def test_yaml_load_from_file(simple_yaml_file: Path) -> None:
    graph_definition = load_yaml_file(simple_yaml_file)
    assert graph_definition.name == "Filmography"
    assert graph_definition.node_labels == {"Person", "Movie"}


def test_yaml_load_nonexistent_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_yaml_file(tmp_path / "nonexistent.yaml")


def test_yaml_missing_name_raises_value_error() -> None:
    content = """\
node_types:
  Person:
    properties:
      name: str
"""
    with pytest.raises(ValueError, match="missing required field 'name'"):
        load_yaml_string(content)


def test_yaml_relationship_missing_source_raises_value_error() -> None:
    content = """\
name: "Test"
node_types:
  Person: {}
relationship_types:
  - label: KNOWS
    target: Person
"""
    with pytest.raises(ValueError, match="KNOWS.*missing required field 'source'"):
        load_yaml_string(content)


def test_yaml_relationship_missing_target_raises_value_error() -> None:
    content = """\
name: "Test"
node_types:
  Person: {}
relationship_types:
  - label: KNOWS
    source: Person
"""
    with pytest.raises(ValueError, match="KNOWS.*missing required field 'target'"):
        load_yaml_string(content)


# --- YAML with optional entities tests ---


def test_yaml_optional_node_type() -> None:
    content = """\
name: "Test"
node_types:
  Req:
    optional: false
    properties:
      val: {type: str, required: true}
  Opt:
    optional: true
    properties:
      val: {type: str, required: true}
relationship_types: []
"""
    graph_definition = load_yaml_string(content)
    req = graph_definition.get_node_type("Req")
    opt = graph_definition.get_node_type("Opt")
    assert req is not None
    assert req.__optional__ is False
    assert opt is not None
    assert opt.__optional__ is True


# --- YAML round-trip tests ---


def test_yaml_save_and_load(tmp_path: Path) -> None:
    class A(NodeModel):
        __label__ = "A"
        __uid_field__ = "name"
        name: str
        count: int

    class B(NodeModel):
        __label__ = "B"
        val: str

    class AB(RelationshipModel):
        __label__ = "A_TO_B"
        __source_label__ = "A"
        __target_label__ = "B"
        weight: float

    graph_definition = GraphDefinition(
        name="RoundTrip",
        version="2.0.0",
        node_types=[A, B],
        relationship_types=[AB],
    )

    path = tmp_path / "roundtrip.yaml"
    save_yaml_file(graph_definition, path)

    loaded = load_yaml_file(path)
    assert loaded.name == "RoundTrip"
    assert loaded.version == "2.0.0"
    assert loaded.node_labels == {"A", "B"}
    assert loaded.relationship_labels == {"A_TO_B"}

    a_type = loaded.get_node_type("A")
    assert a_type is not None
    assert a_type.__uid_field__ == "name"
    assert a_type.get_required_property_names() == {"name", "count"}


# --- conditional cardinality must not crash YAML serialization ---


def test_yaml_save_conditional_cardinality_uses_default_bound(tmp_path: Path) -> None:
    """Serializing a RelationshipModel with ConditionalCardinality round-trips
    the full conditional rules (full round-trip of conditional cardinality)."""

    class CDirector(NodeModel):
        __label__ = "CDirector"
        __uid_field__ = "name"
        name: str
        kind: str  # required — discriminators must be required properties

    class CFilm(NodeModel):
        __label__ = "CFilm"
        __uid_field__ = "title"
        title: str

    conditional = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "documentary"}),
                target=PropMatch(),
                spec="1..*",
            ),
        ),
        default="1..1",
    )

    class CDirected(RelationshipModel):
        __label__ = "C_DIRECTED"
        __source_label__ = "CDirector"
        __target_label__ = "CFilm"
        __source_cardinality__ = conditional

    graph_definition = GraphDefinition(
        name="CondCardinality",
        node_types=[CDirector, CFilm],
        relationship_types=[CDirected],
    )

    path = tmp_path / "conditional.yaml"
    # Must not raise.
    save_yaml_file(graph_definition, path)

    loaded = load_yaml_file(path)
    rel = loaded.get_relationship_types_by_label("C_DIRECTED")[0]
    assert rel is not None
    # full conditional round-trip — the loaded cardinality equals the original.
    assert rel.__source_cardinality__ == conditional


# --- YAML round-trip for conditional cardinality ---


_CONDITIONAL_YAML = """\
name: "Operations"

node_types:
  Operation:
    uid_field: id
    properties:
      id: {type: str, required: true}
      kind: {type: str, required: true}

  Sample:
    uid_field: id
    properties:
      id: {type: str, required: true}
      kind: {type: str, required: true}

relationship_types:
  - label: HAS_OUTPUT
    source: Operation
    target: Sample
    directed: true
    source_cardinality:
      conditional:
        rules:
          - when:
              source: {kind: subsampling}
              target: {kind: subsampling}
            min: 1
            max: 2
          - when:
              source: {kind: split}
              target: {}
            min: 0
            max: 0
        default: {min: 0, max: null}
"""


def test_yaml_parse_conditional_cardinality():
    """Scope: conditional source_cardinality YAML parses to ConditionalCardinality
    with correct rules and default."""
    gd = load_yaml_string(_CONDITIONAL_YAML)
    rel = gd.get_relationship_types_by_label("HAS_OUTPUT")[0]
    assert rel is not None
    card = rel.__source_cardinality__
    assert isinstance(card, ConditionalCardinality)
    assert card.default == CardinalitySpec(min=0, max=None)
    assert len(card.rules) == 2
    # rule 0: subsampling→subsampling = 1..2
    r0 = card.rules[0]
    assert r0.source == PropMatch({"kind": "subsampling"})
    assert r0.target == PropMatch({"kind": "subsampling"})
    assert r0.spec == CardinalitySpec(min=1, max=2)
    # rule 1: split→wildcard = 0..0
    r1 = card.rules[1]
    assert r1.source == PropMatch({"kind": "split"})
    assert r1.target == PropMatch()
    assert r1.spec == CardinalitySpec(min=0, max=0)


def test_yaml_conditional_cardinality_round_trip():
    """Scope: model → serialize → parse yields an equal ConditionalCardinality."""

    class OpNode(NodeModel):
        __label__ = "Op"
        __uid_field__ = "id"
        id: str
        kind: str

    class SampleNode(NodeModel):
        __label__ = "Smp"
        __uid_field__ = "id"
        id: str
        kind: str

    conditional = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "subsampling"}),
                target=PropMatch({"kind": "subsampling"}),
                spec=CardinalitySpec(min=1, max=2),
            ),
            ConditionalRule(
                source=PropMatch({"kind": "split"}),
                target=PropMatch(),
                spec=CardinalitySpec(min=0, max=0),
            ),
        ),
        default=CardinalitySpec(min=0, max=None),
    )

    class HasOutput(RelationshipModel):
        __label__ = "HAS_OUTPUT"
        __source_label__ = "Op"
        __target_label__ = "Smp"
        __source_cardinality__ = conditional

    import yaml as _yaml

    from orthograph.graph_definition.graph_definition import GraphDefinition

    gd = GraphDefinition(
        name="RoundTripConditional",
        node_types=[OpNode, SampleNode],
        relationship_types=[HasOutput],
    )

    raw = _yaml.dump(
        __import__(
            "orthograph.io.yaml", fromlist=["_serialize_model"]
        )._serialize_model(gd),
        default_flow_style=False,
        sort_keys=False,
    )
    loaded = load_yaml_string(raw)
    rel = loaded.get_relationship_types_by_label("HAS_OUTPUT")[0]
    assert rel is not None
    loaded_card = rel.__source_cardinality__
    assert isinstance(loaded_card, ConditionalCardinality)
    assert loaded_card == conditional


def test_yaml_parse_notation_string_cardinality():
    """Scope: YAML with notation-string cardinality values parses correctly."""
    content = """\
name: "Notation"
node_types:
  A:
    uid_field: id
    properties:
      id: {type: str, required: true}
  B:
    uid_field: id
    properties:
      id: {type: str, required: true}
relationship_types:
  - label: CONNECTS
    source: A
    target: B
    directed: true
    source_cardinality: "1..*"
    target_cardinality: "0..1"
"""
    gd = load_yaml_string(content)
    rel = gd.get_relationship_types_by_label("CONNECTS")[0]
    assert rel is not None
    assert rel.__source_cardinality__ == CardinalitySpec(min=1, max=None)
    assert rel.__target_cardinality__ == CardinalitySpec(min=0, max=1)


def test_yaml_flat_cardinality_regression():
    """Scope: existing flat {min, max} YAML still parses and round-trips correctly."""
    content = """\
name: "Flat"
node_types:
  A:
    uid_field: id
    properties:
      id: {type: str, required: true}
  B:
    uid_field: id
    properties:
      id: {type: str, required: true}
relationship_types:
  - label: CONNECTS
    source: A
    target: B
    directed: true
    source_cardinality: {min: 1, max: 3}
    target_cardinality: {min: 0, max: null}
"""
    gd = load_yaml_string(content)
    rel = gd.get_relationship_types_by_label("CONNECTS")[0]
    assert rel is not None
    assert rel.__source_cardinality__ == CardinalitySpec(min=1, max=3)
    assert rel.__target_cardinality__ == CardinalitySpec(min=0, max=None)

    # Serialize and parse back
    import yaml as _yaml

    from orthograph.io.yaml import _serialize_model  # noqa: PLC0415

    raw = _yaml.dump(_serialize_model(gd), default_flow_style=False, sort_keys=False)
    loaded = load_yaml_string(raw)
    rel2 = loaded.get_relationship_types_by_label("CONNECTS")[0]
    assert rel2 is not None
    assert rel2.__source_cardinality__ == CardinalitySpec(min=1, max=3)
    assert rel2.__target_cardinality__ == CardinalitySpec(min=0, max=None)


def test_yaml_legacy_conditional_cardinality_still_parses():
    """Scope: legacy conditional YAML using min/max keys
    in rules still parses (back-compat)."""
    # _CONDITIONAL_YAML uses old-style min/max rule keys — must still work.
    gd = load_yaml_string(_CONDITIONAL_YAML)
    rel = gd.get_relationship_types_by_label("HAS_OUTPUT")[0]
    assert rel is not None
    card = rel.__source_cardinality__
    assert isinstance(card, ConditionalCardinality)
    assert card.default == CardinalitySpec(min=0, max=None)
    assert len(card.rules) == 2


def test_yaml_conditional_round_trip_emits_notation():
    """Scope: serialized conditional YAML uses notation strings for leaves."""
    import yaml as _yaml

    from orthograph.io.yaml import _serialize_model  # noqa: PLC0415

    class OpNode(NodeModel):
        __label__ = "OpN"
        __uid_field__ = "id"
        id: str
        kind: str

    class SmpNode(NodeModel):
        __label__ = "SmpN"
        __uid_field__ = "id"
        id: str

    cond = ConditionalCardinality(
        rules=(
            ConditionalRule(
                source=PropMatch({"kind": "fast"}),
                target=PropMatch(),
                spec=CardinalitySpec(min=1, max=2),
            ),
        ),
        default=CardinalitySpec(min=0, max=None),
    )

    class Edge(RelationshipModel):
        __label__ = "EDGE"
        __source_label__ = "OpN"
        __target_label__ = "SmpN"
        __source_cardinality__ = cond

    from orthograph.graph_definition.graph_definition import (
        GraphDefinition,  # noqa: PLC0415
    )

    gd = GraphDefinition(
        name="NotationEmit",
        node_types=[OpNode, SmpNode],
        relationship_types=[Edge],
    )

    serialized = _serialize_model(gd)
    # relationship_types is now a list (E50.8)
    rel_list = serialized["relationship_types"]
    assert isinstance(rel_list, list)
    edge_entry = next(e for e in rel_list if e["label"] == "EDGE")
    src_card = edge_entry["source_cardinality"]
    assert isinstance(src_card, dict)
    cond_data = src_card["conditional"]
    # default must be a notation string
    assert cond_data["default"] == "0..*"
    # rule spec must be a notation string
    assert cond_data["rules"][0]["spec"] == "1..2"

    # Full round-trip must equal the original
    raw = _yaml.dump(serialized, default_flow_style=False, sort_keys=False)
    loaded = load_yaml_string(raw)
    rel = loaded.get_relationship_types_by_label("EDGE")[0]
    assert rel is not None
    assert rel.__source_cardinality__ == cond


# --- E50.8: relationship_types as list ---


def test_yaml_dual_same_label_round_trips():
    """E50.8: two same-label/different-endpoint types survive load→save→load."""

    class Person(NodeModel):
        __label__ = "Person"

    class Company(NodeModel):
        __label__ = "Company"

    class KnowsPP(RelationshipModel):
        __label__ = "KNOWS"
        __source_label__ = "Person"
        __target_label__ = "Person"

    class KnowsCC(RelationshipModel):
        __label__ = "KNOWS"
        __source_label__ = "Company"
        __target_label__ = "Company"

    import yaml as _yaml

    from orthograph.io.yaml import _serialize_model  # noqa: PLC0415

    gd = GraphDefinition(
        name="DualKnows",
        node_types=[Person, Company],
        relationship_types=[KnowsPP, KnowsCC],
    )

    serialized = _serialize_model(gd)
    raw = _yaml.dump(serialized, default_flow_style=False, sort_keys=False)
    loaded = load_yaml_string(raw)

    shapes = loaded.get_relationship_types_by_label("KNOWS")
    assert len(shapes) == 2
    endpoints = {(s.__source_label__, s.__target_label__) for s in shapes}
    assert endpoints == {("Person", "Person"), ("Company", "Company")}


def test_yaml_dual_same_label_list_form_loads():
    """E50.8: list-form YAML with two same-label types loads correctly."""
    content = """\
name: "DualKnows"
node_types:
  Person: {}
  Company: {}
relationship_types:
  - label: KNOWS
    source: Person
    target: Person
    directed: true
  - label: KNOWS
    source: Company
    target: Company
    directed: true
"""
    gd = load_yaml_string(content)
    shapes = gd.get_relationship_types_by_label("KNOWS")
    assert len(shapes) == 2
    endpoints = {(s.__source_label__, s.__target_label__) for s in shapes}
    assert endpoints == {("Person", "Person"), ("Company", "Company")}


def test_yaml_list_entry_missing_label_raises():
    """E50.8: a list entry without 'label' raises a clear error."""
    content = """\
name: "Bad"
node_types:
  A: {}
  B: {}
relationship_types:
  - source: A
    target: B
"""
    with pytest.raises(ValueError, match="missing required field 'label'"):
        load_yaml_string(content)


def test_yaml_list_form_missing_source_raises():
    """E50.8: a list entry missing 'source' raises a clear error."""
    content = """\
name: "Bad"
node_types:
  A: {}
  B: {}
relationship_types:
  - label: KNOWS
    target: B
"""
    with pytest.raises(ValueError, match="KNOWS.*missing required field 'source'"):
        load_yaml_string(content)


def test_yaml_list_form_missing_target_raises():
    """E50.8: a list entry missing 'target' raises a clear error."""
    content = """\
name: "Bad"
node_types:
  A: {}
  B: {}
relationship_types:
  - label: KNOWS
    source: A
"""
    with pytest.raises(ValueError, match="KNOWS.*missing required field 'target'"):
        load_yaml_string(content)


def test_yaml_serialize_emits_sorted_list():
    """E50.8: _serialize_model emits relationship_types as a sorted list."""

    class A(NodeModel):
        __label__ = "A"

    class B(NodeModel):
        __label__ = "B"

    class Rel1(RelationshipModel):
        __label__ = "Z_REL"
        __source_label__ = "A"
        __target_label__ = "B"

    class Rel2(RelationshipModel):
        __label__ = "A_REL"
        __source_label__ = "A"
        __target_label__ = "B"

    from orthograph.io.yaml import _serialize_model  # noqa: PLC0415

    gd = GraphDefinition(
        name="SortCheck",
        node_types=[A, B],
        relationship_types=[Rel1, Rel2],
    )

    serialized = _serialize_model(gd)
    rel_list = serialized["relationship_types"]
    assert isinstance(rel_list, list)
    labels = [e["label"] for e in rel_list]
    assert labels == sorted(labels), (
        "relationship_types list must be sorted by RelTypeKey"
    )


def test_yaml_single_rel_list_form_regression():
    """E50.8: single-relationship definitions still round-trip in list form."""
    content = """\
name: "Single"
node_types:
  A: {}
  B: {}
relationship_types:
  - label: EDGE
    source: A
    target: B
    directed: true
"""
    gd = load_yaml_string(content)
    assert gd.relationship_labels == {"EDGE"}
    rel = gd.get_relationship_types_by_label("EDGE")[0]
    assert rel.__source_label__ == "A"
    assert rel.__target_label__ == "B"
