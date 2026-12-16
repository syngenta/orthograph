"""GraphValidator -- validates graph data against a GraphDefinition."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from orthograph.diagnostics.classification import EntityType, Severity
from orthograph.diagnostics.result import ValidationIssue, ValidationResult
from orthograph.graph_definition.graph_definition import GraphDefinition
from orthograph.graph_definition.identity import NodeIdentity, extract_identity
from orthograph.graph_definition.models import (
    CardinalitySpec,
    ConditionalCardinality,
    NodeModel,
    RelationshipModel,
    coerce_match_value,
    representative_spec,
)


_RelRecord = tuple[type[RelationshipModel], NodeIdentity, NodeIdentity, dict[str, Any]]
_RawRelRecord = tuple[str, object, object, dict[str, Any], bool]
_EndpointCandidate = tuple[type[RelationshipModel], NodeIdentity, NodeIdentity]

_DegreeCounts = dict[tuple[NodeIdentity, str], int]

# Sorted (key, value) pairs selected from one endpoint's properties.
# Equal selections share one identity regardless of insertion order.
_EndpointProps = tuple[tuple[str, object], ...]

# Absolute partition key: (source-label-node discriminator props,
# target-label-node discriminator props).  Always built in source-then-target
# order regardless of side — the absolute convention (see the ``models`` module
# docstring, the one place the convention is stated).
_Partition = tuple[_EndpointProps, _EndpointProps]

_PartitionCounts = dict[tuple[NodeIdentity, str, str], dict[_Partition, int]]


@dataclass(frozen=True)
class _IndexedNode:
    """An addressable node's raw UID and properties, indexed by scoped identity.

    Internal currency for referential-integrity and conditional-cardinality
    checks; never crosses the public API boundary.
    """

    label: str
    uid: object
    props: Mapping[str, object] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Input unpacking helpers
# ---------------------------------------------------------------------------


def _unpack_node(
    node: dict[str, Any] | NodeModel,
) -> tuple[str | None, dict[str, Any]]:
    """Return (label, props) from a node dict or NodeModel instance.

    ``props`` contains only property fields — never any dunder meta keys.
    """
    if isinstance(node, NodeModel):
        return node.__label__, node.model_dump()
    data = dict(node)
    return data.pop("__label__", None), data


def _unpack_rel(
    rel: dict[str, Any] | RelationshipModel,
) -> tuple[str | None, object, object, dict[str, Any]]:
    """Return (label, src_uid, tgt_uid, props) from a relationship dict or instance.

    ``props`` contains only property fields — never any dunder meta keys.
    For a ``RelationshipModel`` instance, ``src_uid`` and ``tgt_uid`` are
    always ``None`` because endpoint identity is not part of the model schema;
    callers that pass model instances must not require endpoint-uid validation.
    """
    if isinstance(rel, RelationshipModel):
        return rel.__label__, None, None, rel.model_dump()
    data = dict(rel)
    label = data.pop("__label__", None)
    src_uid = data.pop("__source_uid__", None)
    tgt_uid = data.pop("__target_uid__", None)
    return label, src_uid, tgt_uid, data


def _endpoint_candidates(
    shapes: list[type[RelationshipModel]],
    src_uid: object,
    tgt_uid: object,
    identities: set[NodeIdentity],
) -> tuple[set[_EndpointCandidate], tuple[set[str], set[str]]]:
    """Find declared-shape endpoint pairs, including quarantined candidates.

    Undirected candidates are normalised to the shape's absolute endpoint order;
    equivalent orientations identify a single pair rather than ambiguity.
    """
    candidates: set[_EndpointCandidate] = set()
    expected: tuple[set[str], set[str]] = (set(), set())
    for shape in shapes:
        orientations = [(shape.__source_label__, shape.__target_label__, False)]
        if not shape.__directed__ and shape.__source_label__ != shape.__target_label__:
            orientations.append((shape.__target_label__, shape.__source_label__, True))
        for src_label, tgt_label, reverse in orientations:
            expected[0].add(src_label)
            expected[1].add(tgt_label)
            source = extract_identity(src_label, src_uid)
            target = extract_identity(tgt_label, tgt_uid)
            if (
                source is not None
                and target is not None
                and source in identities
                and target in identities
            ):
                candidates.add(
                    (shape, target, source) if reverse else (shape, source, target)
                )
    return candidates, expected


def _unresolved_reference_issues(
    label: str,
    src_uid: object,
    tgt_uid: object,
    expected: tuple[set[str], set[str]],
    labels_by_uid: dict[NodeIdentity, set[str]],
    quarantined: set[NodeIdentity],
    shapes: list[type[RelationshipModel]],
) -> list[ValidationIssue]:
    """Diagnose dangling, quarantined and wrong-label references with no valid pair."""
    issues: list[ValidationIssue] = []
    entity_id = f"{label}:{src_uid}->{tgt_uid}"
    for index, (uid, role) in enumerate(((src_uid, "source"), (tgt_uid, "target"))):
        uid_identity = extract_identity("", uid)
        actual = labels_by_uid.get(uid_identity, set()) if uid_identity else set()
        eligible = {
            extract_identity(endpoint_label, uid) for endpoint_label in expected[index]
        }
        if eligible & quarantined:
            code = "AMBIGUOUS_REFERENCE"
        elif not actual:
            code = "DANGLING_REFERENCE"
        elif not actual & expected[index]:
            code = "WRONG_ENDPOINT_TYPE"
        else:
            continue
        issues.append(
            ValidationIssue(
                code=code,
                severity=Severity.ERROR,
                entity_type=EntityType.RELATIONSHIP,
                entity_id=entity_id,
                message=(
                    f"{role.capitalize()} node {uid!r}: "
                    f"{code.lower().replace('_', ' ')}"
                    + (
                        "; declared candidates: "
                        + ", ".join(sorted(shape.rel_key() for shape in shapes))
                        + "; correct duplicate node identities in the supplied batch."
                        if code == "AMBIGUOUS_REFERENCE"
                        else ""
                    )
                ),
                context={
                    "uid": uid,
                    "role": role,
                    "actual": sorted(actual),
                    "expected": sorted(expected[index]),
                    **(
                        {
                            "reason": "quarantined_identity",
                            "shapes": sorted(shape.rel_key() for shape in shapes),
                            "remediation": (
                                "Correct duplicate node identities "
                                "in the supplied batch."
                            ),
                        }
                        if code == "AMBIGUOUS_REFERENCE"
                        else {}
                    ),
                },
            )
        )
    if not issues:
        issues.append(
            ValidationIssue(
                code="WRONG_ENDPOINT_TYPE",
                severity=Severity.ERROR,
                entity_type=EntityType.RELATIONSHIP,
                entity_id=entity_id,
                message=f"Endpoints do not match any declared '{label}' shape",
            )
        )
    return issues


def _ambiguous_endpoint_issue(
    label: str,
    src_uid: object,
    tgt_uid: object,
    candidates: set[_EndpointCandidate],
    quarantined: set[NodeIdentity],
) -> ValidationIssue:
    """Describe candidate signatures and pairs without choosing a first match."""
    duplicate = any(
        source in quarantined or target in quarantined
        for _, source, target in candidates
    )
    shapes = sorted({shape.rel_key() for shape, _, _ in candidates})
    pairs = sorted(
        f"{shape.rel_key()}: "
        f"{source[0]}({source[1].__name__}, {source[2]!r}) -> "
        f"{target[0]}({target[1].__name__}, {target[2]!r})"
        for shape, source, target in candidates
    )
    remediation = (
        "Correct duplicate node identities in the supplied batch."
        if duplicate
        else "Correct UID references or narrow the declared endpoint shapes; "
        "relationship properties cannot select a shape."
    )
    reason = "quarantined_identity" if duplicate else "multiple_endpoint_pairs"
    return ValidationIssue(
        code="AMBIGUOUS_REFERENCE",
        severity=Severity.ERROR,
        entity_type=EntityType.RELATIONSHIP,
        entity_id=f"{label}:{src_uid}->{tgt_uid}",
        message=(
            f"Relationship '{label}' has ambiguous endpoint identities "
            f"({reason}); candidates: {', '.join(pairs)}. {remediation}"
        ),
        context={
            "source_uid": src_uid,
            "target_uid": tgt_uid,
            "shapes": shapes,
            "candidates": pairs,
            "reason": reason,
            "remediation": remediation,
        },
    )


def _cardinality_violation_issue(
    uid: object,
    node_label: str,
    rel_type: type[RelationshipModel],
    direction: str,
    count: int,
) -> ValidationIssue | None:
    """Return a CARDINALITY_VIOLATION issue if ``count`` is out of range, else None."""
    raw_cardinality = (
        rel_type.source_cardinality()
        if direction != "incoming"
        else rel_type.target_cardinality()
    )
    # conditional sides are resolved per pair elsewhere; this
    # constant path collapses any residual conditional (e.g. an undirected
    # side, not partitioned) to its representative spec rather than crashing.
    cardinality = representative_spec(raw_cardinality)
    if cardinality.contains(count):
        return None
    return ValidationIssue(
        code="CARDINALITY_VIOLATION",
        severity=Severity.ERROR,
        entity_type=EntityType.NODE,
        entity_id=f"{node_label}:{uid}",
        message=(
            f"Node '{uid}' ({node_label}) has {count} {direction} "
            f"{rel_type.__label__} relationships, "
            f"expected {cardinality.notation}"
        ),
        context={
            "rel_label": rel_type.__label__,
            "direction": direction,
            "expected_min": cardinality.min,
            "expected_max": cardinality.max,
            "actual": count,
        },
    )


# ---------------------------------------------------------------------------
# Conditional-cardinality checks
# ---------------------------------------------------------------------------


def _referenced_source_keys(card: ConditionalCardinality) -> frozenset[str]:
    """Keys any rule discriminates on for the edge's source-label node (absolute)."""
    keys: set[str] = set()
    for rule in card.rules:
        keys.update(rule.source.conditions)
    return frozenset(keys)


def _referenced_target_keys(card: ConditionalCardinality) -> frozenset[str]:
    """Keys any rule discriminates on for the edge's target-label node (absolute)."""
    keys: set[str] = set()
    for rule in card.rules:
        keys.update(rule.target.conditions)
    return frozenset(keys)


def _select(props: Mapping[str, object], keys: frozenset[str]) -> _EndpointProps:
    """Project *props* onto *keys*, sorted, as a canonical partition component.

    Enum-valued discriminators are reduced to their ``.value`` (via
    :func:`coerce_match_value`) so an observed partition key built from a node's
    ``model_dump()`` (which preserves a plain ``enum.Enum`` member) shares the
    identity of the declared partition authored with the underlying literal.
    Without this, the observed ``(kind, Genre.DRAMA)`` partition and the declared
    ``(kind, "drama")`` partition would never coincide, splitting the count and
    producing a spurious violation.
    """
    return tuple(sorted((k, coerce_match_value(props.get(k))) for k in keys))


def _partition_endpoints(
    partition: _Partition,
) -> tuple[dict[str, object], dict[str, object]]:
    """Split a partition into (source-label props, target-label props) dicts.

    The fixed source-then-target order is the absolute convention (see the
    ``models`` module docstring).
    """
    src, tgt = partition
    return dict(src), dict(tgt)


def _node_matches_any_rule(
    card: ConditionalCardinality, side: str, counted_node_props: Mapping[str, object]
) -> bool:
    """Return True when some rule's counted-endpoint predicate matches this node.

    The counted endpoint is ``rule.source`` on the source side and ``rule.target``
    on the target side (absolute convention, ADR-032 §1a). A wildcard there matches
    every node, so its presence means the node is never "unmatched".
    """
    for rule in card.rules:
        own = rule.source if side == "source" else rule.target
        if own.matches(counted_node_props):
            return True
    return False


def _declared_partitions(
    card: ConditionalCardinality, side: str, counted_node_props: Mapping[str, object]
) -> set[_Partition]:
    """Return partitions a rule pins for this node so a missing one is checked.

    A rule contributes a partition only when its counted-endpoint predicate
    matches the node *and* the opposite-endpoint predicate fixes a value for every
    key that endpoint discriminates on (a fully-determined partition). The pinned
    partition carries both endpoints' selected props (absolute convention): the
    counted node supplies its own matched values, the opposite endpoint the rule's.
    """
    src_keys = _referenced_source_keys(card)
    tgt_keys = _referenced_target_keys(card)
    self_keys = src_keys if side == "source" else tgt_keys
    other_keys = tgt_keys if side == "source" else src_keys

    partitions: set[_Partition] = set()
    for rule in card.rules:
        own = rule.source if side == "source" else rule.target
        other = rule.target if side == "source" else rule.source
        if not own.matches(counted_node_props):
            continue
        if not other_keys <= other.conditions.keys():
            continue
        self_sel = _select(counted_node_props, self_keys)
        other_sel = tuple(sorted((k, other.conditions[k]) for k in other_keys))
        partition = (self_sel, other_sel) if side == "source" else (other_sel, self_sel)
        partitions.add(partition)
    return partitions


def _discriminator_value(
    props: Mapping[str, object], keys: frozenset[str]
) -> object | None:
    """Return the single discriminator value for *keys* read from *props*.

    Conditional cardinality rules discriminate on one property per endpoint in
    practice; the reported ``*_kind`` is that property's value (or ``None`` when
    the endpoint has no discriminator or the value is absent).
    """
    if len(keys) == 1:
        return props.get(next(iter(keys)))
    return None


def _conditional_violation_issue(
    uid: object,
    node_label: str,
    rel_label: str,
    side: str,
    partition: _Partition,
    spec: CardinalitySpec,
    count: int,
    card: ConditionalCardinality,
) -> ValidationIssue:
    """Build a CARDINALITY_VIOLATION naming the source/target discriminator values."""
    src_props, tgt_props = _partition_endpoints(partition)
    source_kind = _discriminator_value(src_props, _referenced_source_keys(card))
    target_kind = _discriminator_value(tgt_props, _referenced_target_keys(card))
    direction = "outgoing" if side == "source" else "incoming"
    max_str = "*" if spec.max is None else str(spec.max)
    return ValidationIssue(
        code="CARDINALITY_VIOLATION",
        severity=Severity.ERROR,
        entity_type=EntityType.NODE,
        entity_id=f"{node_label}:{uid}",
        message=(
            f"Node '{uid}' ({node_label}) has {count} {direction} {rel_label} "
            f"relationships for pair (source={source_kind!r}, "
            f"target={target_kind!r}), expected {spec.min}..{max_str}"
        ),
        context={
            "rel_label": rel_label,
            "direction": direction,
            "source_kind": source_kind,
            "target_kind": target_kind,
            "expected_min": spec.min,
            "expected_max": spec.max,
            "actual": count,
        },
    )


def _counted_keys(card: ConditionalCardinality, side: str) -> frozenset[str]:
    """Keys the counted endpoint discriminates on for *side* (absolute convention)."""
    return (
        _referenced_source_keys(card)
        if side == "source"
        else _referenced_target_keys(card)
    )


def _unmatched_kind_issue(
    uid: object,
    node_label: str,
    rel_label: str,
    side: str,
    counted_node_props: Mapping[str, object],
    card: ConditionalCardinality,
) -> ValidationIssue:
    """Build the CARDINALITY_UNMATCHED_KIND INFO for an unmodelled discriminator."""
    val = _discriminator_value(counted_node_props, _counted_keys(card, side))
    role = "source" if side == "source" else "target"
    return ValidationIssue(
        code="CARDINALITY_UNMATCHED_KIND",
        severity=Severity.INFO,
        entity_type=EntityType.NODE,
        entity_id=f"{node_label}:{uid}",
        message=(
            f"Node '{uid}' ({node_label}) {val!r} matches no {rel_label} "
            f"{role} cardinality rule; the default bound applies."
        ),
        context={
            "rel_label": rel_label,
            "side": side,
            f"{role}_kind": val,
        },
    )


def _default_floor_issue(
    uid: object,
    node_label: str,
    rel_label: str,
    side: str,
    counted_node_props: Mapping[str, object],
    spec: CardinalitySpec,
    total: int,
    card: ConditionalCardinality,
) -> ValidationIssue | None:
    """Return a CARDINALITY_VIOLATION when an unmatched node's total degree on
    this side breaks the ``default`` bound, else ``None``.

    A node whose discriminator matches no rule is governed solely by ``default``
    Enforcing ``default`` against the node's *total* side degree
    keeps a ``min > 0`` default from silently passing a node with no edges
    A permissive default (``min == 0``) admits a
    zero total, so this never fires for the common ``ZERO_OR_MORE`` default.
    """
    if spec.contains(total):
        return None
    val = _discriminator_value(counted_node_props, _counted_keys(card, side))
    role = "source" if side == "source" else "target"
    direction = "outgoing" if side == "source" else "incoming"
    max_str = "*" if spec.max is None else str(spec.max)
    return ValidationIssue(
        code="CARDINALITY_VIOLATION",
        severity=Severity.ERROR,
        entity_type=EntityType.NODE,
        entity_id=f"{node_label}:{uid}",
        message=(
            f"Node '{uid}' ({node_label}) {val!r} matches no {rel_label} "
            f"{role} cardinality rule and has {total} {direction} relationships, "
            f"violating the default bound {spec.min}..{max_str}"
        ),
        context={
            "rel_label": rel_label,
            "direction": direction,
            f"{role}_kind": val,
            "default": True,
            "expected_min": spec.min,
            "expected_max": spec.max,
            "actual": total,
        },
    )


def _check_conditional_side(
    uid: object,
    node_label: str,
    counted_node_props: Mapping[str, object],
    rel_type: type[RelationshipModel],
    side: str,
    card: ConditionalCardinality,
    observed: dict[_Partition, int],
    total: int,
) -> list[ValidationIssue]:
    """Check one conditional cardinality side of a node, partition by partition.

    Each partition's bound comes from ``card.resolve_for_pair(self, other)``; a
    declared-but-unobserved partition counts as 0 so an unmet ``min`` is caught.
    A node whose discriminator matches no rule is governed by ``default``: its
    total side degree is checked against the default (so a ``min > 0`` default is
    not silently skipped) and a CARDINALITY_UNMATCHED_KIND INFO is emitted.
    """
    issues: list[ValidationIssue] = []
    partitions = set(observed) | _declared_partitions(card, side, counted_node_props)

    for partition in partitions:
        # ``resolve_for_pair`` takes (source-label props, target-label props) in
        # that fixed order — the absolute convention (``models`` module docstring).
        source_side_props, target_side_props = _partition_endpoints(partition)
        spec = card.resolve_for_pair(source_side_props, target_side_props)
        count = observed.get(partition, 0)
        if not spec.contains(count):
            issues.append(
                _conditional_violation_issue(
                    uid,
                    node_label,
                    rel_type.__label__,
                    side,
                    partition,
                    spec,
                    count,
                    card,
                )
            )

    if not _node_matches_any_rule(card, side, counted_node_props):
        floor = _default_floor_issue(
            uid,
            node_label,
            rel_type.__label__,
            side,
            counted_node_props,
            card.default,
            total,
            card,
        )
        if floor is not None:
            issues.append(floor)
        issues.append(
            _unmatched_kind_issue(
                uid, node_label, rel_type.__label__, side, counted_node_props, card
            )
        )

    return issues


def _collect_present_labels(
    items: Sequence[dict[str, Any] | NodeModel | RelationshipModel],
    *,
    unpack: Any,
) -> set[str]:
    """Return the set of ``__label__`` values present in *items*."""
    labels: set[str] = set()
    for item in items:
        label = unpack(item)[0]
        if label:
            labels.add(label)
    return labels


def _pydantic_issues(
    entity_type: EntityType,
    entity_id: str,
    exc: PydanticValidationError,
) -> list[ValidationIssue]:
    """Convert a PydanticValidationError into a list of ValidationIssues."""
    return [
        ValidationIssue(
            code="PROPERTY_VALIDATION_ERROR",
            severity=Severity.ERROR,
            entity_type=entity_type,
            entity_id=entity_id,
            message=(
                f"Validation error: {err['msg']} "
                f"(field: {'.'.join(str(loc) for loc in err['loc'])})"
            ),
            context={"pydantic_error": err},
        )
        for err in exc.errors()
    ]


def _extra_properties_issue(
    entity_type: EntityType,
    entity_id: str,
    extra: set[str],
) -> ValidationIssue:
    """Return an EXTRA_PROPERTIES issue for ``extra`` property keys."""
    return ValidationIssue(
        code="EXTRA_PROPERTIES",
        severity=Severity.ERROR,
        entity_type=entity_type,
        entity_id=entity_id,
        message=f"Extra properties not in model: {', '.join(sorted(extra))}",
        context={"extra": sorted(extra)},
    )


def _validate_props(
    entity_type: EntityType,
    entity_id: str,
    model_type: type[NodeModel] | type[RelationshipModel],
    props: dict[str, Any],
    result: "ValidationResult",
) -> bool:
    """Diagnose extra and invalid properties; return whether all properties pass.

    Nodes retain valid UID identities independently of unrelated property errors.
    Relationships with any property error never contribute to cardinality.
    """
    extra = set(props.keys()) - model_type.get_all_property_names()
    valid = not extra
    if extra:
        result.add(_extra_properties_issue(entity_type, entity_id, extra))

    try:
        model_type.model_validate(props)
    except PydanticValidationError as e:
        valid = False
        for issue in _pydantic_issues(entity_type, entity_id, e):
            result.add(issue)
    return valid


# ---------------------------------------------------------------------------
# Conditional-cardinality partitioning helpers
# ---------------------------------------------------------------------------


def _absolute_partition(
    card: ConditionalCardinality,
    src_node: "_IndexedNode | None",
    tgt_node: "_IndexedNode | None",
) -> _Partition:
    """Build the absolute (source-label props, target-label props) partition key.

    Selects, from each endpoint, the keys any rule discriminates on for that
    endpoint (the absolute convention; see the ``models`` module docstring). A
    dangling/absent endpoint reads its selected keys as ``None``.
    """
    src_props = src_node.props if src_node is not None else {}
    tgt_props = tgt_node.props if tgt_node is not None else {}
    return (
        _select(src_props, _referenced_source_keys(card)),
        _select(tgt_props, _referenced_target_keys(card)),
    )


def _accumulate_partition(
    partitioned: _PartitionCounts,
    uid: NodeIdentity,
    rel_label: str,
    side: str,
    card: ConditionalCardinality,
    src_node: "_IndexedNode | None",
    tgt_node: "_IndexedNode | None",
) -> None:
    """Increment the partition count for one edge of a conditional side.

    The partition is the absolute (source-label, target-label) discriminator key
    Counts are keyed by scoped identity, relationship shape and cardinality side.
    """
    partition = _absolute_partition(card, src_node, tgt_node)
    partitioned[(uid, rel_label, side)][partition] += 1


def _partition_counts(
    rel_records: list[_RelRecord],
    node_index: dict[NodeIdentity, _IndexedNode],
) -> _PartitionCounts:
    """Partition fully resolved directed edges by both absolute endpoints.

    Scoped node identity, relationship shape and side isolate each count.
    Constant cardinality sides keep the unpartitioned total-count path.
    """
    partitioned: _PartitionCounts = defaultdict(lambda: defaultdict(int))

    for rel_type, src_uid, tgt_uid, _ in rel_records:
        if not rel_type.__directed__:
            continue
        label = rel_type.rel_key()
        src_node = node_index.get(src_uid)
        tgt_node = node_index.get(tgt_uid)
        src_card = rel_type.source_cardinality()
        if isinstance(src_card, ConditionalCardinality):
            _accumulate_partition(
                partitioned,
                src_uid,
                label,
                "source",
                src_card,
                src_node,
                tgt_node,
            )
        tgt_card = rel_type.target_cardinality()
        if isinstance(tgt_card, ConditionalCardinality):
            _accumulate_partition(
                partitioned,
                tgt_uid,
                label,
                "target",
                tgt_card,
                src_node,
                tgt_node,
            )

    return partitioned


def _count_rel_degrees(
    rel_records: list[_RelRecord],
) -> tuple[_DegreeCounts, _DegreeCounts, _DegreeCounts]:
    """Accumulate outgoing, incoming, and undirected degree counts.

    Returns ``(outgoing_counts, incoming_counts, undirected_counts)`` where
    each maps ``(node_identity, relationship_shape)`` to the number of occurrences.
    Undirected counts include both endpoints for each undirected relationship.
    """
    outgoing: _DegreeCounts = defaultdict(int)
    incoming: _DegreeCounts = defaultdict(int)
    undirected: _DegreeCounts = defaultdict(int)

    for rel_type, src_uid, tgt_uid, _ in rel_records:
        label = rel_type.rel_key()
        if rel_type.__directed__:
            outgoing[(src_uid, label)] += 1
            incoming[(tgt_uid, label)] += 1
        else:
            undirected[(src_uid, label)] += 1
            undirected[(tgt_uid, label)] += 1

    return outgoing, incoming, undirected


def _check_one_side(
    uid: object,
    node_label: str,
    counted_node_props: Mapping[str, object],
    rel_type: type[RelationshipModel],
    side: str,
    card: CardinalitySpec | ConditionalCardinality,
    direction: str,
    constant_count: int,
    observed_partitions: dict[_Partition, int],
    total: int,
) -> list[ValidationIssue]:
    """Check one cardinality side (source or target) of a single node.

    A :class:`ConditionalCardinality` takes the partitioned per-pair path; a
    constant bound takes the single-count path. ``direction`` and the counts are
    resolved by the caller because they differ per side (an undirected rel is
    counted as a node's *total* degree, a directed one by its outgoing/incoming
    degree).
    """
    if isinstance(card, ConditionalCardinality):
        return _check_conditional_side(
            uid,
            node_label,
            counted_node_props,
            rel_type,
            side,
            card,
            observed_partitions,
            total,
        )
    issue = _cardinality_violation_issue(
        uid, node_label, rel_type, direction, constant_count
    )
    return [issue] if issue is not None else []


def _check_node_cardinality(
    uid: NodeIdentity,
    node_label: str,
    node_type: Any,
    counted_node_props: Mapping[str, object],
    graph_definition: GraphDefinition,
    outgoing: _DegreeCounts,
    incoming: _DegreeCounts,
    undirected: _DegreeCounts,
    partitioned: _PartitionCounts,
) -> list[ValidationIssue]:
    """Return cardinality violations for a single node across all its rel types.

    Reads as: for each outgoing rel check the source side; for each incoming
    *directed* rel check the target side. The directed/undirected distinction
    only matters on the outgoing walk — an undirected rel is counted as the
    node's total degree (and skipped on the incoming walk so it is not counted
    twice). :func:`_check_one_side` owns the constant-vs-conditional decision.
    """
    issues: list[ValidationIssue] = []

    for rel_type in graph_definition.get_outgoing_relationship_types(node_type):
        is_undirected = not rel_type.__directed__
        # A conditional side only partitions when the rel is directed; an
        # undirected side resolves through the constant path below.
        card: CardinalitySpec | ConditionalCardinality = (
            representative_spec(rel_type.source_cardinality())
            if is_undirected
            else rel_type.source_cardinality()
        )
        issues += _check_one_side(
            uid[2],
            node_label,
            counted_node_props,
            rel_type,
            "source",
            card,
            direction="total" if is_undirected else "outgoing",
            constant_count=(undirected if is_undirected else outgoing).get(
                (uid, rel_type.rel_key()), 0
            ),
            observed_partitions=partitioned.get(
                (uid, rel_type.rel_key(), "source"), {}
            ),
            total=outgoing.get((uid, rel_type.rel_key()), 0),
        )

    for rel_type in graph_definition.get_incoming_relationship_types(node_type):
        if not rel_type.__directed__:
            continue
        issues += _check_one_side(
            uid[2],
            node_label,
            counted_node_props,
            rel_type,
            "target",
            rel_type.target_cardinality(),
            direction="incoming",
            constant_count=incoming.get((uid, rel_type.rel_key()), 0),
            observed_partitions=partitioned.get(
                (uid, rel_type.rel_key(), "target"), {}
            ),
            total=incoming.get((uid, rel_type.rel_key()), 0),
        )

    return issues


class GraphValidator:
    """Validates graph data (nodes + relationships) against a GraphDefinition.

    Performs: label checks, property validation, referential integrity,
    cardinality checks, and entity presence checks.
    """

    def __init__(self, graph_definition: GraphDefinition) -> None:
        self.graph_definition = graph_definition

    def validate(
        self,
        nodes: Sequence[dict[str, Any] | NodeModel],
        relationships: Sequence[dict[str, Any] | RelationshipModel] | None = None,
    ) -> ValidationResult:
        """Full graph validation: nodes, relationships, references, cardinality."""
        result = ValidationResult()

        if relationships is None:
            relationships = []

        node_result, node_index, quarantined = self._validate_and_index_nodes(nodes)
        result.merge(node_result)

        rel_result, rel_records = self._validate_and_collect_rels(relationships)
        result.merge(rel_result)

        # Referential integrity + endpoint type checks
        ref_result, resolved, observed_shapes = self._check_referential_integrity(
            rel_records, node_index, quarantined
        )
        result.merge(ref_result)

        # Cardinality checks
        card_result = self._check_cardinality(node_index, resolved)
        result.merge(card_result)

        # Entity presence checks
        presence_result = self._check_entity_presence(
            nodes, relationships, observed_shapes
        )
        result.merge(presence_result)

        return result

    def validate_nodes(
        self, nodes: Sequence[dict[str, Any] | NodeModel]
    ) -> ValidationResult:
        """Validate nodes only (no referential or cardinality checks)."""
        result, _, _ = self._validate_and_index_nodes(nodes)
        return result

    def validate_relationships(
        self,
        relationships: Sequence[dict[str, Any] | RelationshipModel],
    ) -> ValidationResult:
        """Validate relationships only (no referential checks)."""
        result, records = self._validate_and_collect_rels(relationships)
        for label, source, target, _, _ in records:
            shapes = self.graph_definition.get_relationship_types_by_label(label)
            if len(shapes) > 1:
                signatures = sorted(shape.rel_key() for shape in shapes)
                remediation = (
                    "Supply endpoint nodes to validate_data; relationship properties "
                    "cannot select a shape."
                )
                result.add(
                    ValidationIssue(
                        code="AMBIGUOUS_REFERENCE",
                        severity=Severity.ERROR,
                        entity_type=EntityType.RELATIONSHIP,
                        entity_id=f"{label}:{source}->{target}",
                        message=(
                            "Nodes are required to resolve overloaded "
                            f"relationship '{label}'; declared candidates: "
                            f"{', '.join(signatures)}. {remediation}"
                        ),
                        context={
                            "shapes": signatures,
                            "reason": "nodes_required",
                            "remediation": remediation,
                        },
                    )
                )
        return result

    # --- Internal: node validation ---

    def _validate_and_index_nodes(
        self, nodes: Sequence[dict[str, Any] | NodeModel]
    ) -> tuple[ValidationResult, dict[NodeIdentity, _IndexedNode], set[NodeIdentity]]:
        """Index raw label/type/value identities, quarantining every duplicate.

        Returns diagnostics, addressable nodes, and quarantined identities.
        """
        result = ValidationResult()
        node_index: dict[NodeIdentity, _IndexedNode] = {}
        positions: dict[NodeIdentity, list[int]] = defaultdict(list)

        for i, node in enumerate(nodes):
            label, props = _unpack_node(node)

            if label is None:
                result.add(
                    ValidationIssue(
                        code="MISSING_LABEL",
                        severity=Severity.ERROR,
                        entity_type=EntityType.NODE,
                        entity_id=f"node[{i}]",
                        message="Node is missing __label__ field",
                    )
                )
                continue

            node_type = self.graph_definition.get_node_type(label)
            if node_type is None:
                result.add(
                    ValidationIssue(
                        code="UNKNOWN_NODE_LABEL",
                        severity=Severity.ERROR,
                        entity_type=EntityType.NODE,
                        entity_id=f"node[{i}]",
                        message=f"Unknown node label: {label}",
                        context={"label": label},
                    )
                )
                continue

            entity_id = f"node[{i}]:{label}"
            node_result = ValidationResult()
            _validate_props(EntityType.NODE, entity_id, node_type, props, node_result)
            result.merge(node_result)

            uid_field = node_type.__uid_field__
            if not uid_field:
                continue
            identity = extract_identity(label, props.get(uid_field))
            uid_invalid = any(
                issue.context.get("pydantic_error", {}).get("loc", ())[:1]
                == (uid_field,)
                for issue in node_result.issues
            )
            if identity is None or uid_invalid:
                result.add(
                    ValidationIssue(
                        code="INVALID_UID",
                        severity=Severity.ERROR,
                        entity_type=EntityType.NODE,
                        entity_id=entity_id,
                        message=(
                            f"Node '{label}' has an invalid UID field '{uid_field}'"
                        ),
                        context={
                            "label": label,
                            "uid_field": uid_field,
                            "uid": props.get(uid_field),
                            "position": i,
                        },
                    )
                )
                continue
            positions[identity].append(i)
            node_index[identity] = _IndexedNode(
                label=label, uid=identity[2], props=dict(props)
            )

        quarantined: set[NodeIdentity] = set()
        for identity, duplicates in positions.items():
            if len(duplicates) > 1:
                label, _, uid = identity
                node_index.pop(identity, None)
                quarantined.add(identity)
                result.add(
                    ValidationIssue(
                        code="DUPLICATE_NODE_IDENTITY",
                        severity=Severity.ERROR,
                        entity_type=EntityType.NODE,
                        entity_id=f"{label}:{uid}",
                        message=(
                            f"Duplicate node identity for '{label}' UID {uid!r} "
                            f"at input positions {duplicates}; all records quarantined"
                        ),
                        context={"label": label, "uid": uid, "positions": duplicates},
                    )
                )
        return result, node_index, quarantined

    # --- Internal: relationship validation ---

    def _validate_and_collect_rels(
        self,
        relationships: Sequence[dict[str, Any] | RelationshipModel],
    ) -> tuple[ValidationResult, list[_RawRelRecord]]:
        """Validate relationship envelopes and collect raw endpoint references.

        Single-shape properties are checked here; overloaded shapes are checked
        only after unambiguous endpoint resolution, never to choose a shape.
        Property-invalid records retain references but cannot contribute counts.
        """
        result = ValidationResult()
        records: list[_RawRelRecord] = []

        for i, rel in enumerate(relationships):
            label, src_uid, tgt_uid, props = _unpack_rel(rel)

            if label is None:
                result.add(
                    ValidationIssue(
                        code="MISSING_LABEL",
                        severity=Severity.ERROR,
                        entity_type=EntityType.RELATIONSHIP,
                        entity_id=f"rel[{i}]",
                        message="Relationship is missing __label__",
                    )
                )
                continue

            shapes = self.graph_definition.get_relationship_types_by_label(label)
            if not shapes:
                result.add(
                    ValidationIssue(
                        code="UNKNOWN_RELATIONSHIP_LABEL",
                        severity=Severity.ERROR,
                        entity_type=EntityType.RELATIONSHIP,
                        entity_id=f"rel[{i}]",
                        message=f"Unknown relationship label: {label}",
                        context={"label": label},
                    )
                )
                continue

            if src_uid is None or tgt_uid is None:
                result.add(
                    ValidationIssue(
                        code="MISSING_ENDPOINT",
                        severity=Severity.ERROR,
                        entity_type=EntityType.RELATIONSHIP,
                        entity_id=f"rel[{i}]:{label}",
                        message="Relationship missing __source_uid__ or __target_uid__",
                    )
                )

            entity_id = f"rel[{i}]:{label}"
            invalid = False
            for uid, role in ((src_uid, "source"), (tgt_uid, "target")):
                if extract_identity("", uid) is None:
                    result.add(
                        ValidationIssue(
                            code="INVALID_UID",
                            severity=Severity.ERROR,
                            entity_type=EntityType.RELATIONSHIP,
                            entity_id=entity_id,
                            message=f"Invalid {role} UID reference {uid!r}",
                            context={"uid": uid, "role": role},
                        )
                    )
                    invalid = True
            if invalid:
                continue
            properties_valid = len(shapes) != 1 or _validate_props(
                EntityType.RELATIONSHIP, entity_id, shapes[0], props, result
            )
            records.append((label, src_uid, tgt_uid, props, properties_valid))

        return result, records

    # --- Internal: referential integrity ---

    def _check_referential_integrity(
        self,
        rel_records: list[_RawRelRecord],
        node_index: dict[NodeIdentity, _IndexedNode],
        quarantined: set[NodeIdentity],
    ) -> tuple[ValidationResult, list[_RelRecord], set[str]]:
        """Resolve endpoint pairs, tracking presence separately from valid counts."""
        result = ValidationResult()
        resolved: list[_RelRecord] = []
        observed_shapes: set[str] = set()
        identities = set(node_index) | quarantined
        labels_by_uid: dict[NodeIdentity, set[str]] = defaultdict(set)
        for node_label, uid_type, uid in identities:
            labels_by_uid[("", uid_type, uid)].add(node_label)

        for label, src_uid, tgt_uid, props, properties_valid in rel_records:
            shapes = self.graph_definition.get_relationship_types_by_label(label)
            entity_id = f"{label}:{src_uid}->{tgt_uid}"
            candidates, expected = _endpoint_candidates(
                shapes, src_uid, tgt_uid, identities
            )
            if len(candidates) == 1:
                shape, source, target = next(iter(candidates))
                if source not in quarantined and target not in quarantined:
                    observed_shapes.add(shape.rel_key())
                    if properties_valid and (
                        len(shapes) == 1
                        or _validate_props(
                            EntityType.RELATIONSHIP, entity_id, shape, props, result
                        )
                    ):
                        resolved.append((shape, source, target, props))
                    continue
            if candidates:
                result.add(
                    _ambiguous_endpoint_issue(
                        label, src_uid, tgt_uid, candidates, quarantined
                    )
                )
                continue
            for issue in _unresolved_reference_issues(
                label, src_uid, tgt_uid, expected, labels_by_uid, quarantined, shapes
            ):
                result.add(issue)
        return result, resolved, observed_shapes

    # --- Internal: cardinality checks ---

    def _check_cardinality(
        self,
        node_index: dict[NodeIdentity, _IndexedNode],
        rel_records: list[_RelRecord],
    ) -> ValidationResult:
        result = ValidationResult()
        outgoing, incoming, undirected = _count_rel_degrees(rel_records)
        partitioned = _partition_counts(rel_records, node_index)

        for uid, indexed in node_index.items():
            node_type = self.graph_definition.get_node_type(indexed.label)
            if node_type is None:
                continue
            for issue in _check_node_cardinality(
                uid,
                indexed.label,
                node_type,
                indexed.props,
                self.graph_definition,
                outgoing,
                incoming,
                undirected,
                partitioned,
            ):
                result.add(issue)

        return result

    # --- Internal: entity presence ---

    def _check_entity_presence(
        self,
        nodes: Sequence[dict[str, Any] | NodeModel],
        relationships: Sequence[dict[str, Any] | RelationshipModel],
        observed_shapes: set[str],
    ) -> ValidationResult:
        """Check required types observed in this batch, not per-node participation."""
        result = ValidationResult()

        present_node_labels = _collect_present_labels(nodes, unpack=_unpack_node)
        for nt in self.graph_definition.node_types:
            if not nt.__optional__ and nt.__label__ not in present_node_labels:
                result.add(
                    ValidationIssue(
                        code="MISSING_REQUIRED_TYPE",
                        severity=Severity.ERROR,
                        entity_type=EntityType.NODE,
                        entity_id=nt.__label__,
                        message=f"Required node type "
                        f"'{nt.__label__}' has no instances in data",
                    )
                )

        present_rel_labels = _collect_present_labels(relationships, unpack=_unpack_rel)
        for rt in self.graph_definition.relationship_types:
            overloaded = (
                len(self.graph_definition.get_relationship_types_by_label(rt.__label__))
                > 1
            )
            present = (
                rt.rel_key() in observed_shapes
                if overloaded
                else rt.__label__ in present_rel_labels
            )
            if not rt.__optional__ and not present:
                entity_id = rt.rel_key() if overloaded else rt.__label__
                result.add(
                    ValidationIssue(
                        code="MISSING_REQUIRED_TYPE",
                        severity=Severity.ERROR,
                        entity_type=EntityType.RELATIONSHIP,
                        entity_id=entity_id,
                        message=(
                            f"Required relationship type '{entity_id}' was not "
                            "observed in the supplied validation batch"
                        ),
                    )
                )

        return result
