# Reference

API reference for the public surface (the seven root modules and the vendor-free Cypher tooling).

Class pages document Orthograph-declared members, including members inherited from
Orthograph base classes. Pydantic's inherited validation and serialization API is
documented in the [Pydantic API reference](https://docs.pydantic.dev/latest/api/base_model/),
rather than duplicated here.

## definition

Author, persist, and validate graph definitions.

(field-semantics)=
### Field semantics

Node and relationship fields follow Pydantic's independent input and value rules:

| Declaration | Required in input | Allows `None` | Default |
|---|---|---|---|
| `value: str` | yes | no | absent |
| `value: str \| None` | yes | yes | absent |
| `value: str = "ready"` | no | no | `"ready"` |
| `value: str \| None = None` | no | yes | `None` |
| `value: str = Field(default_factory=make_value)` | no | no | factory |

`get_property_specs()` reads completed `model_fields`, including inheritance and
overrides. Each specification contains `annotation`, concrete `python_type`,
`is_required` (input), `is_nullable`, `default` (Pydantic's undefined sentinel when
absent), and `default_factory`. Inspection never evaluates factories.
`get_required_property_names()` returns required **input** names.

A UID must name a non-nullable field; literal and factory defaults are permitted.
Stored-property comparison instead checks non-nullability, not input requiredness.
Generated Cypher Params and GQLAlchemy models preserve the original annotations,
defaults, requiredness and factories. Text renders both field dimensions; Mermaid
uses `?` exclusively for nullable properties, including relationship properties.

### YAML fields

YAML supports `required`, `nullable` and literal `default` independently:

```yaml
properties:
  code: {type: str, required: true, nullable: false}
  note: {type: str, required: true, nullable: true}
  status: {type: str, required: false, nullable: false, default: ready}
  email: {type: str, required: false, nullable: true, default: null}
```

Omitting `default` is different from `default: null`. Without explicit `required`,
a literal default makes input non-required; otherwise it is required. Without
explicit `nullable`, legacy `required: false` remains nullable and defaults to
`None` when no literal default is supplied. Explicit non-required/non-nullable
fields need a literal default; `required: true` cannot also declare one.
Saving writes both flags and preserves supported scalar/list/mapping defaults.
The plain YAML type vocabulary is `str`, `int`, `float`, `bool`, `list`, `dict`;
it does not encode generic arguments or arbitrary Python annotations.
Factory-backed fields cannot be saved, and any `default_factory` key is rejected
on load. YAML never executes a factory or imports a callable.

### Native Enum YAML fields

Node and relationship properties can also declare a portable native Enum:

```yaml
properties:
  status:
    type: enum
    required: false
    nullable: false
    enum:
      name: Status
      kind: enum
      value_type: str
      members:
        - {name: READY, value: ready}
        - {name: ALIAS, value: ready}
        - {name: DONE, value: done}
    default: {member: READY}
```

`kind` is `enum` (plain `Enum`), `str_enum` (`str, Enum` mixin), `int_enum`
(`IntEnum`), or `strenum` (standard `StrEnum`). Plain Enum domains must contain
homogeneous **exact** `str` or `int` values; mixin kinds must match their scalar
type. `members` is a nonempty ordered list of unique declaration names. Duplicate
values declare aliases. Loading uses native functional Enum construction, never
Python imports. Class name, member order, aliases and scalar types are retained;
the original Python class/module identity is not.

`default: {member: READY}` reconstructs a member of the loaded class. An alias
reference resolves to its canonical member. Bare scalar defaults remain scalars,
even when outside the Enum domain: they are neither validated nor normalized to
members. `default: null` remains `None`, even on a non-nullable field, matching
Pydantic's unvalidated-default behavior. An absent default remains absent when
input is required. The independent `required`/`nullable` rules above still apply.
Supplied input is validated by the native Pydantic Enum field, retaining that
kind's coercion behavior and returning members rather than plain scalar values.

Malformed descriptors, unknown member defaults and unsupported Enum shapes fail
explicitly. Flags/IntFlag, empty, float, bool, mixed and container domains, custom
Enum methods/hooks/configuration, Enum collections and multitype unions are not
portable. Extra field constraints/aliases/configuration and custom model
validators/serializers/configuration around Enum fields are rejected rather than
silently lost. Use Python declarations for these contracts; YAML does not export
arbitrary behavior. Factories remain rejected without evaluation.

Saving sorts node labels, relationship keys and property names, but preserves
ordered Enum member declarations and conditional-cardinality rules. In the
pinned runtime, saved YAML → definition → saved YAML produces identical text.
This is not a guarantee for arbitrary authored formatting or across runtime
versions, and no hash/fingerprint API is provided. Definition comparison uses
supported Enum structure (name, kind, scalar type, ordered members/aliases) and
nullability, avoiding drift solely from reconstructed class identity; defaults
remain ignored and non-Enum comparison behavior is unchanged.

```{eval-rst}
.. autosummary::
   :toctree: generated

   orthograph.definition.NodeModel
   orthograph.definition.RelationshipModel
   orthograph.definition.GraphDefinition
   orthograph.definition.CardinalitySpec
   orthograph.definition.ConditionalCardinality
   orthograph.definition.ConditionalRule
   orthograph.definition.PropMatch
   orthograph.definition.validate_definition
   orthograph.definition.validate_data
   orthograph.definition.load_from_file
   orthograph.definition.save_to_file
   orthograph.definition.load_yaml_string
```

## profile

Inspect backends into a vendor-free graph profile.

```{eval-rst}
.. autosummary::
   :toctree: generated

   orthograph.profile.inspect_neo4j
   orthograph.profile.inspect_memgraph
   orthograph.profile.inspect_networkx
   orthograph.profile.check_connection
   orthograph.profile.GraphProfile
   orthograph.profile.NodeTypeProfile
   orthograph.profile.RelationshipTypeProfile
   orthograph.profile.PropertyProfile
   orthograph.profile.CardinalityStats
   orthograph.profile.BoundedDistribution
   orthograph.profile.PartitionKey
   orthograph.profile.PartitionedCardinalityRow
   orthograph.profile.ConstraintInfo
   orthograph.profile.BoltDriver
   orthograph.profile.MultiDiGraph
   orthograph.profile.Neo4jInspectionStrategy
```

## compare

Compare profiles and definitions for validation.

```{eval-rst}
.. autosummary::
   :toctree: generated

   orthograph.compare.profile_to_definition
   orthograph.compare.profiles
   orthograph.compare.definitions
   orthograph.compare.Rule
```

## queries

Author, build, catalogue, validate, and generate Cypher queries.

```{eval-rst}
.. autosummary::
   :toctree: generated

   orthograph.queries.QueryCatalogue
   orthograph.queries.CypherQuery
   orthograph.queries.TypedCypherReadQueryModel
   orthograph.queries.TypedCypherWriteQueryModel
   orthograph.queries.NoParams
   orthograph.queries.NoIdentifiers
   orthograph.queries.new_catalogue
   orthograph.queries.load_catalogue
   orthograph.queries.simple_query
   orthograph.queries.generate_crud
   orthograph.queries.parse_cypher
   orthograph.queries.check_syntax
   orthograph.queries.validate
   orthograph.queries.validate_catalogue
   orthograph.queries.validate_catalogue_against_profile
   orthograph.queries.check_cypher_spec
   orthograph.queries.validate_cypher_spec
   orthograph.queries.CypherGenerator
   orthograph.queries.CypherQueryError
   orthograph.queries.CypherCatalogueLoadError
   orthograph.queries.CypherQueryDefinitionError
```

## execution

Run typed read/write queries against backends.

```{eval-rst}
.. autosummary::
   :toctree: generated

   orthograph.execution.run_read
   orthograph.execution.run_write
   orthograph.execution.run_read_async
   orthograph.execution.run_write_async
   orthograph.execution.run_cypher_fetch
   orthograph.execution.run_cypher_execute
   orthograph.execution.run_cypher_fetch_async
   orthograph.execution.run_cypher_execute_async
   orthograph.execution.ReadQueryModel
   orthograph.execution.WriteQueryModel
   orthograph.execution.CypherExecutor
   orthograph.execution.CypherQueryExecutor
   orthograph.execution.AsyncCypherQueryExecutor
   orthograph.execution.CypherWriteResultSummary
   orthograph.execution.ReadPort
   orthograph.execution.QueryBackedReadPort
   orthograph.execution.AsyncExecutor
   orthograph.execution.AsyncReadPort
   orthograph.execution.AsyncQueryBackedReadPort
   orthograph.execution.Backend
```

## discovery

Discover installed backends and their capabilities.

```{eval-rst}
.. autosummary::
   :toctree: generated

   orthograph.discovery.available
   orthograph.discovery.is_available
   orthograph.discovery.can_inspect
   orthograph.discovery.can_execute
```

## rendering

Render definitions, profiles, and validation results.

```{eval-rst}
.. autosummary::
   :toctree: generated

   orthograph.rendering.render_model
   orthograph.rendering.render_profile
   orthograph.rendering.render_result
   orthograph.rendering.display
   orthograph.rendering.RenderFormat
```

## cypher

Vendor-free Cypher query-language tooling.

```{eval-rst}
.. autosummary::
   :toctree: generated

   orthograph.cypher.base_models.TypedCypherReadQueryModel
   orthograph.cypher.base_models.TypedCypherWriteQueryModel
   orthograph.cypher.bindings.NoParams
   orthograph.cypher.bindings.NoIdentifiers
   orthograph.cypher.query.CypherQuery
   orthograph.cypher.exceptions.CypherQueryError
   orthograph.cypher.exceptions.CypherCatalogueLoadError
   orthograph.cypher.exceptions.CypherQueryDefinitionError
```

## Supporting API types

These are the result, field-metadata and parser types used by the public signatures
above. Their defining modules are shown for identification, not as alternative
capability entry points.

```{eval-rst}
.. autoclass:: orthograph.diagnostics.result.ValidationResult
   :members:

.. autoclass:: orthograph.diagnostics.result.GraphValidationError

.. autoclass:: orthograph.diagnostics.result.ValidationIssue

.. autoclass:: orthograph.diagnostics.classification.Severity

.. autoclass:: orthograph.diagnostics.classification.EntityType

.. autoclass:: orthograph.graph_definition.property_spec.TypeInfo
   :members:

.. autoclass:: orthograph.graph_definition.identity.RelTypeKey
   :members: parse

.. autoclass:: orthograph.io.formats.DefinitionFormat

.. autoattribute:: orthograph.io.formats.DefinitionFormat.YAML

.. autoclass:: orthograph.cypher.bindings.CypherQueryData

.. autoclass:: orthograph.cypher.parser.CypherParserStrategy

.. autoclass:: orthograph.cypher.parser.CypherQueryInfo

.. autoclass:: orthograph.cypher.parser.PatternInfo

.. autoclass:: orthograph.query.catalogue.QueryDescription

.. autoclass:: orthograph.query.write_result.WriteResultSummary

.. autoclass:: orthograph.query.base_models.Executor

.. autodata:: orthograph.query.base_models.P

.. autodata:: orthograph.query.base_models.D

.. autodata:: orthograph.query.base_models.R

.. autoexception:: orthograph.errors.CardinalityParseError

.. autoexception:: orthograph.errors.AmbiguousCardinalityError

.. autoexception:: orthograph.errors.MissingDependencyError
```
