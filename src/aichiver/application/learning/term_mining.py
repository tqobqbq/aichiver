"""Offline content-level topic-term mining.

This module owns corpus construction and the review lifecycle.  The pure miner
never sees URL identity; this layer uses the immutable URL/capture relationship
to identify each readable document and to make a deterministic sampling window.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass

from charset_normalizer import from_bytes
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.application.learning.label_authority import authoritative_page_label
from aichiver.application.learning.review_payloads import normalize_term_key
from aichiver.db.enums import TopicPageLabel, TopicTermStatus
from aichiver.db.models import (
    GetCapture,
    TopicPageLabelRecord,
    TopicTermCandidate,
)
from aichiver.extract.readable_text import readable_text_preview
from aichiver.extract.primitives.lexical import any_terms_match, normalize_text
from aichiver.learning.topic.term_mining import (
    MinedDocument,
    MinedTerm,
    MiningReport,
    TermMiningParameters,
    mine_term_report,
)
from aichiver.learning.topic.page_scorer import (
    TOPIC_PAGE_SCORER_VERSION,
    score_topic_page,
)
from aichiver.learning.topic.profile import (
    TopicProfile,
    load_topic_profile,
    with_approved_terms,
)
from aichiver.replay import capture_lookup
from aichiver.replay.capture_lookup import ReplayGraphError, ReplaySelection
from aichiver.settings import get_settings

_USEFUL_ARTIFACT_PROFILE = "aichiver.site-ai-useful-artifact-v1"
_EVIDENCE_PROFILE = "content-term-mining-v5"
_LEXICAL_VERSION = "shared-lexical-v1"
_MATCHER_VERSION = "topic-matcher-v2"
_CANDIDATE_GENERATOR_VERSION = "contrastive-miner-v5"
_MAX_PER_CORPUS_LIMIT = 2_000

@dataclass(frozen=True, slots=True)
class _CaptureEvidence:
    url_id: int
    capture_id: int


_RUN_FIELDS = (
    "run_id",
    "contract_digest",
    "lexicon_generation",
    "lexicon_snapshot_digest",
    "capture_window_digest",
    "window_sample",
    "window_overlap",
    "outcome_reason",
    "qualified",
    "selected",
    "independent",
    "independence_basis",
    "kind",
    "boundary_entropy",
    "internal_cohesion",
    "log_odds_z",
    "positive_doc_freq",
    "background_doc_freq",
    "positive_occurrences",
    "background_occurrences",
    "positive_doc_rate",
    "background_doc_rate",
    "document_rate_lift",
    "qualified_fold_count",
    "eligible_fold_count",
    "fixed_fold_stable",
    "fixed_fold_fallback",
)


@dataclass(frozen=True, slots=True)
class LexiconSnapshot:
    """Immutable vocabulary view used for one mining generation."""

    generation: str
    digest: str
    normalization_version: str
    matcher_version: str
    candidate_generator_version: str
    approved_terms: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "generation": self.generation,
            "digest": self.digest,
            "normalization_version": self.normalization_version,
            "matcher_version": self.matcher_version,
            "candidate_generator_version": self.candidate_generator_version,
            "approved_terms": list(self.approved_terms),
        }


def mine_topic_terms_from_content(
    db: Session,
    *,
    parameters: TermMiningParameters | None = None,
    per_corpus_limit: int = 2000,
    text_loader: Callable[
        [Session, int, ReplaySelection, bytes],
        str | None,
    ]
    | None = None,
) -> dict[str, object]:
    """Run one deterministic content-mining pass and upsert review candidates."""

    params = parameters or TermMiningParameters()
    loader = text_loader or _load_capture_text
    profile = runtime_topic_profile(db)
    snapshot = _lexicon_snapshot(profile)
    per_corpus_limit = max(
        1,
        min(int(per_corpus_limit), _MAX_PER_CORPUS_LIMIT),
    )
    existing = _existing_terms(db)
    pending_terms = [
        row.term for row in existing.values() if row.status == TopicTermStatus.PENDING
    ]

    scanned: dict[str, int] = {
        "positive": 0,
        "background": 0,
        "unreadable": 0,
        "human_strong": 0,
        "human_irrelevant": 0,
        "bootstrap_primary": 0,
        "grey_band": 0,
    }
    capture_rows = _capture_rows(db, limit=per_corpus_limit * 4)
    verified_captures = _verified_capture_map(db, capture_rows)
    labels = _authoritative_page_labels(
        db,
        [row.url_id for row in capture_rows],
    )
    documents: list[MinedDocument] = []
    input_ids: list[tuple[int, int]] = []
    corpus_manifest: list[tuple[str, str, str, int, int]] = []
    for evidence in capture_rows:
        url_id = evidence.url_id
        capture_id = evidence.capture_id
        selection = verified_captures[capture_id]
        text = _verified_capture_text(
            db,
            url_id=url_id,
            selection=selection,
            loader=loader,
        )
        if not text:
            scanned["unreadable"] += 1
            continue
        page_score = score_topic_page(text, profile)
        bucket, reason = _corpus_bucket(
            text,
            page_score,
            labels.get(url_id),
            profile,
            params,
        )
        if bucket is None:
            scanned["grey_band"] += 1
            continue
        if scanned[bucket] >= per_corpus_limit:
            continue
        if reason == "human_strong":
            scanned["human_strong"] += 1
        elif reason == "human_irrelevant":
            scanned["human_irrelevant"] += 1
        elif reason == "bootstrap_primary":
            scanned["bootstrap_primary"] += 1
        scanned[bucket] += 1
        document_key = f"url:{url_id}:capture:{capture_id}"
        input_ids.append((url_id, capture_id))
        corpus_manifest.append(
            (
                document_key,
                bucket,
                reason,
                url_id,
                capture_id,
            )
        )
        documents.append(
            MinedDocument(
                text=text,
                topic_score=(
                    params.positive_threshold
                    if bucket == "positive"
                    else params.background_threshold - 1
                ),
                document_key=document_key,
            )
        )

    corpus_manifest.sort()
    report = mine_term_report(documents, params, tracked_terms=pending_terms)
    profile_terms = _profile_terms(profile)
    blocked = {
        key
        for key, row in existing.items()
        if row.status in {TopicTermStatus.APPROVED, TopicTermStatus.REJECTED}
    }
    fresh = [
        term
        for term in report.selected_terms
        if normalize_term_key(term.term) not in blocked | profile_terms
    ]
    # Include durable capture identity and corpus provenance in the run key. A
    # label change can leave the URL/capture pair unchanged while moving a
    # document between positive/background, so IDs alone are insufficient.
    input_digest = _digest(corpus_manifest)
    contract_digest = _stability_contract_digest(
        snapshot,
        params,
        per_corpus_limit=per_corpus_limit,
    )
    run_id = _digest(
        {
            "contract_digest": contract_digest,
            "input_digest": input_digest,
        }
    )
    window_sample = _window_sample(input_ids)
    created, updated = (
        _upsert_candidates(
            db,
            report,
            fresh,
            run_id=run_id,
            contract_digest=contract_digest,
            snapshot=snapshot,
            capture_window_digest=input_digest,
            window_sample=window_sample,
        )
        if report.corpus_ready
        else (0, 0)
    )
    outcome_counts = dict(report.outcome_reason_counts)
    result: dict[str, object] = {
        "profile": _EVIDENCE_PROFILE,
        "source": "post-fetch score_topic_page buckets over capture identities",
        "topic_profile_digest": snapshot.digest,
        "lexicon_snapshot": snapshot.as_dict(),
        "topic_page_scorer_version": TOPIC_PAGE_SCORER_VERSION,
        "candidate_generator_version": _CANDIDATE_GENERATOR_VERSION,
        "capture_window_digest": input_digest,
        "run_id": run_id,
        "contract_digest": contract_digest,
        "positive_documents": report.positive_documents,
        "background_documents": report.background_documents,
        "unreadable_documents": scanned["unreadable"],
        "human_strong_documents": scanned["human_strong"],
        "human_irrelevant_documents": scanned["human_irrelevant"],
        "bootstrap_primary_documents": scanned["bootstrap_primary"],
        "grey_band_documents": scanned["grey_band"],
        "corpus_ready": report.corpus_ready,
        "candidate_confidence": 0.0 if not report.corpus_ready else None,
        "first_pass_candidate_count": report.first_pass_candidate_count,
        "second_pass_candidate_count": report.second_pass_candidate_count,
        "candidate_outcomes": len(report.outcomes),
        "outcome_reason_counts": outcome_counts,
        "mined_terms": len(report.selected_terms),
        "qualified_terms": sum(1 for item in report.outcomes if item.qualified),
        "new_candidates": created,
        "updated_pending_candidates": updated,
        "skipped_known_terms": len(report.selected_terms) - len(fresh),
        "limitations": [
            "latest_capture_only",
            f"per_corpus_limit_{per_corpus_limit}",
            "no_cross_capture_content_deduplication",
            "weak_pages_stay_in_the_grey_band",
            "candidates_require_human_approval",
        ],
    }
    return result


def _capture_rows(db: Session, *, limit: int) -> list[_CaptureEvidence]:
    latest = (
        select(
            GetCapture.url_id.label("url_id"),
            func.max(GetCapture.id).label("capture_id"),
        )
        .group_by(GetCapture.url_id)
        .subquery("latest_get_captures")
    )
    labeled_ids: list[int] = []
    seen_labeled_ids: set[int] = set()
    for (url_id,) in (
        db.query(TopicPageLabelRecord.url_id)
        .order_by(
            TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc()
        )
        .limit(limit)
        .all()
    ):
        value = int(url_id)
        if value not in seen_labeled_ids:
            labeled_ids.append(value)
            seen_labeled_ids.add(value)

    labeled_by_id: dict[int, _CaptureEvidence] = {}
    if labeled_ids:
        for url_id, capture_id in db.execute(
            select(latest.c.url_id, latest.c.capture_id).where(
                latest.c.url_id.in_(labeled_ids)
            )
        ):
            labeled_by_id[int(url_id)] = _CaptureEvidence(
                int(url_id), int(capture_id)
            )
    labeled_rows = [
        labeled_by_id[url_id] for url_id in labeled_ids if url_id in labeled_by_id
    ]
    recent_rows = [
        _CaptureEvidence(int(url_id), int(capture_id))
        for url_id, capture_id in db.execute(
            select(latest.c.url_id, latest.c.capture_id)
            .order_by(latest.c.url_id.desc())
            .limit(limit)
        )
    ]
    seen = {row.url_id for row in labeled_rows}
    return [*labeled_rows, *(row for row in recent_rows if row.url_id not in seen)]


def _verified_capture_map(
    db: Session,
    rows: list[_CaptureEvidence],
) -> dict[int, ReplaySelection]:
    capture_ids = list(dict.fromkeys(row.capture_id for row in rows))
    verified: dict[int, ReplaySelection] = {}
    batch_size = capture_lookup.MAX_CAPTURE_SELECTION_BATCH_SIZE
    for offset in range(0, len(capture_ids), batch_size):
        batch = capture_ids[offset : offset + batch_size]
        for selection in capture_lookup.capture_selections(
            db,
            capture_kind="get",
            capture_ids=batch,
        ):
            verified[int(selection.capture.id)] = selection
    return verified


def _verified_capture_text(
    db: Session,
    *,
    url_id: int,
    selection: ReplaySelection,
    loader: Callable[[Session, int, ReplaySelection, bytes], str | None],
) -> str | None:
    capture_id = int(selection.capture.id)
    if int(selection.capture.url_id) != url_id:
        raise ReplayGraphError(
            f"GET capture {capture_id} does not belong to URL {url_id}"
        )
    raw = capture_lookup.read_selection_bytes(selection)
    return loader(db, url_id, selection, raw)


def _authoritative_page_labels(
    db: Session,
    url_ids: list[int],
) -> dict[int, TopicPageLabel]:
    if not url_ids:
        return {}
    rows = (
        db.query(TopicPageLabelRecord)
        .filter(TopicPageLabelRecord.url_id.in_(url_ids))
        .order_by(
            TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc()
        )
        .all()
    )
    grouped: dict[int, list[TopicPageLabelRecord]] = {}
    for row in rows:
        grouped.setdefault(int(row.url_id), []).append(row)
    return {
        url_id: selected.label
        for url_id, group in grouped.items()
        if (selected := authoritative_page_label(group)) is not None
    }


def _corpus_bucket(
    text: str,
    page_score: int,
    label: TopicPageLabel | None,
    profile: TopicProfile,
    params: TermMiningParameters,
) -> tuple[str | None, str]:
    if label == TopicPageLabel.STRONG:
        return "positive", "human_strong"
    if label == TopicPageLabel.IRRELEVANT:
        return "background", "human_irrelevant"
    if label == TopicPageLabel.WEAK:
        return None, "human_weak"
    if page_score >= params.positive_threshold:
        return "positive", "rule_positive"
    primary_terms = (
        profile.canonical_name,
        *profile.aliases,
        *profile.transliterations,
    )
    if page_score >= max(
        params.bootstrap_positive_threshold,
        params.background_threshold + 1,
    ) and any_terms_match(text, primary_terms):
        return "positive", "bootstrap_primary"
    if page_score < params.background_threshold:
        return "background", "rule_background"
    return None, "grey_band"


def runtime_topic_profile(db: Session) -> TopicProfile:
    profile = load_topic_profile(get_settings())
    approved = (
        db.query(TopicTermCandidate)
        .filter(TopicTermCandidate.is_approved.is_(True))
        .all()
    )
    return with_approved_terms(profile, (row.term for row in approved))


def _lexicon_snapshot(profile: TopicProfile) -> LexiconSnapshot:
    approved = tuple(
        sorted(
            {
                normalized
                for term in profile.approved_terms
                if (normalized := normalize_term_key(term))
            }
        )
    )
    payload = {
        "canonical_name": normalize_text(profile.canonical_name),
        "aliases": tuple(sorted(normalize_text(term) for term in profile.aliases)),
        "transliterations": tuple(
            sorted(normalize_text(term) for term in profile.transliterations)
        ),
        "negative_terms": tuple(
            sorted(normalize_text(term) for term in profile.negative_terms)
        ),
        "approved_terms": approved,
        "normalization_version": _LEXICAL_VERSION,
        "matcher_version": _MATCHER_VERSION,
        "candidate_generator_version": _CANDIDATE_GENERATOR_VERSION,
    }
    digest = _digest(payload)
    return LexiconSnapshot(
        generation=f"lex-{digest[:16]}",
        digest=digest,
        normalization_version=_LEXICAL_VERSION,
        matcher_version=_MATCHER_VERSION,
        candidate_generator_version=_CANDIDATE_GENERATOR_VERSION,
        approved_terms=approved,
    )


def _stability_contract_digest(
    snapshot: LexiconSnapshot,
    params: TermMiningParameters,
    *,
    per_corpus_limit: int = 2000,
) -> str:
    return _digest(
        {
            "lexicon_snapshot_digest": snapshot.digest,
            "normalization_version": snapshot.normalization_version,
            "matcher_version": snapshot.matcher_version,
            "candidate_generator_version": snapshot.candidate_generator_version,
            "topic_page_scorer_version": TOPIC_PAGE_SCORER_VERSION,
            "term_mining_parameters": asdict(params),
            "per_corpus_limit": int(per_corpus_limit),
        }
    )


def _load_capture_text(
    _db: Session,
    _url_id: int,
    _selection: ReplaySelection,
    raw: bytes,
) -> str | None:
    return _readable_text_from_artifact_bytes(raw)


def _readable_text_from_artifact_bytes(raw: bytes) -> str | None:
    text = decode_artifact_document(raw)
    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            payload = json.loads(stripped)
        except ValueError:
            payload = None
        if (
            isinstance(payload, dict)
            and payload.get("profile") == _USEFUL_ARTIFACT_PROFILE
        ):
            useful = payload.get("useful_text")
            return useful if isinstance(useful, str) and useful else None
    preview = readable_text_preview(text)
    return preview or None


def decode_artifact_document(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        match = from_bytes(raw).best()
        return (
            str(match) if match is not None else raw.decode("utf-8", errors="replace")
        )


def _existing_terms(db: Session) -> dict[str, TopicTermCandidate]:
    return {
        normalize_term_key(row.term): row for row in db.query(TopicTermCandidate).all()
    }


def _upsert_candidates(
    db: Session,
    report: MiningReport,
    terms: list[MinedTerm],
    *,
    run_id: str,
    contract_digest: str,
    snapshot: LexiconSnapshot,
    capture_window_digest: str,
    window_sample: tuple[str, ...],
) -> tuple[int, int]:
    existing = _existing_terms(db)
    current = {normalize_term_key(term.term): term for term in terms}
    outcomes = {
        normalize_term_key(outcome.term): outcome for outcome in report.outcomes
    }
    created = 0
    updated = 0
    keys = set(current)
    keys.update(
        key for key, row in existing.items() if row.status == TopicTermStatus.PENDING
    )
    for key in sorted(keys):
        outcome = outcomes.get(key)
        if outcome is None:
            continue
        term = current.get(key)
        row = existing.get(key)
        if row is not None and row.status in {
            TopicTermStatus.APPROVED,
            TopicTermStatus.REJECTED,
        }:
            continue
        stored_evidence = (
            row.evidence_json
            if row is not None and isinstance(row.evidence_json, dict)
            else {}
        )
        stored_runs = (
            stored_evidence.get("runs") or []
            if stored_evidence.get("profile") == _EVIDENCE_PROFILE
            else []
        )
        runs = [
            {field: item[field] for field in _RUN_FIELDS if field in item}
            for item in stored_runs
            if isinstance(item, dict)
        ]
        if any(item.get("run_id") == run_id for item in runs):
            continue
        previous_samples = [
            item.get("window_sample")
            for item in runs
            if item.get("contract_digest") == contract_digest
            and item.get("qualified")
            and item.get("independent")
            and item.get("window_sample")
        ]
        overlaps = [
            _sample_overlap(window_sample, sample) for sample in previous_samples
        ]
        max_overlap = max(overlaps, default=0.0)
        independent = not overlaps or max_overlap <= 0.8
        evidence = outcome.evidence
        run: dict[str, object] = {
            "run_id": run_id,
            "contract_digest": contract_digest,
            "lexicon_generation": snapshot.generation,
            "lexicon_snapshot_digest": snapshot.digest,
            "capture_window_digest": capture_window_digest,
            "window_sample": list(window_sample),
            "window_overlap": round(max_overlap, 4),
            "outcome_reason": outcome.reason,
            "qualified": outcome.qualified,
            "selected": outcome.selected,
            "independent": independent,
            "independence_basis": "low_overlap" if independent else "high_overlap",
        }
        if evidence is not None:
            run.update(_term_evidence_fields(evidence))
        fixed_fold_fallback = bool(
            overlaps
            and not independent
            and evidence is not None
            and evidence.fixed_fold_stable
            and outcome.qualified
        )
        run["fixed_fold_fallback"] = fixed_fold_fallback
        runs.append(run)
        runs = runs[-8:]
        qualified_runs = [
            item
            for item in runs
            if item.get("contract_digest") == contract_digest
            and item.get("qualified")
            and item.get("independent")
        ]
        scores = [float(item.get("log_odds_z", 0.0)) for item in qualified_runs[-2:]]
        log_odds_stable = (
            len(scores) == 2
            and min(scores) > 0.0
            and min(scores) >= max(scores) * 0.5
            and bool(run["qualified"])
            and bool(run["independent"])
        )
        latest = _latest_qualified_run(runs, contract_digest=contract_digest)
        latest_fields = latest or {}
        review_ready = log_odds_stable or fixed_fold_fallback
        evidence_payload: dict[str, object] = {
            "profile": _EVIDENCE_PROFILE,
            "contract_digest": contract_digest,
            "lexicon_generation": snapshot.generation,
            "lexicon_snapshot_digest": snapshot.digest,
            "kind": latest_fields.get("kind"),
            "log_odds_z": latest_fields.get("log_odds_z"),
            "positive_doc_freq": latest_fields.get("positive_doc_freq"),
            "background_doc_freq": latest_fields.get("background_doc_freq"),
            "positive_occurrences": latest_fields.get("positive_occurrences"),
            "background_occurrences": latest_fields.get("background_occurrences"),
            "positive_doc_rate": latest_fields.get("positive_doc_rate"),
            "background_doc_rate": latest_fields.get("background_doc_rate"),
            "document_rate_lift": latest_fields.get("document_rate_lift"),
            "boundary_entropy": latest_fields.get("boundary_entropy"),
            "internal_cohesion": latest_fields.get("internal_cohesion"),
            "qualified_fold_count": latest_fields.get("qualified_fold_count"),
            "eligible_fold_count": latest_fields.get("eligible_fold_count"),
            "runs": runs,
            "run_count": len(runs),
            "log_odds_stable": log_odds_stable,
            "fixed_fold_stable": bool(evidence and evidence.fixed_fold_stable),
            "fixed_fold_fallback": fixed_fold_fallback,
            "stability_basis": (
                "fixed_folds"
                if fixed_fold_fallback and not log_odds_stable
                else "independent_windows" if log_odds_stable else None
            ),
            "review_ready": review_ready,
        }
        if row is None:
            if term is None:
                continue
            row = TopicTermCandidate(term=term.term, is_approved=None)
            db.add(row)
            existing[key] = row
            created += 1
        else:
            updated += 1
        row.evidence_json = evidence_payload
    db.commit()
    return created, updated


def _term_evidence_fields(term: MinedTerm) -> dict[str, object]:
    return {
        "kind": term.kind,
        "log_odds_z": term.score,
        "positive_doc_freq": term.positive_doc_freq,
        "background_doc_freq": term.background_doc_freq,
        "positive_occurrences": term.positive_occurrences,
        "background_occurrences": term.background_occurrences,
        "positive_doc_rate": term.positive_doc_rate,
        "background_doc_rate": term.background_doc_rate,
        "document_rate_lift": term.document_rate_lift,
        "boundary_entropy": (
            None
            if term.boundary_entropy is None or term.boundary_entropy == float("inf")
            else term.boundary_entropy
        ),
        "internal_cohesion": (
            None
            if term.internal_cohesion is None or term.internal_cohesion == float("inf")
            else term.internal_cohesion
        ),
        "qualified_fold_count": term.qualified_fold_count,
        "eligible_fold_count": term.eligible_fold_count,
        "fixed_fold_stable": term.fixed_fold_stable,
    }


def _latest_qualified_run(
    runs: list[dict[str, object]],
    *,
    contract_digest: str,
) -> dict[str, object] | None:
    for item in reversed(runs):
        if (
            item.get("contract_digest") == contract_digest
            and item.get("qualified")
            and item.get("independent")
        ):
            return item
    return None


def _window_sample(
    input_ids: list[tuple[int, int]], *, limit: int = 32
) -> tuple[str, ...]:
    values = sorted(
        hashlib.sha256(f"{url_id}:{capture_id}".encode("ascii")).hexdigest()[:16]
        for url_id, capture_id in input_ids
    )
    return tuple(values[:limit])


def _sample_overlap(left: object, right: object) -> float:
    left_set = (
        {str(value) for value in left} if isinstance(left, (list, tuple)) else set()
    )
    right_set = (
        {str(value) for value in right} if isinstance(right, (list, tuple)) else set()
    )
    if not left_set and not right_set:
        return 1.0
    return len(left_set & right_set) / len(left_set | right_set)


def _profile_terms(profile: TopicProfile) -> set[str]:
    return {
        normalize_term_key(term)
        for term in (
            profile.canonical_name,
            *profile.aliases,
            *profile.transliterations,
            *profile.approved_terms,
            *profile.negative_terms,
        )
    }


def _digest(value: object) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = [
    "LexiconSnapshot",
    "mine_topic_terms_from_content",
]
