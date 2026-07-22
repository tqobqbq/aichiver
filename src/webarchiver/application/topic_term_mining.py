"""Offline content-level topic-term mining.

This module owns corpus construction and the review lifecycle.  The pure miner
never sees URL identity; this layer only uses URL/capture ids to identify a
readable artifact and to make a deterministic sampling window.  Exact content
duplicates are grouped before labels are merged, while SimHash is deliberately
reported as shadow evidence and never drops a document.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass

from charset_normalizer import from_bytes
from sqlalchemy.orm import Session

from webarchiver.application.topic_review_payloads import normalize_term_key
from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.models import (
    Artifact,
    GetCapture,
    GetUrl,
    TopicPageLabelRecord,
    TopicTermCandidate,
)
from webarchiver.extract.readable_text import readable_text_preview
from webarchiver.scoring.lexical import lexical_tokens, normalize_text
from webarchiver.scoring.term_mining import (
    MinedDocument,
    MinedTerm,
    MiningReport,
    TermMiningParameters,
    mine_term_report,
)
from webarchiver.scoring.topic_page_scorer import TOPIC_PAGE_SCORER_VERSION, score_topic_page
from webarchiver.scoring.topic_profile import TopicProfile, load_topic_profile, with_approved_terms
from webarchiver.scoring.topic_terms import any_term_matches
from webarchiver.settings import get_settings


_USEFUL_ARTIFACT_PROFILE = "webarchiver.site-ai-useful-artifact-v1"
_EVIDENCE_PROFILE = "content-term-mining-v4"
_LEXICAL_VERSION = "shared-lexical-v1"
_MATCHER_VERSION = "topic-matcher-v2"
_CANDIDATE_GENERATOR_VERSION = "contrastive-miner-v4"
_SIMHASH_PROFILE = "content-term-mining-simhash-shadow-v1"
_SIMHASH_DISTANCE = 3
_SIMHASH_BAND_BITS = 16
_SIMHASH_BANDS = 4
_SIMHASH_COMPARISON_CAP = 64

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


@dataclass(slots=True)
class _LoadedCapture:
    url_id: int
    capture_id: int
    text: str
    label: TopicPageLabel | None


def mine_topic_terms_from_content(
    db: Session,
    *,
    parameters: TermMiningParameters | None = None,
    per_corpus_limit: int = 2000,
    text_loader: Callable[[Session, int], str | None] | None = None,
) -> dict[str, object]:
    """Run one deterministic content-mining pass and upsert review candidates."""

    params = parameters or TermMiningParameters()
    loader = text_loader or _load_capture_text
    profile = _runtime_profile(db)
    snapshot = _lexicon_snapshot(profile)
    per_corpus_limit = max(1, int(per_corpus_limit))
    existing = _existing_terms(db)
    pending_terms = [
        row.term
        for row in existing.values()
        if row.status == TopicTermStatus.PENDING
    ]

    scanned: dict[str, int] = {
        "positive": 0,
        "background": 0,
        "unreadable": 0,
        "duplicate": 0,
        "human_strong": 0,
        "human_irrelevant": 0,
        "bootstrap_primary": 0,
        "label_conflict_groups": 0,
        "label_conflict_documents": 0,
        "grey_band": 0,
    }
    capture_rows = _capture_rows(db, limit=per_corpus_limit * 4)
    labels = _latest_page_labels(db, [int(row.id) for row in capture_rows])
    groups: dict[str, list[_LoadedCapture]] = defaultdict(list)
    for url_row in capture_rows:
        if not url_row.last_capture_id:
            scanned["unreadable"] += 1
            continue
        text = loader(db, int(url_row.last_capture_id))
        if not text:
            scanned["unreadable"] += 1
            continue
        digest = _content_digest(text)
        groups[digest].append(
            _LoadedCapture(
                url_id=int(url_row.id),
                capture_id=int(url_row.last_capture_id),
                text=text,
                label=labels.get(int(url_row.id)),
            )
        )

    documents: list[MinedDocument] = []
    input_ids: list[tuple[int, int]] = []
    corpus_manifest: list[tuple[str, str, str, int, int]] = []
    # ``_capture_rows`` is deterministic and recency-oriented.  Dict insertion
    # order preserves that rolling window while grouping all exact duplicates
    # before any label decides the group's corpus assignment.
    for digest, grouped_entries in groups.items():
        entries = sorted(grouped_entries, key=lambda item: (item.url_id, item.capture_id))
        scanned["duplicate"] += max(0, len(entries) - 1)
        labels_in_group = {entry.label for entry in entries if entry.label is not None}
        if len(labels_in_group) > 1:
            scanned["label_conflict_groups"] += 1
            scanned["label_conflict_documents"] += len(entries)
            continue
        representative = entries[0]
        page_score = score_topic_page(representative.text, profile)
        bucket, reason = _corpus_bucket(
            representative.text,
            page_score,
            next(iter(labels_in_group), None),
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
        input_ids.append((representative.url_id, representative.capture_id))
        corpus_manifest.append(
            (
                digest,
                bucket,
                reason,
                representative.url_id,
                representative.capture_id,
            )
        )
        documents.append(
            MinedDocument(
                text=representative.text,
                topic_score=(
                    params.positive_threshold
                    if bucket == "positive"
                    else params.background_threshold - 1
                ),
                document_key=digest,
            )
        )

    input_ids.sort()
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
    # Include content identity and corpus provenance in the run key.  A label
    # change can leave the URL/capture pair unchanged while moving a document
    # between positive/background, so IDs alone are not a semantic fingerprint.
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
        "source": "post-fetch score_topic_page buckets over exact-content grouped captures",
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
        "duplicate_documents": scanned["duplicate"],
        "human_strong_documents": scanned["human_strong"],
        "human_irrelevant_documents": scanned["human_irrelevant"],
        "bootstrap_primary_documents": scanned["bootstrap_primary"],
        "label_conflict_groups": scanned["label_conflict_groups"],
        "label_conflict_documents": scanned["label_conflict_documents"],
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
        "simhash_shadow": _simhash_shadow([document.text for document in documents]),
        "limitations": [
            "latest_capture_only",
            f"per_corpus_limit_{per_corpus_limit}",
            "exact_content_duplicates_vote_once",
            "conflicting_human_labels_enter_grey_band",
            "simhash_is_shadow_only",
            "weak_pages_stay_in_the_grey_band",
            "candidates_require_human_approval",
        ],
    }
    return result


def _capture_rows(db: Session, *, limit: int):
    labeled_ids: list[int] = []
    seen_labeled_ids: set[int] = set()
    for (url_id,) in (
        db.query(TopicPageLabelRecord.url_id)
        .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
        .limit(limit)
        .all()
    ):
        value = int(url_id)
        if value not in seen_labeled_ids:
            labeled_ids.append(value)
            seen_labeled_ids.add(value)

    labeled_rows = []
    if labeled_ids:
        by_id = {
            int(row.id): row
            for row in db.query(GetUrl)
            .filter(
                GetUrl.id.in_(labeled_ids),
                GetUrl.is_deleted.is_(False),
                GetUrl.last_capture_id.isnot(None),
            )
            .all()
        }
        labeled_rows = [by_id[url_id] for url_id in labeled_ids if url_id in by_id]

    recent_rows = (
        db.query(GetUrl)
        .filter(
            GetUrl.is_deleted.is_(False),
            GetUrl.last_capture_id.isnot(None),
        )
        .order_by(GetUrl.id.desc())
        .limit(limit)
        .all()
    )
    seen = {int(row.id) for row in labeled_rows}
    return [*labeled_rows, *(row for row in recent_rows if int(row.id) not in seen)]


def _latest_page_labels(
    db: Session,
    url_ids: list[int],
) -> dict[int, TopicPageLabel]:
    if not url_ids:
        return {}
    rows = (
        db.query(TopicPageLabelRecord)
        .filter(TopicPageLabelRecord.url_id.in_(url_ids))
        .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
        .all()
    )
    latest: dict[int, TopicPageLabel] = {}
    for row in rows:
        latest.setdefault(int(row.url_id), row.label)
    return latest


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
    if (
        page_score >= max(
            params.bootstrap_positive_threshold,
            params.background_threshold + 1,
        )
        and any_term_matches(text, primary_terms)
    ):
        return "positive", "bootstrap_primary"
    if page_score < params.background_threshold:
        return "background", "rule_background"
    return None, "grey_band"


def _runtime_profile(db: Session) -> TopicProfile:
    profile = load_topic_profile(get_settings())
    approved = (
        db.query(TopicTermCandidate)
        .filter(TopicTermCandidate.status == TopicTermStatus.APPROVED)
        .all()
    )
    return with_approved_terms(profile, (row.term for row in approved))


def _lexicon_snapshot(profile: TopicProfile) -> LexiconSnapshot:
    approved = tuple(
        sorted(
            {
                normalize_term_key(term)
                for term in profile.approved_terms
                if normalize_term_key(term)
            }
        )
    )
    payload = {
        "canonical_name": normalize_text(profile.canonical_name),
        "aliases": tuple(sorted(normalize_text(term) for term in profile.aliases)),
        "transliterations": tuple(
            sorted(normalize_text(term) for term in profile.transliterations)
        ),
        "negative_terms": tuple(sorted(normalize_text(term) for term in profile.negative_terms)),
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


def _load_capture_text(db: Session, capture_id: int) -> str | None:
    capture = db.query(GetCapture).filter(GetCapture.id == capture_id).one_or_none()
    if capture is None or capture.artifact_id is None:
        return None
    artifact = db.query(Artifact).filter(Artifact.id == capture.artifact_id).one_or_none()
    if artifact is None:
        return None
    from webarchiver.storage.factory import build_artifact_storage

    try:
        raw = build_artifact_storage().get_bytes(artifact.storage_path)
    except Exception:
        return None
    return _readable_text_from_artifact_bytes(raw)


def _readable_text_from_artifact_bytes(raw: bytes) -> str | None:
    text = _decode_artifact_bytes(raw)
    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            payload = json.loads(stripped)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("profile") == _USEFUL_ARTIFACT_PROFILE:
            useful = payload.get("useful_text")
            return useful if isinstance(useful, str) and useful else None
    preview = readable_text_preview(text)
    return preview or None


def _decode_artifact_bytes(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        match = from_bytes(raw).best()
        return str(match) if match is not None else raw.decode("utf-8", errors="replace")


def _content_digest(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def _existing_terms(db: Session) -> dict[str, TopicTermCandidate]:
    return {
        normalize_term_key(row.term): row
        for row in db.query(TopicTermCandidate).all()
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
        normalize_term_key(outcome.term): outcome
        for outcome in report.outcomes
    }
    created = 0
    updated = 0
    keys = set(current)
    keys.update(
        key
        for key, row in existing.items()
        if row.status == TopicTermStatus.PENDING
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
            _sample_overlap(window_sample, sample)
            for sample in previous_samples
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
            run["fixed_fold_stable"] = evidence.fixed_fold_stable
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
        scores = [
            float(item.get("log_odds_z", 0.0))
            for item in qualified_runs[-2:]
        ]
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
                else "independent_windows"
                if log_odds_stable
                else None
            ),
            "review_ready": review_ready,
        }
        if row is None:
            if term is None:
                continue
            row = TopicTermCandidate(term=term.term, status=TopicTermStatus.PENDING)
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


def _window_sample(input_ids: list[tuple[int, int]], *, limit: int = 32) -> tuple[str, ...]:
    values = sorted(
        hashlib.sha256(f"{url_id}:{capture_id}".encode("ascii")).hexdigest()[:16]
        for url_id, capture_id in input_ids
    )
    return tuple(values[:limit])


def _sample_overlap(left: object, right: object) -> float:
    left_set = {str(value) for value in left} if isinstance(left, (list, tuple)) else set()
    right_set = {str(value) for value in right} if isinstance(right, (list, tuple)) else set()
    if not left_set and not right_set:
        return 1.0
    return len(left_set & right_set) / max(1, len(left_set | right_set))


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


def _simhash_shadow(texts: list[str]) -> dict[str, object]:
    signatures = [_simhash64(text) for text in texts]
    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    pairs: set[tuple[int, int]] = set()
    near_documents: set[int] = set()
    truncated = 0
    mask = (1 << _SIMHASH_BAND_BITS) - 1
    for index, signature in enumerate(signatures):
        candidates: set[int] = set()
        for band in range(_SIMHASH_BANDS):
            value = (signature >> (band * _SIMHASH_BAND_BITS)) & mask
            candidates.update(buckets[(band, value)])
        candidate_list = sorted(candidates)
        if len(candidate_list) > _SIMHASH_COMPARISON_CAP:
            truncated += len(candidate_list) - _SIMHASH_COMPARISON_CAP
            candidate_list = candidate_list[:_SIMHASH_COMPARISON_CAP]
        for previous in candidate_list:
            if (signatures[previous] ^ signature).bit_count() <= _SIMHASH_DISTANCE:
                pairs.add((previous, index))
                near_documents.update((previous, index))
        for band in range(_SIMHASH_BANDS):
            value = (signature >> (band * _SIMHASH_BAND_BITS)) & mask
            buckets[(band, value)].append(index)
    return {
        "profile": _SIMHASH_PROFILE,
        "action": "shadow_only",
        "algorithm": "simhash64-token-frequency",
        "documents": len(texts),
        "near_duplicate_pairs": len(pairs),
        "near_duplicate_documents": len(near_documents),
        "hamming_distance": _SIMHASH_DISTANCE,
        "bands": _SIMHASH_BANDS,
        "comparison_cap": _SIMHASH_COMPARISON_CAP,
        "truncated_comparisons": truncated,
    }


def _simhash64(text: str) -> int:
    tokens = lexical_tokens(text)
    if not tokens:
        return 0
    weights = defaultdict(int)
    for token in tokens:
        weights[token] += 1
    vector = [0] * 64
    for token, weight in weights.items():
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        value = int.from_bytes(digest[:8], "big")
        for bit in range(64):
            vector[bit] += weight if value & (1 << bit) else -weight
    fingerprint = 0
    for bit, value in enumerate(vector):
        if value >= 0:
            fingerprint |= 1 << bit
    return fingerprint


__all__ = [
    "LexiconSnapshot",
    "mine_topic_terms_from_content",
]
