# ADR-034: GraphProfile Statistical Model & Comparison Contract

**Status:** Accepted — 2026-06-22
**Category:** core
**Epic:** E45 (GraphProfile statistical-model reshape) — runs before E41
**Amends:** ADR-030 §1 (the observed per-pair field now sits on the shared distribution model)
**Amended by:** ADR-037 §7/§8 (2026-06-24, E50) — relationship identity is now the
triple `(source_label, label, target_label)`; the §8 endpoint rows reclassify (endpoint
mismatch → `MISSING_*`/`UNEXPECTED_*`; `ENDPOINTS_CHANGED` narrows to the `__directed__`
delta) and §7's partitioned cardinality now nests inside an endpoint-identified profile ·
ADR-039 §2 (2026-06-25, E53) — §3/§7's partitioned-cardinality field reshapes from a
string-keyed `dict[str, BoundedDistribution]` to a `list[PartitionedCardinalityRow]`, and
the partition key (`PartitionKey`) now carries discriminator **names** as
`{property_name: value}` maps per endpoint (self-describing; name-aware comparison)
**Relates:** ADR-015 (declared/observed mirror), ADR-009 (inspector parity),
ADR-033 (Neo4j three-way strategy — drives field availability), ADR-017 (package topology),
ADR-027/ADR-031 (cardinality notation)

---

## Context

`GraphProfile` is the **observed currency**: a point-in-time snapshot produced by
inspection, whose only purpose is to be **compared** — against a `GraphDefinition`
(declared contract) or against another `GraphProfile` (drift between two
snapshots, e.g. staging vs production). It is **not** a monitoring artefact
(PRD constraint #6): no history, no trend, no scheduling.

E41/ADR-030 was scoped to extend the **frozen** profile *additively* with an
optional `partitioned_cardinality` field. While capturing the requirements for
that work we found three structural gaps that are cheaper to fix **now**, before
`partitioned_cardinality` ships and its shape becomes a compatibility surface:

1. **Presence is conflated.** `PropertyProfile.is_required` means "the data
   happens to be 100% present", but reads like a *contract*. The declared
   contract (`TypeInfo.is_required`) and a **database constraint** that
   *guarantees* presence are three different sources wearing one name. Worse, a
   DB constraint is not linked to the property at all (constraints live in a flat
   `GraphProfile.constraints` list), so "is this declared-required property
   actually backed by a DB constraint?" cannot be asked.

2. **Statistics are not honest about truncation.** Property value distributions
   are bounded in practice but the model has no way to say "I sampled up to a
   limit and there may be more". The same will be true of any future
   degree-distribution detail.

3. **Repeated statistical shapes.** Cardinality stats and (future) property-value
   distributions are the same idea — a *bounded statistical summary with a
   truncation signal* — expressed twice. The requirement is explicit: **share the
   data models.**

Because there are **no external consumers yet**, E45 is permitted to make
**breaking** changes to the profile models (not merely additive). This ADR
records the reshaped model and, critically, **the full comparison contract** —
what each field contributes to profile↔description and profile↔profile.

---

## Decision

### 1. Comparison is field-level analysis, never byte-level

A profile is meaningful only inside a comparison. Comparison reads **fields** and
reasons about them; it does **not** compare serialised blobs. Any hashing /
quick-compare shortcut is a concern of the **comparing function** (it may derive a
hash from selected fields), **never** a property baked into the profile model.
The model's job is to carry well-structured, individually-interpretable fields.

### 2. Field availability is backend- and strategy-dependent — `None` is first-class

Which fields a profile can populate depends on the backend (Neo4j / Memgraph /
NetworkX) **and** the retrieval machinery (APOC / `db.schema.*` / pure-Cypher —
ADR-033). Every statistical or constraint-derived field therefore distinguishes:

- **measured value** (the backend supplied it), versus
- **`None` / absent** (this backend+strategy could not measure it).

`None` is **never** conflated with zero/false. A `None` field that a comparison
would otherwise check yields an `*_UNVERIFIABLE` (INFO) finding — never a false
pass or fail. This mirrors `QUERY_UNVERIFIABLE` / `CARDINALITY_UNVERIFIABLE`.

### 3. Shared primitive: `BoundedDistribution`

A single frozen model carries a **bounded statistical summary with a truncation
signal**, reused for *both* property-value distributions and
cardinality-degree distributions:

```python
class BoundedDistribution(BaseModel):
    model_config = {"frozen": True}

    # first moments — first-class
    count: int                       # observations summarised
    min: float | None = None
    max: float | None = None
    mean: float | None = None
    variance: float | None = None    # std derivable; None when backend can't supply

    # higher moments — optional, populated only when a backend returns them
    skewness: float | None = None
    kurtosis: float | None = None

    # optional full breakdown (placeholder; populated only when feasible)
    histogram: dict[str, int] | None = None   # observed value/degree -> count

    # truncation honesty
    sample_complete: bool = True     # False => the histogram hit `limit`
    limit: int | None = None         # configured cap, when one applied
    other_count: int = 0             # observations beyond the limit (remainder)
```

- `min`/`max`/`mean`/`variance` are the **first-class moments**. Higher moments
  (`skewness`, `kurtosis`) are optional and stay `None` unless cheaply available.
- `histogram` is an **optional placeholder** for a full distribution; it is
  populated only when a backend can provide it, otherwise `None`.
- `sample_complete` / `limit` / `other_count` make truncation explicit: a
  high-cardinality property (UID, free text) is summarised to the top-N values
  plus an `other_count` remainder, with `sample_complete=False`.

`CardinalityStats` is **re-expressed on this model** (today's
`min_degree`/`max_degree`/`avg_degree`/`sample_size` map to
`min`/`max`/`mean`/`count`, gaining `variance`). The per-pair
`partitioned_cardinality` of ADR-030/E41 becomes a `dict[str,
BoundedDistribution]`, each partition carrying its own truncation signal and an
optional `histogram` placeholder.

> **Amended by ADR-039 (E53, 2026-06-25).** The partitioned-cardinality field is
> reshaped from a string-keyed `dict[str, BoundedDistribution]` to a
> `list[PartitionedCardinalityRow]`, where each row is `{key: PartitionKey, stats:
> BoundedDistribution}` and `PartitionKey` carries discriminator **names** as
> `{property_name: value}` maps per endpoint (`source` / `target`). This makes the
> profile self-describing and the comparison name-aware on both paths; the lossy
> `str(PartitionKey)` dict key is removed. `stats` stays typed on `BoundedDistribution`
> (the round-trip note below is unchanged). See ADR-039.

### 4. `PropertyProfile` carries three distinct presence signals

The declared/observed/constraint distinction is made explicit so comparison can
run **two independent presence checks**:

```python
class PropertyProfile(BaseModel):
    model_config = {"frozen": True}

    name: str
    present_count: int               # non-null occurrences (see §5)
    total_count: int                 # entities of this type
    # completeness == present_count / total_count  (computed)

    constraint_required: bool | None = None
    # True  -> a DB presence/existence constraint covers this property
    # False -> inspected, no such constraint found
    # None  -> constraint info unavailable for this backend/strategy (ADR-033)

    value_distribution: BoundedDistribution | None = None   # values + types, bounded
    # observed type names remain available via the distribution / type breakdown
```

- **observed presence** (the statistic) stays as `completeness`. The misleading
  `is_required` name is **removed** from `PropertyProfile`; the *concept* it named
  ("data is 100% present") is read from `completeness == 1.0`.
- **constraint-derived presence** is the new `constraint_required` — the inspector
  cross-references `GraphProfile.constraints` onto each property (parity across
  the three backends per ADR-009; `None` where unreadable per ADR-033).

### 5. Completeness counts non-null values

`present_count` counts **non-null** occurrences: a property explicitly set to
`null` is **not present**. Rationale: a declared-required property full of nulls
must not report 100% complete. (Neo4j/Memgraph do not store nulls, so this only
affects NetworkX / explicit-null inputs, but the rule is uniform.)

### 6. Total count is diff-only — never a description contract check

`NodeTypeProfile.count` / `RelationshipTypeProfile.count` are statistics that
move over time. They are **excluded** from profile↔description comparison and
participate **only** in profile↔profile diff (an INFO drift signal). Presence of
the *type* is the contract check; the *count* is not.

### 7. Relationships: always the simple cardinality, partitioned as a deep dive

> **Directional amendment (#54, pending breaking release).** The aggregate contract
> now requires nullable `source_cardinality_stats: CardinalityStats | None` and
> `target_cardinality_stats: CardinalityStats | None`. The retired `cardinality_stats`
> key and missing new fields are rejected without compatibility shims. This amendment
> supersedes historical single-aggregate descriptions below and the outgoing-only
> enforcement limitation of #39, not its absent-shape policy.

- **Always** gather the simple **label↔label** degree summary
  (`BoundedDistribution`) — today's aggregate, retained.
- **Outgoing population amendment (#39):** for each observed
  `RelTypeKey(source_label, label, target_label)`, every node carrying the source
  label contributes one outgoing degree, including zero. Only edges matching
  that exact triple count; unrelated labels and endpoint shapes do not contribute.
  Parallel edges count individually and a self-loop counts once outgoing.
  For equal endpoint labels, target-only nodes are eligible sources too.
  Degrees `[1, 0]` yield `count=2`, `min=0`, `max=1`, `mean=0.5` and population
  `variance=0.25` in NetworkX. Shared Cypher starts from all source-label nodes,
  uses an optional exact-triple match and counts `r`, not the optional target;
  it measures count/min/max/mean but leaves variance `None` (§2).
  Relationship instance counts and property statistics remain exact-triple edge
  measurements, independent of this node population.
- **Absence is not a degree distribution:** empty graphs and wholly absent
  relationship shapes receive no synthetic profile, even with a definition.
  Existing comparison still emits `MISSING_REL_TYPE` for an absent declared
  optional shape and no cardinality finding without an observed profile.
  Optionality-aware missing-shape comparison is separately planned in
  [#71](https://github.com/syngenta/orthograph/issues/71) under umbrella #64,
  not implemented by #39. For an observed shape, constant source `"1..*"`
  rejects a zero degree at the exact triple address; `"0..*"` passes that check.
  Incoming measurements, target-constant enforcement and conditional partitions
  are outside this amendment.
- **Deep dive (optional, backend-dependent):** **partitioned** cardinality keyed
  by `label + one-or-more properties`, populated **only** for declared-conditional
  relationship types when a `GraphDefinition` is injected (ADR-030/E41 gating —
  unchanged). Each partition is a `BoundedDistribution`. Getting a full degree
  distribution may be impossible on a backend → `histogram=None`, summary moments
  only; the placeholder remains for the day a backend can supply it.

  > **Amended by ADR-039 (E53).** "keyed by `label + one-or-more properties`" is now
  > literal: each partition is a `PartitionedCardinalityRow` whose `PartitionKey` carries
  > the discriminating `{property_name: value}` map(s) per endpoint, not an opaque
  > value-only string key. The single-property producer cut (E53) emits at most one entry
  > per endpoint; multi-property emission is the E54 follow-on (model unchanged).

### 8. The comparison contract (the full matrix)

> **#54:** Directed source and target declarations are enforced independently,
> including constant/conditional mixtures. Constants use their own outgoing/incoming
> aggregates; conditionals use their own partition rows. Demonstrated breaches emit
> side-identified `CARDINALITY_VIOLATION` ERROR at the exact triple. Insufficient
> required evidence emits `CARDINALITY_UNVERIFIABLE` INFO, potentially alongside a
> demonstrated breach. Missing measured bounds are not zero; declared-but-unobserved
> conditional partitions retain the existing zero convention. Undirected declarations
> remain explicitly unverifiable. `is_valid` is no ERROR, not complete verification.
> Profile-to-profile degree drift remains outgoing-only.

This ADR is the authority for **what enters each comparison**. E45 implements the
node/property/constraint/value rows; E41 implements the cardinality rows.

**Field-semantics amendment (#38):** “declared-required” in stored-property
presence, completeness and constraint checks means **non-nullable**
(`not TypeInfo.is_nullable`), not Pydantic input requiredness. A non-nullable field
with a literal/factory default still demands stored presence; a required-nullable
input does not. Missing-property ERROR, incomplete-property WARNING and existing
constraint codes/severities are unchanged. Entity optionality and cardinality are
independent of these field dimensions.

Definition↔definition `PROPERTY_TYPE_CHANGED` (INFO) compares the effective full
annotation (including generic arguments and union members) and nullability.
Literal-default, default-factory and input-requiredness drift produce no new
findings. Profile↔profile type/statistical comparisons remain unchanged.

> **Amended by ADR-037 (E50).** The **rel-type list** row is now keyed by the identity
> triple `(source_label, label, target_label)` (a `RelTypeKey` string), not the bare
> label. Consequently a declared-vs-observed **endpoint difference** is a different
> address and surfaces through this row as `MISSING_*` / `UNEXPECTED_*` — the old
> `INVALID_ENDPOINT` finding is removed, and `ENDPOINTS_CHANGED` narrows to the
> `__directed__`-flag delta only. The §7 partitioned cardinality now nests *inside* an
> already-endpoint-identified profile (no double counting). All other rows are unchanged.

> **Amended by ADR-039 (E53).** The **partitioned cardinality** row is now matched
> **by discriminator name**: profile↔description matches the observed `PartitionKey`
> `{name: value}` maps against each `ConditionalRule`'s `PropMatch` maps (no name
> re-derivation by convention); profile↔profile matches partitions by `PartitionKey`
> map equality, so partitions discriminating on *different* properties no longer collide.
> The verdicts/severities in the row are unchanged; only the matching becomes name-aware.

| Field | profile ↔ description | profile ↔ profile |
|-------|----------------------|-------------------|
| node-type / rel-type list | presence: `MISSING_*` (ERROR) / `UNEXPECTED_*` (WARNING) | added/removed (INFO) |
| **total count** | — (excluded, §6) | count delta (INFO) |
| **completeness ratio** | declared-required & `completeness < 1` ⇒ violation | ratio delta ⇒ drift (INFO) |
| **constraint_required** | declared-required & `False` ⇒ "declared required, no DB constraint" ; observed `True` & not declared-required ⇒ "DB constraint not declared" ; `None` ⇒ `*_UNVERIFIABLE` (INFO) | constraint-presence delta (INFO) |
| **value_distribution (enum)** | declared enum: observed value ∉ declared ⇒ undeclared-value signal ; declared value never observed ⇒ INFO | distribution delta (INFO) |
| **value_distribution (non-enum)** | — | distribution delta (INFO) |
| **simple cardinality** | aggregate bound check (`CARDINALITY_VIOLATION` ERROR) | degree-summary delta (INFO) |
| **partitioned cardinality** | per-pair bound check when present, else `CARDINALITY_UNVERIFIABLE` (INFO) | per-partition delta (INFO) |
Any field whose value is `None` and which a row would otherwise check yields the
corresponding `*_UNVERIFIABLE` (INFO), never a false verdict (§2).

#### Open severity sub-decisions (settled during E45, recorded back here)

- declared-required-vs-occurrence violation: **settled WARNING** (E45.4).
  `PROPERTY_INCOMPLETE` (declared-required & `completeness < 1.0`) stays WARNING —
  it reports a *statistic that breaches the contract*, not a hard structural error.
- codes/severities for the declared-vs-constraint row (E45.4,
  `PropertyConstraintPresenceRule`):
  - declared-required & `constraint_required is False` → `PROPERTY_UNCONSTRAINED`
    (**WARNING**): the contract demands presence but no DB constraint guards it
    (declaration-vs-DB drift that can let data degrade silently).
  - observed `constraint_required is True` & not declared-required →
    `UNDECLARED_CONSTRAINT` (**INFO**): the DB is stricter than the declaration.
  - declared-required & `constraint_required is None` → `CONSTRAINT_UNVERIFIABLE`
    (**INFO**): constraint info unreadable for this backend/strategy — never a
    false verdict (§2/ADR-033).
- enum/value row (E45.4, `PropertyEnumValueRule`; fires only when the declared
  `python_type` is an `enum.Enum`, comparing `str(member.value)` against the
  `value_distribution.histogram` keys):
  - observed value ∉ declared → `UNDECLARED_PROPERTY_VALUE` (**WARNING**): the
    *data* violates the declared contract.
  - declared value never observed → `UNOBSERVED_PROPERTY_VALUE` (**INFO**): drift.
  - `value_distribution` / its `histogram` is `None` → `PROPERTY_VALUE_UNVERIFIABLE`
    (**INFO**): backend supplied no per-value counts (§2).
- total-count delta (E45.4): profile↔profile only, `COUNT_CHANGED` (**INFO**) on
  node-label and rel-type addresses; **never** emitted in profile↔description (§6).
- whether constraint cross-referencing is mandatory-all-backends or best-effort:
  **settled mandatory-all-backends** (E45.2). Each backend cross-references
  constraints onto every property; `None` is reserved for genuinely silent sources
  (NetworkX), never a fabricated `False` (ADR-033 honesty). "Parity" means
  ADR-009 *"each backend honest per its strategy"*, not value-identity across
  backends.

---

## Consequences

- **One statistical shape** (`BoundedDistribution`) is reused for property values
  and cardinality degrees, satisfying the "share the data models" requirement and
  giving every statistic a truncation signal and a full-distribution placeholder.
- **Three presence sources are separable**, enabling two genuinely different
  comparison checks (data-violates-contract; DB-constraint-vs-declared) that the
  current single `is_required` cannot express.
- **Breaking change, taken now on purpose.** `PropertyProfile.is_required`
  removed; `CardinalityStats` re-expressed; existing profile readers
  (`comparison/rules.py`, `visualization/text.py`, tests) updated in E45. This is
  the cheapest moment — no external consumers exist.
- **E41 is re-based, not additive.** Its `partitioned_cardinality` lands directly
  in the reshaped form (`dict[str, BoundedDistribution]`); E41.5 implements the
  cardinality rows of the matrix above.
- **Honest degradation** across backends/strategies (ADR-033): missing fields are
  `None` → `*_UNVERIFIABLE`, never silent wrong verdicts.

---

## Rejected alternatives

- **Stay additive (ship E41 onto the frozen model, reshape later).** Rejected:
  `partitioned_cardinality`'s shape would become a compatibility surface and we'd
  reshape immediately after. Cheaper to reshape before any consumer exists.
- **Byte/serialised comparison with a profile-embedded hash.** Rejected: the
  information is in the fields; hashing is a comparison-function optimisation, not
  a model property (§1).
- **Keep `is_required` on `PropertyProfile` as an alias.** Rejected: the name is
  the bug. Removing it forces every reader to choose the correct one of the three
  sources.
- **Separate `ValueDistribution` and `DegreeDistribution` models.** Rejected in
  favour of one shared `BoundedDistribution` (the requirement was explicit about
  sharing).
- **Full moment set (skew/kurtosis) as first-class required fields.** Rejected:
  uneven backend support; carried as optional `None`.

---

## Cross-references

### #39 profiling and contract audit

- Public `inspect_networkx` regressions cover zero-degree sources, equal endpoint
  labels and target-only sources, self-loops, parallel edges, and distinct shapes
  sharing a label. Public `profile_to_definition` regressions check the exact
  `CARDINALITY_VIOLATION` address, optional lower bounds and preserved absent-shape
  policy. Edge counts, property presence/type/value statistics and existing
  conditional partition tests remain independent of the outgoing population.
- Shared query build/materialization tests check the optional exact-triple match,
  count/min/max/mean parity against matched NetworkX fixtures, and unavailable
  database variance. Neo4j and Memgraph inspector fixtures check assembly of the
  same `[1, 0]` summary without changing relationship instance counts. These are
  fixture-based checks, not live database execution; live-server parity is not
  claimed.
- Reviewed the product requirements, routing table, coding standards,
  `.opencode/project.json`, `pyproject.toml`, `.pre-commit-config.yaml`,
  `.readthedocs.yaml`, `docs/source/conf.py` and `CONTRIBUTING.md`. No schema,
  serialization, dependency, runner, documentation configuration, public signature
  or contributor-workflow change is required. Notebook QA uses the sanctioned
  xdist `loadfile` scheduler so cells sharing a notebook stay with one worker.
- QA import-path correction: the initial baseline passed without a source-path
  override, but the subsequent gate exercised another checkout's pre-fix behavior
  and reported 0% worktree-source coverage. With Tech Lead authorization, baseline,
  focused tests, full gate and guarded push use identical
  `PytestArgs @('-n','4','--dist','loadfile','-o','pythonpath=src')` to select this
  worktree's source. The corrected baseline passed all hooks and reported
  2556 passed, 89 skipped and 3 xpassed. It ran on the already edited tree,
  including the committed implementation/tests and pending documentation/formatting;
  it is not evidence of a pristine pre-change baseline. No environment, runner
  configuration or QA script was changed, and no tests were removed.
- Review disposition: zero-degree tests and profiling semantics are implemented;
  absent-shape comparison production policy is preserved. Optionality-aware work
  remains separately planned in [#71](https://github.com/syngenta/orthograph/issues/71)
  (umbrella #64), without implementation or closure implied here.
- Standards rework pass 2 separates Neo4j and Memgraph relationship instance
  counts from outgoing cardinality-summary assembly checks. Each backend shares
  its inspected `[1, 0]` relationship through the nearest `conftest.py` fixture;
  each test makes one logical assertion. The aggregate summary remains one
  cohesive claim. Other tests changed for #39 were checked for independent
  instance/property versus summary bundling; no further split was needed.
  This is a test-only refactor, with no production or feature-policy changes.
- Confirmed CI compatibility correction: run
  [49931092616](https://github.com/syngenta/orthograph/actions/runs/49931092616)
  at `418d356` failed collection on Python 3.11–3.13 because NetworkX's
  `MultiDiGraph` is not runtime-subscriptable. Only parameterized NetworkX
  signature annotations are quoted in the inspector and its test helpers;
  all other runtime annotations remain unchanged, without a future import.
  Existing module collection and public inspection tests provide the regression
  seam. Local verification uses the prepared Python 3.14 runner, not 3.11–3.13.
  The full gate passed with 2562 passed, 89 skipped, 3 xpassed and 97% source
  coverage (4644/4783 statements). The obsolete gate started at 00:28 and was
  still blocked in pytest at 06:39; only its verified PID 27072 descendant tree
  was stopped. Its log and scratch receipt remain preserved. No runner,
  environment, test selection or coverage change was used to obtain the pass.

### #38 documentation, configuration and contributor-guidance audit

- Reviewed the product requirements and routing table; no product constraint or
  identity/cardinality change is needed. ADR-019 records the completed-field/UID
  contract; this ADR records stored-property and definition-drift semantics.
- Updated the public reference, architecture/comparison explanations, validation
  how-to and canonical optionality notebook. Other public examples declaring
  `Optional[T] = None` or plain required fields remain correct.
- Reviewed `.opencode/project.json`, `pyproject.toml`, `.pre-commit-config.yaml`,
  `.readthedocs.yaml`, Sphinx `docs/source/conf.py`, `CONTRIBUTING.md`, README and
  global coding standards. No field-semantics runner, public export or contributor
  workflow change is required. The existing `pydantic>=2.0` dependency range is
  retained: the Pydantic subclass hook supports completed-field UID validation on
  versions predating the newer completion hook; no environment operation is needed.
- Existing optional IPython display import is unchanged; rendering changes do not
  add eager optional dependencies. Historical planning/decision descriptions are
  not rewritten as part of this field-semantics amendment.
- Strict documentation QA found missing autosummary stubs and consequent API
  cross-reference warnings in the existing documentation setup. The first run
  reported 113 warnings, including two newly added section-link warnings fixed by
  an explicit MyST label. A zero-warning build may require documentation
  configuration/generated-reference changes outside the #38 allowlist; that work
  is not silently included or suppressed. Evidence is retained in
  `C:/Users/u776341/AppData/Local/Temp/opencode/38-docs.log`.
- The approved documentation-only follow-up preserves all eight autosummary
  groups, their 90 symbols and generated toctrees. A class template now emits
  actual method/attribute documentation and anchors; Sphinx regenerates the
  ignored, disposable stubs rather than relying on manual edits. Configuration
  enables the bundled Google-docstring parser and intersphinx, and resolves known
  public aliases and class-relative references only to existing Python-domain
  targets. No warning-ignore setting, strictness, QA script or dependency changes
  were made. Runner, contributor guidance and product constraints need no update.
- Strict QA remains blocked: Python, Pydantic, NetworkX and Neo4j inventories all
  fail certificate verification (`Basic Constraints of CA cert not marked
  critical`). Rendering previously undocumented inherited members also exposes
  unresolved Pydantic aliases (`IncEx`, `MappingNamespace`, `AbstractSetIntStr`,
  `MappingIntStrAny`, `DeprecatedParseProtocol`), malformed Literal references,
  and 21 `BaseModel.model_json_schema` docstring bullet-list warnings. These are
  not suppressed or assigned speculative targets. The final build reports 2210
  warnings; evidence and invocation receipt are retained under
  `C:/Users/u776341/AppData/Local/Temp/opencode/qa-docs-2be8980680574676a8d1df6989433880/`.
  No green documentation commit or push is permitted while this build fails.
- The continued strict-docs repair restricts member expansion to declarations
  owned by Orthograph (including inherited project members), rather than
  duplicating third-party Pydantic internals. Project-defined subclass/hash hooks
  retain their own documentation anchors. The template context contains only
  serializable member names, avoiding Sphinx's configuration-cache warning.
  All original API groups and symbols remain. The latest **live** strict build
  reports 177 warnings, with inherited Pydantic aliases, malformed Literal
  references and Pydantic bullet warnings eliminated. Evidence is retained in
  `C:/Users/u776341/AppData/Local/Temp/opencode/qa-docs-17c77e59fee4433a9879d72b1a7775a0/`.
  Four inventory TLS verification failures remain. The prepared `qa-docs` script
  offers no trusted-certificate configuration; no local inventories exist in the
  repository. Its supported offline wrapper still rejects inventory requests and
  fails on every network attempt; no offline success is claimed.
- Remaining project references include undocumented return/parameter types,
  generic type variables, and malformed `dict[str` targets. In particular,
  `src/orthograph/discovery.py` links to internal `loader.backend_names` and
  `dependencies.is_available` as though they had public API reference pages.
  Correcting those docstrings without expanding the public reference into an
  internal-module catalogue requires explicit additional path authorization.
  Strict docs remain a blocking gate; no commit, push or PR is made on this result.
- Confirmed `docs/source/notebooks` is the transient Sphinx-created symbolic link
  to the canonical root `notebooks/` directory. The existing directory-only
  `.gitignore` rule did not ignore the link itself. Added the exact anchored
  `/docs/source/notebooks` rule and verified it with `git check-ignore -v`;
  generated reference `.rst` files retain their existing ignore rule. Canonical
  notebooks are neither copied nor moved, and cleanup removes only the verified
  link, never its target.

### Directional cardinality migration and audit (#54)

For every observed exact triple, all source-label nodes contribute outgoing
degrees and all target-label nodes contribute incoming degrees, including isolated
nodes. Parallel edges count individually; directed self-loops contribute once per
side, including equal endpoint labels. NetworkX, shared Cypher, every Neo4j
strategy and Memgraph assemble the two populations independently. Counts and
property statistics remain exact-shape edge measurements. Unavailable aggregates
and moments remain `None`; returned zero-count evidence is not discarded.

Reprofile original graphs before treating old archives as honest directional
evidence. Renaming old outgoing data cannot recover missing zero-degree sources
or incoming measurements. Approved notebook examples and JSON snapshots retain
their authored outgoing values with explicit unavailable incoming evidence; they
are mechanical migrations, not reprofiled graphs. Dict/JSON round trips retain
both fields; retired payloads fail validation.

Consumer audit: production models, inspectors/catalogues, comparison/diff rules,
text rendering, approved fixtures, notebook helpers, JSON snapshots and approved
tutorials use the directional contract. Drift and existing degree charts remain
outgoing-only. Legacy-key mentions in rejection tests are intentional. Historical
ADRs 009/029/030 and archived/other planning documents remain historical and were
not edited outside approved scope; this amendment supersedes their aggregate
contract. Maintainers must reconcile remaining historical references and audit
external consumers/archives at merge time, explicitly identifying unmeasured data
instead of silently inventing target evidence.

Release note: **pending breaking release** — required nullable directional fields
replace `cardinality_stats`; independent target enforcement can expose new ERRORs
and INFO unverifiability. Maintainers must integrate the breaking change into the
release/changelog and migration guidance before publication. No version bump,
tag, release publication, conditional population/default-floor redesign, or
optional absent-shape policy change is part of #54.

### #54 mandatory design checkpoint (2026-12-17)

After implementation and reviewer feedback, the maintainer explicitly answered
**"Approve design checkpoint"**, approving the following directional contract:

- Required nullable source and target cardinality statistics, with retired payloads
  and omitted directional fields rejected rather than adapted.
- Independent outgoing and incoming endpoint-node populations for each observed
  exact relationship triple, including eligible zero-degree nodes.
- Independent constant and conditional checks on both directed sides; unavailable
  evidence is not fabricated. Declared-but-unobserved conditional partitions retain
  their established zero convention; observed empty evidence is unverifiable.
- Undirected cardinality remains explicitly unverifiable.

This is the actual current design checkpoint approval, not a claim that earlier
scope authorization satisfied it. The checkpoint occurred **after coding and
review**, not before implementation; no pre-coding approval is asserted.
Merge-time end-to-end review is still pending, including the consumer/archive and
breaking-release cleanup described above. This approval does not close #54 or
authorize a conditional-population/default-floor redesign.
The approval is also recorded in the
[issue checkpoint comment](https://github.com/syngenta/orthograph/issues/54#issuecomment-7816774169).

### #54 verification evidence (2026-12-17)

- Pristine fixed-base gate: all hooks passed; 2601 passed, 89 skipped, 3 xpassed.
- Current source Python suite through `qa-tdd.ps1`: 2449 passed, 89 skipped,
  3 xpassed. No live backend or UI notebook execution was enabled.
- Historical full `qa-gate.ps1` passed all hooks (including Ruff and mypy), then reported
  8 notebook-cell failures, 2640 passed, 89 skipped, 3 xpassed; coverage was
  4668/4803 statements (97%). This is failed-gate coverage, not green-gate evidence.
  Notebook kernels produced profiles lacking `source_cardinality_stats` and no
  new directional INFO findings, unlike the source Python suite. Pytest's
  `-o pythonpath=src` did not direct those independent kernels to current source.
  Evidence: `C:/Users/u776341/.local/share/opencode/shell/f2cb94bb09817f13073690b0b9f5f19574c1ba19/sh_28513115d001jmarUwYaot0NAJ.out`.
- Historical strict `qa-docs.ps1` likewise failed with 8 warnings from four notebook execution
  failures. Evidence and invocation receipt:
  `C:/Users/u776341/AppData/Local/Temp/opencode/qa-docs-e05963c76e5b400a9afb437562b59668/`.
- Tech Lead approved a temporary process-scoped `PYTHONPATH` containing only
  `C:/Users/u776341/.local/share/opencode/worktree/f2cb94/jolly-knight/src`,
  restoring its prior value after each sanctioned QA invocation and guarded push.
  Source selection resolved the stale-kernel behavior and exposed two genuine
  example defects: omitted required directional fields in the introductory
  notebook, and Case C's independent missing required `role` property evidence.
  Both examples now explicitly reflect the contract without weakening checks.
- Historical implementation full `qa-gate.ps1` against fixed base
  `e26f0fff654293817043ce14cf6cde545f8f363c` passed all hooks and tests:
  2648 passed, 89 skipped, 3 xpassed; coverage 4668/4803 statements (97%).
  Evidence: `C:/Users/u776341/.local/share/opencode/shell/f2cb94bb09817f13073690b0b9f5f19574c1ba19/sh_2851aaa07001aIFlZv8F6I9BGn.out`.
  Scratch receipt: `.tmp/qa/reaxys/t-a23bc8abebf24ae49f60dbc8ff215512.json`.
- Historical implementation strict `qa-docs.ps1` succeeded with the same source selection.
  Build log and invocation receipt:
  `C:/Users/u776341/AppData/Local/Temp/opencode/qa-docs-95bb56e6e1474854bf63f99fa4e48563/`.
- Historical failures remain preserved, but no longer describe the current gate.
  No installation, environment discovery, persistent configuration, QA-wrapper
  edits, test exclusions or live/UI notebook execution were introduced.

### #54 historical reviewer-only rework pass 1 evidence (2026-12-17)

- The pristine rework baseline with default `worksteal` scheduling failed with
  31 notebook-cell failures, 2617 passed, 89 skipped and 3 xpassed. Dependent
  notebook cells were split across workers, causing missing-name errors. Evidence
  remains preserved at
  `C:/Users/u776341/.local/share/opencode/shell/f2cb94bb09817f13073690b0b9f5f19574c1ba19/sh_28545fcf3001bej8WtQ7qtxpVv.out`.
- With explicit Tech Lead approval, the unchanged-tree baseline was rerun through
  `qa-baseline.ps1` with supported `PytestArgs @('-n','4','--dist','loadfile')`.
  All hooks passed; 2648 passed, 89 skipped and 3 xpassed. The same supported
  scheduling and temporary process-scoped absolute worktree-source `PYTHONPATH`
  are used for focused tests, the full gate and guarded push, restoring the prior
  path afterward. No test exclusion, script/configuration edit or environment
  operation was used.
- The observed-empty conditional regression failed on both source and target
  before the fix, then passed on both. Declared-but-unobserved partitions retain
  conventional degree zero. Matched observed rows with count zero now emit
  `CARDINALITY_UNVERIFIABLE` INFO without inventing moments or changing unmatched
  conditional population/default-floor semantics.
- Focused comparison, NetworkX, Neo4j, Memgraph and shared-query tests passed:
  425 passed. Independent breach/unverifiability and query-shape/materialization
  checks are separated; backend-neutral mock evidence handling is shared at the
  nearest common backend-test scope.
- The full `qa-gate.ps1` against fixed base
  `e26f0fff654293817043ce14cf6cde545f8f363c` passed all hooks and tests:
  2681 passed, 89 skipped and 3 xpassed; coverage 4668/4803 statements (97%).
  Evidence:
  `C:/Users/u776341/.local/share/opencode/shell/f2cb94bb09817f13073690b0b9f5f19574c1ba19/sh_2854d66f00018ns9ITAp4NCMjU.out`.
- PR #75 now uses `Refs #54` instead of automatic closure metadata. Merge-time
  end-to-end review remains pending; no live backend or UI notebook execution was
  enabled by this pass.

### #54 historical reviewer-only rework pass 2 evidence (2026-12-17)

- The clean pre-edit `qa-baseline.ps1` passed all hooks with 2681 passed,
  89 skipped and 3 xpassed. Baseline, focused tests, full gate and guarded push
  use supported `PytestArgs @('-n','4','--dist=loadfile')` and the approved
  temporary process-scoped absolute worktree-source `PYTHONPATH`, restored after
  each invocation. No test exclusions or environment/configuration changes apply.
- Source and target unmatched `BoundedDistribution(count=0)` regressions failed
  before the fix and passed afterward. Matched and grouped unmatched checks now
  share the observed-empty evidence check. Mixed empty/nonempty groups remain
  unverifiable even with supplied moments; fully nonempty groups retain their
  existing default-bound behavior. No population, default-floor or absent-partition
  policy was redesigned.
- Public NetworkX incoming diagnostic and `is_valid` checks are separate focused
  tests. The stray directional-aggregate explanation moved into its test docstring.
  The two allowed test modules passed all 331 focused tests.
- Rework pass 2 full `qa-gate.ps1` against fixed base
  `e26f0fff654293817043ce14cf6cde545f8f363c` passed all hooks across 48 changed
  paths: 2694 passed, 89 skipped and 3 xpassed; coverage 4669/4803 statements (97%).
  Evidence:
  `C:/Users/u776341/.local/share/opencode/shell/f2cb94bb09817f13073690b0b9f5f19574c1ba19/sh_2855912d9001D9wN5E4E9FCxtx.out`.
  Scratch receipt: `.tmp/qa/reaxys/t-56844dabb7ce48bcbb1dcdd824d083f6.json`.
- Earlier 2648/2681 gate counts above are historical, not current verification.
  Strict documentation QA was not rerun in this narrow pass. Merge-time end-to-end
  review remains pending; no live backend or UI notebook execution was enabled.

### #54 current reviewer-only rework pass 3 evidence (2026-12-17)

- The clean pre-edit `qa-baseline.ps1` passed all hooks with 2694 passed,
  89 skipped and 3 xpassed. Evidence:
  `C:/Users/u776341/.local/share/opencode/shell/f2cb94bb09817f13073690b0b9f5f19574c1ba19/sh_2856065a9001jI8RnrM0tMqStL.out`.
- Only the two flagged comparison regressions changed. Endpoint diagnostic
  attributes are separate parameterized cases with one logical assertion each;
  the source-only constant regression supplies satisfied target evidence.
  Source breach and target unverifiability coverage remain independently checked.
  This is a green-to-green test refactor, not a production fix or a new red/green
  behavior claim. The focused slices passed 4 and 1 cases respectively; comparison
  and NetworkX inspector modules then passed all 334 tests (previously 331).
- Full `qa-gate.ps1` against fixed base
  `e26f0fff654293817043ce14cf6cde545f8f363c` passed all hooks across the same
  48 changed paths: 2697 passed, 89 skipped and 3 xpassed; source coverage remains
  4669/4803 statements (97%). Evidence:
  `C:/Users/u776341/.local/share/opencode/shell/f2cb94bb09817f13073690b0b9f5f19574c1ba19/sh_285644f67001r5WJivpKxYvRfP.out`.
  Scratch receipt: `.tmp/qa/reaxys/t-daa6f37736a240baa9b1953d170a143c.json`.
- All invocations retain four workers, `--dist=loadfile`, and the approved
  temporary absolute worktree-source `PYTHONPATH`, restored afterward. Native
  `pwsh -File` gate/push invocations pass the unchanged configured pytest addopts
  plus that scheduling through a single supported `-oaddopts` argument. No test
  exclusions, production changes, QA-script/configuration edits or environment
  operations were introduced. Strict docs were not rerun; merge-time end-to-end
  review remains pending, with no live backend or UI notebook execution enabled.

### Trusted intersphinx documentation inputs (#38 follow-up)

The four inventories below were acquired on 2026-12-16 from official HTTPS
documentation endpoints using PowerShell `Invoke-WebRequest` with successful
default system-trust certificate verification. No TLS bypass, certificate-store,
dependency, runner or QA-environment change was used. The downloaded bytes are
tracked as documentation inputs under `docs/source/_intersphinx/`; Sphinx uses
standard local inventory references while retaining the official documentation
URLs as link bases. Refresh by downloading from the same official HTTPS endpoints
with certificate verification enabled and recording the new SHA-256 hashes here.

| Asset | Official source URL | SHA-256 |
|---|---|---|
| `python.inv` | https://docs.python.org/3/objects.inv | `337873dbe69a9371302ae25704889b22e0c18e5075e9a1ece83b7f928948254d` |
| `pydantic.inv` | https://docs.pydantic.dev/latest/objects.inv | `17a2968495dd42c936f329120ebde5c8bd7571dc9455b7adc81be68b1181c35f` |
| `networkx.inv` | https://networkx.org/documentation/stable/objects.inv | `eb8e30da6fb9d7d6a95453857985dd1275d996e1bd70fcbc2827042f07f84aeb` |
| `neo4j.inv` | https://neo4j.com/docs/api/python-driver/current/objects.inv | `6d3acb43be14f37bceefb33231d57adc5eb9c9bc66447c7e47f750c3982e3697` |

The strict follow-up build now succeeds with zero Sphinx warnings:
`C:/Users/u776341/AppData/Local/Temp/opencode/qa-docs-2182664cf0e14d36bd52c8fd6a925cd1/`.
The earlier failures above remain historical evidence, not current blockers.
Supporting types used by public signatures now have real reference anchors;
explicit alias resolution reaches only documented project or official inventory
targets. Generic type variables are documented as data. Sphinx's standard
`autodoc_typehints = "description"` renders complete parameter/return types in
description fields instead of malformed constructor-signature fragments such as
`dict[str`; annotation information is retained, not ignored. The discovery
docstring correction describes internal wiring/probing without inventing public
internal-function links. Public API groups, canonical notebook locations and
strict warning/error settings are unchanged.

- ADR-030: per-pair observed statistics (amended — the field now sits on `BoundedDistribution`)
- ADR-039: self-describing, name-aware partition key (amends §3/§7 — field → `list[PartitionedCardinalityRow]`, key carries names)
- ADR-015: declared/observed mirror
- ADR-009: inspector query alignment & GraphProfile parity
- ADR-033: Neo4j three-way strategy (drives `constraint_required` / type availability)
- `GraphProfile` / `PropertyProfile` / `CardinalityStats`: `src/orthograph/graph_profile/models.py`
- comparison rules: `src/orthograph/comparison/rules.py`, `src/orthograph/comparison/diff_rules.py`
- E45 epic: `.agentic/planning/active_epics/E45_graphprofile_statistical_model_reshape.md`
- E41 epic: `.agentic/planning/active_epics/E41_conditional_cardinality_profiling.md`
