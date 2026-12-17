# How Profiling Works

**Profiling** is the process of inspecting a live graph database and distilling
its observed structure — node labels, relationship types, property keys, type
distributions, cardinality statistics — into a vendor-free
`GraphProfile` snapshot.

The result is a pure Python value object. It carries no database connection and
makes no further queries. Once produced, a profile can be compared against a
`GraphDefinition` (see [Comparison](comparison.md)), serialised, archived, or
diff-ed against an earlier snapshot.

This is why profiling matters: the declared contract lives in Python or YAML;
the database evolves independently. Profiling is the bridge that makes the two
artefacts comparable without coupling them at runtime.

→ **Tutorial:** {ref}`Pillar 5 — Profiling & comparison <profiling-comparison>`
  starts with {doc}`../notebooks/05.01_introducing_the_graph_profile`
  and walks through a full inspect → compare cycle.

---

## The declared / observed mirror

Profiling is one side of the declared/observed mirror established by
[ADR-015](https://github.com/syngenta/orthograph/blob/main/.agentic/decisions/015-declared-observed-mirror.md).
The two artefacts — `GraphDefinition` (declared) and `GraphProfile` (observed)
— are produced independently. Neither inherits from the other; neither is
validated against the other at construction time. They meet only in the
comparison engine.

This separation is intentional: it means inspection can run against *any*
backend without the declared contract leaking into the measurement, and
comparison can be replayed offline against archived profiles without a live
database.

---

## Algorithmic overview

> **Placeholder** — this section will be expanded with full algorithmic detail
> in the E61 documentation phase. The outline below describes the high-level
> procedure; refer to the source modules and the linked ADRs for the current
> implementation.

### Step 1 — Strategy selection

The inspector selects a measurement strategy based on what extensions are
available in the target database:

- **Neo4j** — three strategies in descending capability order: APOC
  (`apoc.meta.*`), SCHEMA (`db.schema.*`), CYPHER (plain aggregate queries).
  The inspector probes availability at startup and falls back automatically.
  See [ADR-033](https://github.com/syngenta/orthograph/blob/main/.agentic/decisions/033-neo4j-db-schema-inspection-strategy.md)
  and `src/orthograph/backends/neo4j/` for the per-strategy query sets.
- **NetworkX** — reads the in-memory graph directly; no external queries.
  This is the reference implementation.
- **Memgraph / GQLAlchemy** — SCHEMA + CYPHER strategies (no APOC).

### Step 2 — Node type enumeration and counting

For each distinct node label in the database, the inspector records:

- `total_count` — total nodes with that label.
- `present_count` (per property) — nodes that have a given property key set.
- `value_distribution` / `observed_type_counts` — sampled value histograms
  and DB-reported type information, controlled by the `value_counts_top_n`
  knob (see [ADR-035](https://github.com/syngenta/orthograph/blob/main/.agentic/decisions/035-observed-type-counts-population.md)).

### Step 3 — Relationship type enumeration by triple

Relationship types are enumerated by the full endpoint triple
`(source_label, rel_label, target_label)`, not by bare label. This is the
endpoint-aware identity model (ADR-037; see also
[Relationship identity](relationship-identity.md)).

For each `RelTypeKey` triple the inspector records:

- Per-shape `count`, derived from an endpoint-filtered
  `MATCH (n:Source)-[r:REL]->(m:Target)` scan — never from an unfiltered
  label aggregate, which would blend distinct shapes.
- Outgoing cardinality statistics over **every node carrying the source label**,
  including nodes with no edges matching that exact triple. The shared Cypher
  query starts with `MATCH (n:Source)`, then uses
   `OPTIONAL MATCH (n)-[r:REL]->(m:Target)` and `count(r)` per source.
- Incoming cardinality statistics over **every node carrying the target label**,
  including isolated targets. The query anchors on `MATCH (m:Target)` and uses
  the same directed exact-triple optional match, counting edges per target.
- Property presence counts and value distributions per shape.
- Partitioned cardinality breakdowns when conditional cardinality is expected
  (see [Conditional cardinality](conditional-cardinality.md)).

For an observed `Operation:HAS_OUTPUT:Sample` shape with source degrees `[1, 0]`,
the relationship instance `count` is `1`, while `source_cardinality_stats` has
`count=2`, `min=0`, `max=1` and `mean=0.5`. NetworkX also measures population
`variance=0.25`; the shared database query leaves unmeasured variance as `None`.
Other endpoint shapes or relationship labels contribute no degree to this shape.
Parallel edges count individually; a directed self-loop counts once on each side.
When source and target labels coincide, target-only nodes are eligible sources too.
Property statistics still describe only the exact shape's edge instances.

Only **observed** relationship shapes receive profiles. An empty graph or a wholly
absent declared shape produces no synthetic relationship profile or zero-degree
distribution. With an observed profile, constant source cardinality `"1..*"`
therefore fails on the zero above (`CARDINALITY_VIOLATION` at the exact triple
address), while `"0..*"` passes the cardinality check. Without a profile, the
existing comparison policy reports `MISSING_REL_TYPE`, even for an optional
declared shape, and emits no cardinality finding. Optionality-aware missing-shape
comparison is separate planned work in
[#71](https://github.com/syngenta/orthograph/issues/71) under umbrella #64.
For target degrees `[2, 0]`, `target_cardinality_stats` independently records
`count=2`, `min=0`, `max=2`, `mean=1`: target `1..1` is violated. Unavailable
source evidence does not suppress this incoming check. Conditional population
and declared-but-unobserved partition conventions are unchanged.

### Directional evidence and migration (pending breaking release)

`RelationshipTypeProfile` requires both `source_cardinality_stats` and
`target_cardinality_stats`, each typed `CardinalityStats | None`. Explicit `None`
means unavailable evidence, not zero degree or successful validation. Missing
fields and the retired `cardinality_stats` key are rejected, including JSON loads;
there is no alias, automatic migration, or legacy compatibility shim.

Reprofile the original graph to obtain trustworthy endpoint populations and
incoming evidence. Old outgoing snapshots may also omit zero-degree sources:
renaming a field cannot repair that measurement. The bundled JSON and manually
authored examples are mechanically migrated only; their retained outgoing values
are not relabelled as fresh measurements and incoming values remain `null`/`None`.
They illustrate unavailable evidence, not fully verified directional contracts.
Unmeasured moments (including variance or mean) remain `None`. A returned
zero-count distribution is retained; no result rows mean unavailable evidence.

> **APOC correction** — APOC's `apoc.meta.*` aggregates by bare relationship
> label and underestimates `present_count`. Per-shape counts are always
> produced by dedicated `count()` queries even on the APOC path.
> See [ADR-036](https://github.com/syngenta/orthograph/blob/main/.agentic/decisions/036-apoc-no-scan-present-count-correction.md).

### Step 4 — Assembly into `GraphProfile`

The per-type measurements are assembled into:

- `GraphProfile.node_type_profiles` — `dict[str, NodeTypeProfile]`, keyed by
  label string.
- `GraphProfile.rel_type_profiles` — `dict[str, RelationshipTypeProfile]`,
  keyed by `str(RelTypeKey)` (`"Source:REL:Target"`).

The profile is a frozen snapshot; it carries no backend reference.

---

## Public entry points

```python
from orthograph.profile import inspect_neo4j, inspect_networkx, inspect_memgraph
```

All three return a `GraphProfile`. Parameters follow a common pattern:
a connection / driver argument, an optional `InspectionConfig`, and optional
`value_counts_top_n` to control the depth of value-distribution sampling.

See the [Reference](../reference/index.md) for the full signatures, and
[ADR-034](https://github.com/syngenta/orthograph/blob/main/.agentic/decisions/034-graphprofile-statistical-model-and-comparison-contract.md)
for the statistical model and comparison contract.

---

## Implementation locations

| Concern | Module |
|---|---|
| Inspector ABC + shared base | `src/orthograph/graph_profile/inspection.py` |
| `GraphProfile` models | `src/orthograph/graph_profile/models.py` |
| Neo4j inspector + strategies | `src/orthograph/backends/neo4j/` |
| NetworkX inspector | `src/orthograph/backends/networkx/` |
| Memgraph inspector | `src/orthograph/backends/memgraph/` |
| Public entry points | `src/orthograph/profile.py` |
