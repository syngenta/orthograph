# Validate in-memory data

**Goal:** check that a collection of nodes and relationships satisfies a
`GraphDefinition` before writing anything to a database.

---

## Steps

### 1. Build (or load) a definition

```python
from typing import Optional
from orthograph.definition import GraphDefinition, NodeModel, RelationshipModel

class Person(NodeModel):
    __label__ = "Person"
    __uid_field__ = "name"
    name: str
    born: Optional[int] = None

class Movie(NodeModel):
    __label__ = "Movie"
    __uid_field__ = "title"
    title: str
    year: int

class ActedIn(RelationshipModel):
    __label__ = "ACTED_IN"
    __source_label__ = "Person"
    __target_label__ = "Movie"
    role: str

definition = GraphDefinition(
    name="Filmography",
    node_types=[Person, Movie],
    relationship_types=[ActedIn],
)
```

### 2. Prepare data as dicts or model instances

```python
nodes = [
    {"__label__": "Person", "name": "Alice", "born": 1985},
    {"__label__": "Movie",  "title": "Inception", "year": 2010},
]
relationships = [
    {
        "__label__": "ACTED_IN",
        "__source_uid__": "Alice",
        "__target_uid__": "Inception",
        "role": "Lead",
    }
]
```

### 3. Run `validate_data`

```python
from orthograph.definition import validate_data

result = validate_data(definition, nodes, relationships)
```

### 4. Inspect the result

```python
if result.is_valid:
    print("All records satisfy the contract.")
else:
    for issue in result.issues:
        print(issue.code, issue.message)
```

Each `issue` carries a `code` (e.g. `PROPERTY_VALIDATION_ERROR`,
`UNKNOWN_NODE_LABEL`) and a human-readable `message`. Iterate `.issues` to drive
structured error handling.

---

## UID identity and endpoint resolution

### Input fields are not stored-property constraints

`value: str | None` still requires a value in input; explicit `None` is accepted.
`value: str = "ready"` may be omitted in input but does not accept explicit `None`.
Literal defaults and `Field(default_factory=...)` are applied by normal Pydantic
instance validation, not metadata inspection. The same rules hold on relationships
and inherited/overridden fields. `validate_data` retains this input-defaulting
behavior; it does not become a stored-schema presence check.

In profile-to-definition comparisons, presence/completeness and constraint checks
instead depend on non-nullability. A default does not make a stored property
nullable. See {ref}`field-semantics`.

Declare `__uid_field__` when a node must be addressable. It must name an existing,
non-nullable property: no implicit, synthetic or composite key is generated.
Non-nullable defaulted/factory-backed UID declarations are allowed. An omitted
raw-record UID remains invalid for identity extraction even when the field has a
default; pass the UID explicitly or pass a validated model instance.
Nodes without a UID declaration still receive ordinary property validation.

In-memory identity is the raw **(label, exact runtime type, value)** tuple.
The values `1`, `"1"`, `1.0` and `True` are four distinct UIDs. Different labels
may reuse the same value. Property validation may accept a coercible value,
but identity and endpoint references are never stringified or coerced. For model
instances the runtime values in `model_dump()` determine identity.

Relationship records retain `__source_uid__` and `__target_uid__`; there are no
additional endpoint-label metadata fields. The declared relationship shapes and
supplied nodes must identify exactly one endpoint pair. A uniquely resolvable
reversed undirected record is supported; equivalent orientations of the same
undirected pair count as one candidate. An overloaded label is never resolved
by declaration order or relationship properties.

| ERROR code | Meaning |
| --- | --- |
| `INVALID_UID` | Null, unhashable, missing or UID-field-invalid node value, or invalid reference; not indexed/resolved. |
| `DUPLICATE_NODE_IDENTITY` | One diagnostic per repeated same-label, same-type, same-value identity, with zero-based input `positions`; all matching records are quarantined, including conflicting records. |
| `AMBIGUOUS_REFERENCE` | More than one endpoint pair is possible, or a required identity is quarantined. |
| `DANGLING_REFERENCE` | No supplied addressable node has the reference's exact type and value. |
| `WRONG_ENDPOINT_TYPE` | The value exists, but not on labels compatible with any declared shape. |

Quarantined nodes are excluded from cardinality checks. A node with a valid UID
remains indexed when **unrelated** properties fail (including extra properties),
while retaining `PROPERTY_VALIDATION_ERROR` / `EXTRA_PROPERTIES` diagnostics.
Only property-valid, fully resolved relationships contribute degree. Counts are
isolated by node identity and relationship shape, with incoming, outgoing and
undirected counts kept separate. Conditional counts preserve the absolute
source/target discriminator convention and check missing declared partitions at 0.

### Same-label shapes and ambiguity remediation

Different endpoint signatures validate independently, including their properties
and bounds. For example, `Source:LINK:Target` may require `weight: int` and allow
one outgoing edge, while `Source:LINK:Other` requires `credit: str` and allows two.
A shared Source node can have one Target edge and two Other edges without blending
their degrees. Neither declaration order nor a `weight`/`credit` property chooses
the shape: the supplied nodes and raw UID references must resolve it first.

Here is a self-contained example of those two shapes:

```python
from orthograph.definition import (
    GraphDefinition, NodeModel, RelationshipModel, validate_data,
)

class Source(NodeModel):
    __label__ = "Source"
    __uid_field__ = "uid"
    uid: str

class Target(Source):
    __label__ = "Target"

class Other(Source):
    __label__ = "Other"

class TargetLink(RelationshipModel):
    __label__ = "LINK"
    __source_label__ = "Source"
    __target_label__ = "Target"
    __optional__ = False
    __source_cardinality__ = "0..1"
    weight: int

class OtherLink(RelationshipModel):
    __label__ = "LINK"
    __source_label__ = "Source"
    __target_label__ = "Other"
    __optional__ = False
    __source_cardinality__ = "0..2"
    credit: str

contract = GraphDefinition(
    name="Overloaded", node_types=[Source, Target, Other],
    relationship_types=[TargetLink, OtherLink],
)
batch_nodes = [
    {"__label__": label, "uid": uid}
    for label, uid in (
        ("Source", "s"), ("Source", "idle"), ("Target", "t"),
        ("Other", "o1"), ("Other", "o2"),
    )
]
batch_rels = [
    {"__label__": "LINK", "__source_uid__": "s", "__target_uid__": "t",
     "weight": 1},
    {"__label__": "LINK", "__source_uid__": "s", "__target_uid__": "o1",
     "credit": "lead"},
    {"__label__": "LINK", "__source_uid__": "s", "__target_uid__": "o2",
     "credit": "lead"},
]
assert validate_data(contract, batch_nodes, batch_rels).is_valid

missing = validate_data(contract, batch_nodes, batch_rels[:1])
assert [(e.code, e.entity_id) for e in missing.errors] == [
    ("MISSING_REQUIRED_TYPE", "Source:LINK:Other"),
]

collision = batch_nodes + [{"__label__": "Other", "uid": "t"}]
ambiguous = validate_data(contract, collision, batch_rels[:1])
issue = next(e for e in ambiguous.errors if e.code == "AMBIGUOUS_REFERENCE")
assert issue.context["shapes"] == ["Source:LINK:Other", "Source:LINK:Target"]
```

The first batch resolves each edge uniquely and permits the `idle` Source node
under the zero-minimum bounds. The last batch makes `s -> t` ambiguous because
both Target and Other have UID `t`. The `weight` field does not pick Target; neither
required shape is established by that ambiguous record. Removing an accidental
collision or correcting the reference can restore unique resolution; merely
reordering declarations cannot.

`AMBIGUOUS_REFERENCE` includes sorted candidate `shapes` and, for complete endpoint
pairs, sorted `candidates` describing the label/type/value identities. Its `reason`
and `remediation` distinguish:

- `quarantined_identity`: correct repeated node identities in the supplied batch;
  `DUPLICATE_NODE_IDENTITY` gives the affected input positions.
- `multiple_endpoint_pairs`: correct UID references or narrow the declared endpoint
  shapes so exactly one pair remains possible. Properties cannot disambiguate.
- `nodes_required` in relationship-only validation: supply endpoint nodes to
  `validate_data` so the overloaded label can be resolved.

For example, a UID shared by Target and Other may make both LINK signatures
possible. Reordering records or supplying only one shape's properties cannot fix
that ambiguity. There is currently no explicit endpoint-label reference contract;
an additive design is deferred to [#68](https://github.com/syngenta/orthograph/issues/68).
That interface change must audit documentation, tutorials, tests and fixtures.

### Required relationship presence is batch-local

For an overloaded label, each shape with `__optional__ = False` must be observed
independently. `MISSING_REQUIRED_TYPE` identifies the missing full signature, such
as `Source:LINK:Other`, even if a `Source:LINK:Target` record was supplied. This means
**not observed in the supplied validation batch**, not absent from a database or
from every other batch. It is a type-presence check, not a requirement that every
Source node participate; per-node participation is governed by cardinality.

A uniquely resolved relationship establishes its shape's presence even when its
properties fail. It still contributes **no degree or conditional partition**.
Ambiguous, dangling, wrong-type, invalid-UID and endpoint-less records establish no
overloaded shape presence. For a label with one declared shape, legacy raw-envelope
presence is retained: supplying that label establishes presence even if the record
is otherwise invalid. Required node-label presence is unchanged.

All counts and missing-partition checks describe the supplied batch. Splitting a
batch can change degrees, required-shape observations and cardinality verdicts;
it is not a generally safe ambiguity remedy. Validation does not accumulate across
batches or assert cross-batch completeness. A future completeness/partial-batch
contract is deferred to [#69](https://github.com/syngenta/orthograph/issues/69).
Its behavior change must likewise audit documentation, tutorials, tests and fixtures.

### Compatibility

Existing unique string UIDs and the record format remain supported. Batches that
previously relied on string coercion, last-record-wins duplicate replacement,
first-shape selection, or invalid/unresolved edges satisfying cardinality no
longer validate that way. Correct the references or duplicate data instead of
adding label metadata. These are in-memory validator semantics, not a change to
database, NetworkX, Cypher or comparison identity semantics.

## Node-only and relationship-only validation

`validate_data(definition, nodes)` uses an empty relationship list: it **still**
checks cardinality at zero degree, missing conditional partitions and required
entity presence. For only node labels, properties and UID diagnostics, use
`GraphValidator(definition).validate_nodes(nodes)`.

Passing `nodes=[]` alongside edges to `validate_data` does not disable references:
those edges are dangling and cannot satisfy cardinality. For relationship-only
envelope/property checks use `GraphValidator(definition).validate_relationships(...)`.
A bare overloaded relationship label without nodes yields `AMBIGUOUS_REFERENCE`.
Relationship model instances contain no endpoint UIDs; use dicts for full graph
validation (otherwise `MISSING_ENDPOINT` and `INVALID_UID` are reported).

---

## Validate the contract itself first

If you author a `GraphDefinition` programmatically, validate its internal
consistency once before checking data:

```python
from orthograph.definition import validate_definition

contract_result = validate_definition(definition)
assert contract_result.is_valid, contract_result.issues
```

`validate_definition` checks for duplicate type names, undefined node
references in relationship endpoints, isolated nodes, and cardinality rule
consistency — issues that would produce misleading errors later if left
unchecked.

---

## See also

- {py:func}`orthograph.definition.validate_data` — full parameter reference
- {py:func}`orthograph.definition.validate_definition` — contract consistency check
- {py:class}`orthograph.definition.GraphDefinition`
- {py:class}`orthograph.definition.NodeModel`
- {py:class}`orthograph.definition.RelationshipModel`
- [Tutorial: Validating graph data](../tutorials/index.md) — worked example with cardinality and optionality
