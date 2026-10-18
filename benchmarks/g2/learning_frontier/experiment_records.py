"""Strict raw-record schema, authority resolution, and sealed partitioning."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from aichiver.crawl.learning.label_authority import authoritative_page_label, page_label_probabilities
from aichiver.db.enums import PageLabelSource, TopicPageLabel
from aichiver.feedback_limits import MAX_FROZEN_CHILD_VALUES
from aichiver.parsing.primitives.link_context import (
    DOM_REGIONS,
    DOM_TAGS,
    LINK_COUNT_BUCKETS,
    LINK_POSITIONS,
    MAX_DOM_PATH_LENGTH,
    TEXT_LENGTH_BUCKETS,
    LinkDomContext,
)
from aichiver.crawl.frontier.fast_feedback import FastFeedbackHistory
from aichiver.crawl.frontier.state import SWEEP_START_CURSOR
from aichiver.url_identity import canonical_wire_url

from .experiment_artifacts import (
    GROUPING_FIELDS,
    PAGE_LENGTHS,
    SEALED_GOLD_ROW_PROFILE,
    SEALED_INPUT_ROW_PROFILE,
    _MAX_TEXT_BYTES,
    _Unavailable,
    _bounded_int,
    _canonical_jsonl,
    _canonical_text,
    _exact_fields,
    _nonnegative_int,
    _optional_bool,
    _optional_intent,
    _optional_nonnegative_int,
    _optional_nonnegative_number,
    _positive_int,
    _positive_unit,
    _snapshot_rows,
    _strict_bool,
)

_TRAIN_KINDS = frozenset({"page", "html_link_direct", "one_hop"})
_VALIDATION_KINDS = frozenset(
    {
        "page",
        "html_link_direct",
        "one_hop",
        "admission",
        "urgency",
        "feature_throughput",
    }
)
_COMMON_FIELDS = frozenset({"record_id", "kind", "observed_at", "group"})
_LINK_FIELDS = frozenset(
    {
        "anchor_text",
        "surrounding_text",
        "left_context",
        "right_context",
        "container_text",
        "dom",
        "source_direct_score",
    }
)
_DOM_FIELDS = frozenset(
    {
        "region",
        "tag_path",
        "container_tag",
        "link_position",
        "link_count_bucket",
        "container_text_length_bucket",
    }
)
_CHILD_FIELDS = frozenset({"child_id", "link", "label_observations"})
_LABEL_FIELDS = frozenset(
    {
        "id",
        "created_at",
        "label",
        "source_kind",
        "sample_weight",
        "provider",
        "model",
        "prompt_version",
    }
)
_SCHEDULER_OBSERVATION_FIELDS = frozenset(
    {"hard_eligible", "reference_revisit_interval_seconds", "rollover"}
)
_ROLLOVER_OBSERVATION_FIELDS = frozenset(
    {
        "cursor_before",
        "fixed_tail_before",
        "max_url_id_at_rollover",
        "cursor_after",
        "fixed_tail_after",
        "threshold_after",
        "policy_version_after",
    }
)


@dataclass(frozen=True, slots=True)
class _Common:
    record_id: str
    observed_at: str
    instant: datetime
    group: dict[str, str | int]


@dataclass(frozen=True, slots=True)
class _HtmlLinkEvidence:
    anchor_text: str | None
    surrounding_text: str | None
    left_context: str | None
    right_context: str | None
    container_text: str | None
    dom: LinkDomContext
    source_direct_score: int | None


@dataclass(frozen=True, slots=True)
class _LabelObservation:
    id: int
    created_at: datetime
    created_at_text: str
    label: TopicPageLabel
    source: PageLabelSource
    sample_weight: float
    provider: str | None
    model: str | None
    prompt_version: str | None


@dataclass(frozen=True, slots=True)
class _AuthoritativeTarget:
    label: TopicPageLabel
    value: float
    trust: float
    provenance_snapshot: dict[str, object]
    observations: tuple[_LabelObservation, ...]


@dataclass(frozen=True, slots=True)
class _PageRecord:
    common: _Common
    document: str
    noisy: bool
    target: _AuthoritativeTarget | None


@dataclass(frozen=True, slots=True)
class _DirectRecord:
    common: _Common
    ranking_id: str
    rank_k: int
    fetched: bool | None
    target: _AuthoritativeTarget | None
    link: _HtmlLinkEvidence


@dataclass(frozen=True, slots=True)
class _Child:
    child_id: str
    link: _HtmlLinkEvidence
    target: _AuthoritativeTarget | None


@dataclass(frozen=True, slots=True)
class _OneHopRecord:
    common: _Common
    parent_link: _HtmlLinkEvidence
    children: tuple[_Child, ...]
    selected_child_id: str | None
    eligible_child_count: int
    observation_complete: bool
    intent: Literal["search", "navigation", "other"] | None


@dataclass(frozen=True, slots=True)
class _AdmissionRecord:
    common: _Common
    batch_id: str
    cost_units: float | None
    target: _AuthoritativeTarget | None
    history: FastFeedbackHistory
    link: _HtmlLinkEvidence


@dataclass(frozen=True, slots=True)
class _RolloverObservation:
    cursor_before: int
    fixed_tail_before: int
    max_url_id_at_rollover: int
    cursor_after: int
    fixed_tail_after: int
    threshold_after: int
    policy_version_after: str


@dataclass(frozen=True, slots=True)
class _SchedulerObservation:
    hard_eligible: bool
    reference_revisit_interval_seconds: int
    rollover: _RolloverObservation | None


@dataclass(frozen=True, slots=True)
class _UrgencyRecord:
    common: _Common
    round_id: str
    candidate_id: str
    restart: bool
    score: int
    uncertainty: int
    processing_completed_count: int
    last_processing_attempted_at: int | None
    last_fetch_attempted_at: int | None
    sweep_started_at: int
    network_failure_count: int
    process_failure_count: int
    scheduler_observation: _SchedulerObservation | None


@dataclass(frozen=True, slots=True)
class _ThroughputRecord:
    common: _Common
    document: str
    candidate_links: tuple[_HtmlLinkEvidence, ...]


_Record = (
    _PageRecord
    | _DirectRecord
    | _OneHopRecord
    | _AdmissionRecord
    | _UrgencyRecord
    | _ThroughputRecord
)


def validate_experiment_records(
    records: tuple[Mapping[str, object], ...],
    *,
    split: Literal["train", "validation", "frozen_test"],
) -> tuple[dict[str, object], ...]:
    """Strictly validate one raw split and return its detached input rows."""

    if split not in {"train", "validation", "frozen_test"}:
        raise ValueError("split must be train, validation, or frozen_test")
    payloads = _snapshot_rows(records, label=split)
    _parse_rows(
        payloads,
        split="train" if split == "train" else "validation",
    )
    return payloads


def _partition_sealed_records(
    records: tuple[Mapping[str, object], ...],
) -> tuple[bytes, bytes]:
    """Split raw sealed rows into canonical, one-to-one input and gold JSONL."""

    payloads = _snapshot_rows(records, label="sealed records")
    parsed = _parse_rows(payloads, split="validation")
    inputs = tuple(
        sorted(
            (_sealed_input_row(record) for record in parsed),
            key=lambda row: str(row["record_id"]),
        )
    )
    gold = tuple(
        sorted(
            (_sealed_gold_row(record) for record in parsed),
            key=lambda row: str(row["record_id"]),
        )
    )
    if tuple(row["record_id"] for row in inputs) != tuple(
        row["record_id"] for row in gold
    ):
        raise RuntimeError("sealed input/gold partition lost one-to-one identity")
    return _canonical_jsonl(inputs), _canonical_jsonl(gold)


def _parse_rows(
    rows: tuple[dict[str, object], ...],
    *,
    split: Literal["train", "validation"],
) -> tuple[_Record, ...]:
    allowed = _TRAIN_KINDS if split == "train" else _VALIDATION_KINDS
    parsed: list[_Record] = []
    seen: set[str] = set()
    for index, row in enumerate(rows, 1):
        kind = row.get("kind")
        if kind not in allowed:
            raise ValueError(f"{split} row {index} has unsupported kind {kind!r}")
        common = _parse_common(row, label=f"{split} row {index}")
        if common.record_id in seen:
            raise ValueError(f"{split} repeats record_id {common.record_id!r}")
        seen.add(common.record_id)
        if kind == "page":
            _exact_fields(
                row,
                _COMMON_FIELDS | {"document", "noisy", "label_observations"},
                label=common.record_id,
            )
            parsed.append(
                _PageRecord(
                    common,
                    _document(row["document"], label="document"),
                    _strict_bool(row["noisy"], label="noisy"),
                    _required_target(
                        row["label_observations"],
                        label="label_observations",
                    ),
                )
            )
        elif kind == "html_link_direct":
            _exact_fields(
                row,
                _COMMON_FIELDS
                | {
                    "ranking_id",
                    "rank_k",
                    "fetched",
                    "label_observations",
                    "link",
                },
                label=common.record_id,
            )
            parsed.append(
                _DirectRecord(
                    common,
                    _canonical_text(row["ranking_id"], label="ranking_id"),
                    _positive_int(row["rank_k"], label="rank_k"),
                    _optional_bool(row["fetched"], label="fetched"),
                    _required_target(
                        row["label_observations"],
                        label="label_observations",
                    ),
                    _parse_link(row["link"], label="link"),
                )
            )
        elif kind == "one_hop":
            _exact_fields(
                row,
                _COMMON_FIELDS
                | {
                    "parent_link",
                    "children",
                    "selected_child_id",
                    "eligible_child_count",
                    "observation_complete",
                    "intent",
                },
                label=common.record_id,
            )
            parsed.append(_parse_one_hop(common, row))
        elif kind == "admission":
            _exact_fields(
                row,
                _COMMON_FIELDS
                | {
                    "batch_id",
                    "cost_units",
                    "label_observations",
                    "history",
                    "link",
                },
                label=common.record_id,
            )
            parsed.append(
                _AdmissionRecord(
                    common,
                    _canonical_text(row["batch_id"], label="batch_id"),
                    _optional_nonnegative_number(
                        row["cost_units"],
                        label="cost_units",
                    ),
                    _required_target(
                        row["label_observations"],
                        label="label_observations",
                    ),
                    _history(row["history"]),
                    _parse_link(row["link"], label="link"),
                )
            )
        elif kind == "urgency":
            parsed.append(_parse_urgency(common, row))
        elif kind == "feature_throughput":
            _exact_fields(
                row,
                _COMMON_FIELDS | {"document", "candidate_links"},
                label=common.record_id,
            )
            links = row["candidate_links"]
            if not isinstance(links, list) or not links:
                raise ValueError("candidate_links must be a non-empty array")
            parsed.append(
                _ThroughputRecord(
                    common,
                    _document(row["document"], label="document"),
                    tuple(
                        _parse_link(link, label=f"candidate_links[{position}]")
                        for position, link in enumerate(links)
                    ),
                )
            )
        else:  # pragma: no cover - closed kind set above.
            raise AssertionError(kind)
    return tuple(
        sorted(parsed, key=lambda item: (item.common.instant, item.common.record_id))
    )


def _parse_common(row: Mapping[str, object], *, label: str) -> _Common:
    record_id = _canonical_text(row.get("record_id"), label=f"{label} record_id")
    observed_at = _canonical_text(
        row.get("observed_at"),
        label=f"{label} observed_at",
    )
    try:
        instant = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{label} observed_at must be ISO-8601") from exc
    if instant.tzinfo is None or instant.utcoffset() != timezone.utc.utcoffset(instant):
        raise ValueError(f"{label} observed_at must use UTC")
    group = row.get("group")
    if type(group) is not dict or set(group) != set(GROUPING_FIELDS):
        raise ValueError(f"{label} group must be apex/template/language/page_length")
    canonical_group: dict[str, str | int] = {}
    for field in GROUPING_FIELDS:
        value = group[field]
        if field == "page_length":
            page_length = _canonical_text(value, label="group.page_length")
            if page_length not in PAGE_LENGTHS:
                raise ValueError("group.page_length must be short, medium, or long")
            canonical_group[field] = page_length
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise TypeError(f"group.{field} must be canonical text or integer")
        canonical_group[field] = (
            _canonical_text(value, label=f"group.{field}")
            if isinstance(value, str)
            else value
        )
    return _Common(record_id, observed_at, instant, canonical_group)


def _parse_link(value: object, *, label: str) -> _HtmlLinkEvidence:
    if type(value) is not dict:
        raise TypeError(f"{label} must be an object")
    _exact_fields(value, _LINK_FIELDS, label=label)
    dom = value["dom"]
    if type(dom) is not dict:
        raise TypeError(f"{label}.dom must be an object")
    _exact_fields(dom, _DOM_FIELDS, label=f"{label}.dom")
    region = _member(dom["region"], DOM_REGIONS, label="dom.region")
    tag_path_raw = dom["tag_path"]
    if not isinstance(tag_path_raw, list) or len(tag_path_raw) > MAX_DOM_PATH_LENGTH:
        raise ValueError(
            f"dom.tag_path must contain at most {MAX_DOM_PATH_LENGTH} tags"
        )
    tag_path = tuple(
        _member(tag, DOM_TAGS, label="dom.tag_path") for tag in tag_path_raw
    )
    context = LinkDomContext(
        region=region,
        tag_path=tag_path,
        container_tag=_member(
            dom["container_tag"], DOM_TAGS, label="dom.container_tag"
        ),
        link_position=_member(
            dom["link_position"], LINK_POSITIONS, label="dom.link_position"
        ),
        link_count_bucket=_member(
            dom["link_count_bucket"],
            LINK_COUNT_BUCKETS,
            label="dom.link_count_bucket",
        ),
        container_text_length_bucket=_member(
            dom["container_text_length_bucket"],
            TEXT_LENGTH_BUCKETS,
            label="dom.container_text_length_bucket",
        ),
    )
    texts = tuple(
        _optional_text(value[field], label=f"{label}.{field}")
        for field in (
            "anchor_text",
            "surrounding_text",
            "left_context",
            "right_context",
            "container_text",
        )
    )
    source_score = value["source_direct_score"]
    if source_score is not None:
        source_score = _bounded_int(
            source_score, label="source_direct_score", maximum=100
        )
    return _HtmlLinkEvidence(*texts, context, source_score)


def _required_target(value: object, *, label: str) -> _AuthoritativeTarget:
    target = _optional_target(value, label=label)
    if target is None:
        raise ValueError(f"{label} must contain an authoritative page label")
    return target


def _optional_target(
    value: object,
    *,
    label: str,
) -> _AuthoritativeTarget | None:
    if not isinstance(value, list):
        raise TypeError(f"{label} must be an array")
    observations: list[_LabelObservation] = []
    seen: set[int] = set()
    for index, raw in enumerate(value):
        if type(raw) is not dict:
            raise TypeError(f"{label}[{index}] must be an object")
        _exact_fields(raw, _LABEL_FIELDS, label=f"{label}[{index}]")
        record_id = raw["id"]
        if isinstance(record_id, bool) or not isinstance(record_id, int) or not -(2**31) <= record_id < 2**31:
            raise ValueError("label id must be a signed 32-bit integer")
        if record_id in seen:
            raise ValueError("label observation ids must be unique")
        seen.add(record_id)
        created_at_text = _canonical_text(raw["created_at"], label="created_at")
        try:
            created_at = datetime.fromisoformat(created_at_text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("label created_at must be ISO-8601") from exc
        if (
            created_at.tzinfo is None
            or created_at.utcoffset() != timezone.utc.utcoffset(created_at)
        ):
            raise ValueError("label created_at must use UTC")
        page_label = _page_label(raw["label"])
        try:
            source = PageLabelSource(raw["source_kind"])
        except (TypeError, ValueError) as exc:
            raise ValueError("source_kind must be human or llm") from exc
        metadata = tuple(
            _optional_text(raw[field], label=field)
            for field in ("provider", "model", "prompt_version")
        )
        if source is PageLabelSource.LLM and any(item is None for item in metadata):
            raise ValueError("LLM labels require provider/model/prompt_version")
        if source is PageLabelSource.HUMAN and any(
            item is not None for item in metadata
        ):
            raise ValueError("human labels must not carry LLM provenance")
        observations.append(
            _LabelObservation(
                id=record_id,
                created_at=created_at,
                created_at_text=created_at_text,
                label=page_label,
                source=source,
                sample_weight=_positive_unit(
                    raw["sample_weight"],
                    label="sample_weight",
                ),
                provider=metadata[0],
                model=metadata[1],
                prompt_version=metadata[2],
            )
        )
    if not observations:
        return None
    ordered = tuple(sorted(observations, key=lambda item: item.id))
    selected = authoritative_page_label(ordered)
    assert selected is not None
    provenance = {
        "observations": [_label_payload(item) for item in ordered],
        "authoritative_label_id": selected.id,
    }
    return _AuthoritativeTarget(
        label=selected.label,
        value=sum(page_label_probabilities(selected.label)[:2]),
        trust=selected.sample_weight,
        provenance_snapshot=provenance,
        observations=ordered,
    )


def _label_payload(observation: _LabelObservation) -> dict[str, object]:
    return {
        "id": observation.id,
        "created_at": observation.created_at_text,
        "label": observation.label.value,
        "source_kind": observation.source.value,
        "sample_weight": observation.sample_weight,
        "provider": observation.provider,
        "model": observation.model,
        "prompt_version": observation.prompt_version,
    }


def _parse_one_hop(
    common: _Common,
    row: Mapping[str, object],
) -> _OneHopRecord:
    raw_children = row["children"]
    if (
        not isinstance(raw_children, list)
        or len(raw_children) > MAX_FROZEN_CHILD_VALUES
    ):
        raise ValueError(
            f"children must be an array of at most {MAX_FROZEN_CHILD_VALUES} items"
        )
    children: list[_Child] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_children):
        if type(raw) is not dict:
            raise TypeError(f"children[{index}] must be an object")
        _exact_fields(raw, _CHILD_FIELDS, label=f"children[{index}]")
        child_id = _canonical_target_id(raw["child_id"])
        if child_id in seen:
            raise ValueError("one-hop child_id values must be canonical-deduplicated")
        seen.add(child_id)
        target = _optional_target(
            raw["label_observations"],
            label="label_observations",
        )
        children.append(
            _Child(
                child_id,
                _parse_link(raw["link"], label=f"children[{index}].link"),
                target,
            )
        )
    selected = row["selected_child_id"]
    if selected is not None:
        selected = _canonical_target_id(selected)
        match = next((child for child in children if child.child_id == selected), None)
        if match is None or match.target is None:
            raise ValueError("selected_child_id must identify an observed child")
    eligible = _nonnegative_int(
        row["eligible_child_count"],
        label="eligible_child_count",
    )
    complete = _strict_bool(
        row["observation_complete"],
        label="observation_complete",
    )
    if eligible < len(children):
        raise ValueError("eligible_child_count is smaller than the child census")
    if complete and eligible != len(children):
        raise ValueError(
            "complete observation must contain the full eligible-child census"
        )
    return _OneHopRecord(
        common,
        _parse_link(row["parent_link"], label="parent_link"),
        tuple(sorted(children, key=lambda child: child.child_id)),
        selected,
        eligible,
        complete,
        _optional_intent(row["intent"]),
    )


def _parse_urgency(
    common: _Common,
    row: Mapping[str, object],
) -> _UrgencyRecord:
    expected = _COMMON_FIELDS | {
        "round_id",
        "candidate_id",
        "restart",
        "score",
        "uncertainty",
        "processing_completed_count",
        "last_processing_attempted_at",
        "last_fetch_attempted_at",
        "sweep_started_at",
        "network_failure_count",
        "process_failure_count",
        "scheduler_observation",
    }
    _exact_fields(row, expected, label=common.record_id)
    return _UrgencyRecord(
        common=common,
        round_id=_canonical_text(row["round_id"], label="round_id"),
        candidate_id=_canonical_text(row["candidate_id"], label="candidate_id"),
        restart=_strict_bool(row["restart"], label="restart"),
        score=_bounded_int(row["score"], label="score", maximum=100),
        uncertainty=_bounded_int(
            row["uncertainty"],
            label="uncertainty",
            maximum=100,
        ),
        processing_completed_count=_nonnegative_int(
            row["processing_completed_count"],
            label="processing_completed_count",
        ),
        last_processing_attempted_at=_optional_nonnegative_int(
            row["last_processing_attempted_at"],
            label="last_processing_attempted_at",
        ),
        last_fetch_attempted_at=_optional_nonnegative_int(
            row["last_fetch_attempted_at"],
            label="last_fetch_attempted_at",
        ),
        sweep_started_at=_nonnegative_int(
            row["sweep_started_at"],
            label="sweep_started_at",
        ),
        network_failure_count=_nonnegative_int(
            row["network_failure_count"],
            label="network_failure_count",
        ),
        process_failure_count=_nonnegative_int(
            row["process_failure_count"],
            label="process_failure_count",
        ),
        scheduler_observation=_parse_scheduler_observation(
            row["scheduler_observation"]
        ),
    )


def _parse_scheduler_observation(value: object) -> _SchedulerObservation | None:
    if value is None:
        return None
    if type(value) is not dict:
        raise TypeError("scheduler_observation must be an object or null")
    _exact_fields(
        value,
        _SCHEDULER_OBSERVATION_FIELDS,
        label="scheduler_observation",
    )
    rollover_raw = value["rollover"]
    rollover: _RolloverObservation | None = None
    if rollover_raw is not None:
        if type(rollover_raw) is not dict:
            raise TypeError("scheduler_observation.rollover must be an object or null")
        _exact_fields(
            rollover_raw,
            _ROLLOVER_OBSERVATION_FIELDS,
            label="scheduler_observation.rollover",
        )
        rollover = _RolloverObservation(
            cursor_before=_sweep_position(
                rollover_raw["cursor_before"],
                label="cursor_before",
            ),
            fixed_tail_before=_sweep_position(
                rollover_raw["fixed_tail_before"],
                label="fixed_tail_before",
            ),
            max_url_id_at_rollover=_sweep_position(
                rollover_raw["max_url_id_at_rollover"],
                label="max_url_id_at_rollover",
            ),
            cursor_after=_sweep_position(
                rollover_raw["cursor_after"],
                label="cursor_after",
            ),
            fixed_tail_after=_sweep_position(
                rollover_raw["fixed_tail_after"],
                label="fixed_tail_after",
            ),
            threshold_after=_nonnegative_int(
                rollover_raw["threshold_after"],
                label="threshold_after",
            ),
            policy_version_after=_canonical_text(
                rollover_raw["policy_version_after"],
                label="policy_version_after",
            ),
        )
        if rollover.cursor_before > rollover.fixed_tail_before:
            raise ValueError("rollover cursor_before exceeds fixed_tail_before")
    return _SchedulerObservation(
        hard_eligible=_strict_bool(
            value["hard_eligible"],
            label="hard_eligible",
        ),
        reference_revisit_interval_seconds=_nonnegative_int(
            value["reference_revisit_interval_seconds"],
            label="reference_revisit_interval_seconds",
        ),
        rollover=rollover,
    )


def _sealed_input_row(record: _Record) -> dict[str, object]:
    row: dict[str, object] = {
        "profile": SEALED_INPUT_ROW_PROFILE,
        **_common_output(record.common),
    }
    if isinstance(record, _PageRecord):
        row.update(kind="page", document=record.document, noisy=record.noisy)
    elif isinstance(record, _DirectRecord):
        row.update(
            kind="html_link_direct",
            ranking_id=record.ranking_id,
            rank_k=record.rank_k,
            link=_link_payload(record.link),
        )
    elif isinstance(record, _OneHopRecord):
        row.update(
            kind="one_hop",
            parent_link=_link_payload(record.parent_link),
            children=[
                {"child_id": child.child_id, "link": _link_payload(child.link)}
                for child in record.children
            ],
        )
    elif isinstance(record, _AdmissionRecord):
        row.update(
            kind="admission",
            batch_id=record.batch_id,
            history=record.history.value,
            link=_link_payload(record.link),
        )
    elif isinstance(record, _UrgencyRecord):
        row.update(
            kind="urgency",
            round_id=record.round_id,
            candidate_id=record.candidate_id,
            restart=record.restart,
            score=record.score,
            uncertainty=record.uncertainty,
            processing_completed_count=record.processing_completed_count,
            last_processing_attempted_at=record.last_processing_attempted_at,
            last_fetch_attempted_at=record.last_fetch_attempted_at,
            sweep_started_at=record.sweep_started_at,
            network_failure_count=record.network_failure_count,
            process_failure_count=record.process_failure_count,
        )
    elif isinstance(record, _ThroughputRecord):
        row.update(
            kind="feature_throughput",
            document=record.document,
            candidate_links=[_link_payload(link) for link in record.candidate_links],
        )
    else:  # pragma: no cover - closed record union.
        raise AssertionError(type(record))
    return row


def _sealed_gold_row(record: _Record) -> dict[str, object]:
    gold: dict[str, object]
    if isinstance(record, _PageRecord):
        assert record.target is not None
        gold = {"label_observations": _target_observations(record.target)}
    elif isinstance(record, _DirectRecord):
        assert record.target is not None
        gold = {
            "fetched": record.fetched,
            "label_observations": _target_observations(record.target),
        }
    elif isinstance(record, _OneHopRecord):
        gold = {
            "children": [
                {
                    "child_id": child.child_id,
                    "label_observations": (
                        []
                        if child.target is None
                        else _target_observations(child.target)
                    ),
                }
                for child in record.children
            ],
            "selected_child_id": record.selected_child_id,
            "eligible_child_count": record.eligible_child_count,
            "observation_complete": record.observation_complete,
            "intent": record.intent,
        }
    elif isinstance(record, _AdmissionRecord):
        assert record.target is not None
        gold = {
            "cost_units": record.cost_units,
            "label_observations": _target_observations(record.target),
        }
    elif isinstance(record, _UrgencyRecord):
        gold = {
            "scheduler_observation": _scheduler_observation_payload(
                record.scheduler_observation
            )
        }
    elif isinstance(record, _ThroughputRecord):
        gold = {}
    else:  # pragma: no cover - closed record union.
        raise AssertionError(type(record))
    return {
        "profile": SEALED_GOLD_ROW_PROFILE,
        "record_id": record.common.record_id,
        "kind": _record_kind(record),
        "observed_at": record.common.observed_at,
        "group": dict(record.common.group),
        "gold": gold,
    }


def _target_observations(target: _AuthoritativeTarget) -> list[dict[str, object]]:
    return [_label_payload(item) for item in target.observations]


def _latest_source_label(
    target: _AuthoritativeTarget,
    source: PageLabelSource,
) -> str | None:
    selected = max(
        (
            observation
            for observation in target.observations
            if observation.source is source
        ),
        key=lambda observation: (observation.created_at, observation.id),
        default=None,
    )
    return None if selected is None else selected.label.value


def _scheduler_observation_payload(
    observation: _SchedulerObservation | None,
) -> dict[str, object] | None:
    if observation is None:
        return None
    rollover = observation.rollover
    return {
        "hard_eligible": observation.hard_eligible,
        "reference_revisit_interval_seconds": (
            observation.reference_revisit_interval_seconds
        ),
        "rollover": (
            None
            if rollover is None
            else {
                "cursor_before": rollover.cursor_before,
                "fixed_tail_before": rollover.fixed_tail_before,
                "max_url_id_at_rollover": rollover.max_url_id_at_rollover,
                "cursor_after": rollover.cursor_after,
                "fixed_tail_after": rollover.fixed_tail_after,
                "threshold_after": rollover.threshold_after,
                "policy_version_after": rollover.policy_version_after,
            }
        ),
    }


def _link_payload(link: _HtmlLinkEvidence) -> dict[str, object]:
    return {
        "anchor_text": link.anchor_text,
        "surrounding_text": link.surrounding_text,
        "left_context": link.left_context,
        "right_context": link.right_context,
        "container_text": link.container_text,
        "dom": {
            "region": link.dom.region,
            "tag_path": list(link.dom.tag_path),
            "container_tag": link.dom.container_tag,
            "link_position": link.dom.link_position,
            "link_count_bucket": link.dom.link_count_bucket,
            "container_text_length_bucket": (link.dom.container_text_length_bucket),
        },
        "source_direct_score": link.source_direct_score,
    }


def _record_kind(record: _Record) -> str:
    if isinstance(record, _PageRecord):
        return "page"
    if isinstance(record, _DirectRecord):
        return "html_link_direct"
    if isinstance(record, _OneHopRecord):
        return "one_hop"
    if isinstance(record, _AdmissionRecord):
        return "admission"
    if isinstance(record, _UrgencyRecord):
        return "urgency"
    if isinstance(record, _ThroughputRecord):
        return "feature_throughput"
    raise AssertionError(type(record))


def _parse_sealed_inputs(
    rows: tuple[dict[str, object], ...],
) -> tuple[_Record, ...]:
    identities = [row.get("record_id") for row in rows]
    if not all(isinstance(identity, str) for identity in identities):
        raise ValueError("sealed input record_id must be text")
    if identities != sorted(identities) or len(set(identities)) != len(identities):
        raise ValueError("sealed input record_id values must be unique and sorted")
    parsed: list[_Record] = []
    for row in rows:
        if row.get("profile") != SEALED_INPUT_ROW_PROFILE:
            raise ValueError("sealed input row profile is unsupported")
        base = {key: value for key, value in row.items() if key != "profile"}
        kind = base.get("kind")
        common = _parse_common(base, label="sealed input row")
        if kind == "page":
            _exact_fields(
                row,
                {"profile"} | _COMMON_FIELDS | {"document", "noisy"},
                label="sealed page input",
            )
            parsed.append(
                _PageRecord(
                    common,
                    _document(base["document"], label="document"),
                    _strict_bool(base["noisy"], label="noisy"),
                    None,
                )
            )
        elif kind == "html_link_direct":
            _exact_fields(
                row,
                {"profile"} | _COMMON_FIELDS | {"ranking_id", "rank_k", "link"},
                label="sealed direct input",
            )
            parsed.append(
                _DirectRecord(
                    common,
                    _canonical_text(base["ranking_id"], label="ranking_id"),
                    _positive_int(base["rank_k"], label="rank_k"),
                    None,
                    None,
                    _parse_link(base["link"], label="link"),
                )
            )
        elif kind == "one_hop":
            _exact_fields(
                row,
                {"profile"} | _COMMON_FIELDS | {"parent_link", "children"},
                label="sealed one-hop input",
            )
            children = base["children"]
            if (
                not isinstance(children, list)
                or len(children) > MAX_FROZEN_CHILD_VALUES
            ):
                raise ValueError("sealed one-hop children are invalid")
            parsed_children: list[_Child] = []
            seen: set[str] = set()
            for index, child in enumerate(children):
                if type(child) is not dict:
                    raise ValueError("sealed one-hop child must be an object")
                _exact_fields(
                    child,
                    {"child_id", "link"},
                    label="sealed one-hop child",
                )
                child_id = _canonical_target_id(child["child_id"])
                if child_id in seen:
                    raise ValueError("sealed one-hop child identities must be unique")
                seen.add(child_id)
                parsed_children.append(
                    _Child(
                        child_id,
                        _parse_link(child["link"], label=f"children[{index}].link"),
                        None,
                    )
                )
            parsed.append(
                _OneHopRecord(
                    common,
                    _parse_link(base["parent_link"], label="parent_link"),
                    tuple(sorted(parsed_children, key=lambda child: child.child_id)),
                    None,
                    len(parsed_children),
                    False,
                    None,
                )
            )
        elif kind == "admission":
            _exact_fields(
                row,
                {"profile"} | _COMMON_FIELDS | {"batch_id", "history", "link"},
                label="sealed admission input",
            )
            parsed.append(
                _AdmissionRecord(
                    common,
                    _canonical_text(base["batch_id"], label="batch_id"),
                    None,
                    None,
                    _history(base["history"]),
                    _parse_link(base["link"], label="link"),
                )
            )
        elif kind == "urgency":
            _exact_fields(
                row,
                {"profile"}
                | _COMMON_FIELDS
                | {
                    "round_id",
                    "candidate_id",
                    "restart",
                    "score",
                    "uncertainty",
                    "processing_completed_count",
                    "last_processing_attempted_at",
                    "last_fetch_attempted_at",
                    "sweep_started_at",
                    "network_failure_count",
                    "process_failure_count",
                },
                label="sealed urgency input",
            )
            urgency_payload = dict(base)
            urgency_payload["scheduler_observation"] = None
            parsed.append(_parse_urgency(common, urgency_payload))
        elif kind == "feature_throughput":
            _exact_fields(
                row,
                {"profile"} | _COMMON_FIELDS | {"document", "candidate_links"},
                label="sealed throughput input",
            )
            links = base["candidate_links"]
            if not isinstance(links, list) or not links:
                raise ValueError("candidate_links must be a non-empty array")
            parsed.append(
                _ThroughputRecord(
                    common,
                    _document(base["document"], label="document"),
                    tuple(
                        _parse_link(link, label=f"candidate_links[{index}]")
                        for index, link in enumerate(links)
                    ),
                )
            )
        else:
            raise ValueError(f"sealed input kind is unsupported: {kind!r}")
    present = {_record_kind(record) for record in parsed}
    missing = sorted(_VALIDATION_KINDS - present)
    if missing:
        raise _Unavailable(
            "sealed_input_evidence_missing",
            "sealed input lacks required kinds: " + ", ".join(missing),
        )
    return tuple(
        sorted(parsed, key=lambda item: (item.common.instant, item.common.record_id))
    )


def _require_split_contract(
    train: tuple[_Record, ...],
    validation: tuple[_Record, ...],
) -> None:
    if train[-1].common.instant >= validation[0].common.instant:
        raise _Unavailable(
            "train_validation_window_overlap",
            "every train observation must precede every validation observation",
        )
    train_ids = {record.common.record_id for record in train}
    validation_ids = {record.common.record_id for record in validation}
    if train_ids & validation_ids:
        raise _Unavailable(
            "train_validation_record_overlap",
            "train and validation share a record_id",
        )
    for field in ("apex", "template"):
        left = {record.common.group[field] for record in train}
        right = {record.common.group[field] for record in validation}
        if left & right:
            raise _Unavailable(
                "train_validation_group_leakage",
                f"train and validation share leakage identity group.{field}",
            )


def _provenance_snapshot(records: tuple[_Record, ...]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for record in records:
        targets: list[tuple[str, _AuthoritativeTarget]] = []
        if isinstance(record, (_PageRecord, _DirectRecord, _AdmissionRecord)):
            if record.target is not None:
                targets.append(("target", record.target))
        elif isinstance(record, _OneHopRecord):
            targets.extend(
                (child.child_id, child.target)
                for child in record.children
                if child.target is not None
            )
        rows.extend(
            {
                "record_id": record.common.record_id,
                "role": role,
                "provenance": target.provenance_snapshot,
            }
            for role, target in targets
        )
    return sorted(rows, key=lambda row: (str(row["record_id"]), str(row["role"])))


def _common_output(common: _Common) -> dict[str, object]:
    return {
        "record_id": common.record_id,
        "observed_at": common.observed_at,
        "group": dict(common.group),
    }


def _canonical_target_id(value: object) -> str:
    try:
        if not isinstance(value, str) or canonical_wire_url(value) != value:
            raise ValueError("noncanonical target URL")
    except (TypeError, ValueError) as exc:
        raise ValueError("child_id must be a canonical target URL") from exc
    return value


def _page_label(value: object) -> TopicPageLabel:
    try:
        return TopicPageLabel(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("label must be strong, weak, or irrelevant") from exc


def _history(value: object) -> FastFeedbackHistory:
    try:
        return FastFeedbackHistory(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("history is unsupported") from exc


def _member(value: object, allowed: frozenset[str], *, label: str) -> str:
    text = _canonical_text(value, label=label, maximum_bytes=64)
    if text not in allowed:
        raise ValueError(f"{label} is unsupported")
    return text


def _document(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be non-empty text")
    if len(value.encode("utf-8")) > _MAX_TEXT_BYTES:
        raise ValueError(f"{label} exceeds {_MAX_TEXT_BYTES} UTF-8 bytes")
    return value


def _optional_text(value: object, *, label: str) -> str | None:
    if value is None:
        return None
    return _canonical_text(value, label=label, maximum_bytes=16_384, strip=False)


def _sweep_position(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not SWEEP_START_CURSOR <= value < 2**31:
        raise ValueError(f"{label} must be a sweep position")
    return value


__all__ = [
    "validate_experiment_records",
]
