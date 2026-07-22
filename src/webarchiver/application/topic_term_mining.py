"""Offline content-level term mining job (graft P5+B).

Bridges the pure miner in scoring.term_mining to the existing lexicon gate:
the readable text is loaded from a deterministic latest-capture window,
scored after fetch, and surviving terms are upserted into
topic_term_candidates as PENDING. The human review → APPROVED → runtime-profile
merge path remains authoritative, so mined vocabulary cannot self-approve.

Crawl-path cost is zero: this runs only via the mine-topic-terms-content CLI.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Callable
from dataclasses import asdict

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
from webarchiver.scoring.term_mining import MinedDocument, MinedTerm, TermMiningParameters, mine_terms
from webarchiver.scoring.topic_page_scorer import TOPIC_PAGE_SCORER_VERSION, score_topic_page
from webarchiver.scoring.topic_profile import TopicProfile, load_topic_profile, with_approved_terms
from webarchiver.scoring.topic_terms import any_term_matches
from webarchiver.settings import get_settings

_USEFUL_ARTIFACT_PROFILE = "webarchiver.site-ai-useful-artifact-v1"
_EVIDENCE_PROFILE = "content-term-mining-v3"
_RUN_FIELDS = (
    "run_id",
    "capture_window_digest",
    "window_sample",
    "qualified",
    "independent",
    "kind",
    "boundary_entropy",
    "log_odds_z",
    "positive_doc_freq",
    "background_doc_freq",
    "positive_occurrences",
    "background_occurrences",
    "positive_doc_rate",
    "background_doc_rate",
    "document_rate_lift",
)


def mine_topic_terms_from_content(
    db: Session,
    *,
    parameters: TermMiningParameters | None = None,
    per_corpus_limit: int = 2000,
    text_loader: Callable[[Session, int], str | None] | None = None,
) -> dict[str, object]:
    """Run one offline mining pass and upsert candidates; returns evidence."""
    params = parameters or TermMiningParameters()
    loader = text_loader or _load_capture_text
    profile = _runtime_profile(db)
    profile_digest = _topic_profile_digest(profile)
    per_corpus_limit = max(1, int(per_corpus_limit))
    documents: list[MinedDocument] = []
    scanned = {
        "positive": 0,
        "background": 0,
        "unreadable": 0,
        "duplicate": 0,
        "human_strong": 0,
        "human_irrelevant": 0,
        "bootstrap_primary": 0,
    }
    capture_rows = _capture_rows(db, limit=per_corpus_limit * 4)
    labels = _latest_page_labels(db, [int(row.id) for row in capture_rows])
    input_ids: list[tuple[int, int]] = []
    seen_content: set[str] = set()
    for url_row in capture_rows:
        text = loader(db, url_row.last_capture_id) if url_row.last_capture_id else None
        if not text:
            scanned["unreadable"] += 1
            continue
        content_key = _content_digest(text)
        if content_key in seen_content:
            scanned["duplicate"] += 1
            continue
        seen_content.add(content_key)
        page_score = score_topic_page(text, profile)
        label = labels.get(int(url_row.id))
        bucket, reason = _corpus_bucket(text, page_score, label, profile, params)
        if bucket is None or scanned[bucket] >= per_corpus_limit:
            continue
        if reason == "human_strong":
            scanned["human_strong"] += 1
        elif reason == "human_irrelevant":
            scanned["human_irrelevant"] += 1
        elif reason == "bootstrap_primary":
            scanned["bootstrap_primary"] += 1
        scanned[bucket] += 1
        input_ids.append((int(url_row.id), int(url_row.last_capture_id)))
        # The pure miner only sees corpus membership. Human strong labels and
        # the explicit bootstrap path are therefore mapped onto its positive
        # side even when the old lexical score itself is below 70.
        effective_score = (
            params.positive_threshold
            if bucket == "positive"
            else params.background_threshold - 1
        )
        documents.append(MinedDocument(text=text, topic_score=effective_score))

    corpus_ready = (
        scanned["positive"] > 0
        and scanned["background"] >= params.min_background_documents
    )
    mined = mine_terms(documents, params) if corpus_ready else []
    profile_terms = _profile_terms(profile)
    existing = _existing_terms(db)
    blocked = {
        key
        for key, row in existing.items()
        if row.status in {TopicTermStatus.APPROVED, TopicTermStatus.REJECTED}
    }
    fresh = [term for term in mined if normalize_term_key(term.term) not in blocked | profile_terms]
    input_digest = _digest(input_ids)
    run_id = _digest(
        {
            "profile_digest": profile_digest,
            "input_digest": input_digest,
            "scorer_version": TOPIC_PAGE_SCORER_VERSION,
            "parameters": asdict(params),
        }
    )
    window_sample = _window_sample(input_ids)
    created, updated = (
        _upsert_candidates(
            db,
            fresh,
            run_id=run_id,
            capture_window_digest=input_digest,
            window_sample=window_sample,
        )
        if corpus_ready
        else (0, 0)
    )
    return {
        "profile": _EVIDENCE_PROFILE,
        "source": "post-fetch score_topic_page buckets over a deterministic capture window",
        "topic_profile_digest": profile_digest,
        "topic_page_scorer_version": TOPIC_PAGE_SCORER_VERSION,
        "capture_window_digest": input_digest,
        "run_id": run_id,
        "positive_documents": scanned["positive"],
        "background_documents": scanned["background"],
        "unreadable_documents": scanned["unreadable"],
        "duplicate_documents": scanned["duplicate"],
        "human_strong_documents": scanned["human_strong"],
        "human_irrelevant_documents": scanned["human_irrelevant"],
        "bootstrap_primary_documents": scanned["bootstrap_primary"],
        "corpus_ready": corpus_ready,
        "mined_terms": len(mined),
        "new_candidates": created,
        "updated_pending_candidates": updated,
        "skipped_known_terms": len(mined) - len(fresh),
        "limitations": [
            "latest_capture_only",
            f"per_corpus_limit_{per_corpus_limit}",
            "exact_content_duplicates_vote_once",
            "weak_pages_stay_in_the_grey_band",
            "candidates_require_human_approval",
        ],
    }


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

    recent_rows = db.query(GetUrl).filter(
        GetUrl.is_deleted.is_(False),
        GetUrl.last_capture_id.isnot(None),
    ).order_by(GetUrl.id.desc()).limit(limit).all()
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
    normalized = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _existing_terms(db: Session) -> dict[str, TopicTermCandidate]:
    return {
        normalize_term_key(row.term): row
        for row in db.query(TopicTermCandidate).all()
    }


def _upsert_candidates(
    db: Session,
    terms: list[MinedTerm],
    *,
    run_id: str,
    capture_window_digest: str,
    window_sample: tuple[str, ...],
) -> tuple[int, int]:
    existing = _existing_terms(db)
    current = {normalize_term_key(term.term): term for term in terms}
    created = 0
    updated = 0
    keys = set(current)
    keys.update(
        key
        for key, row in existing.items()
        if row.status == TopicTermStatus.PENDING
    )
    for key in sorted(keys):
        term = current.get(key)
        row = existing.get(key)
        if row is not None and row.status in {TopicTermStatus.APPROVED, TopicTermStatus.REJECTED}:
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
        previous_independent = [
            item.get("window_sample")
            for item in runs
            if item.get("qualified") and item.get("independent") and item.get("window_sample")
        ]
        independent = not previous_independent or all(
            _sample_overlap(window_sample, sample) <= 0.8
            for sample in previous_independent
        )
        run: dict[str, object] = {
            "run_id": run_id,
            "capture_window_digest": capture_window_digest,
            "window_sample": list(window_sample),
            "qualified": term is not None,
            "independent": independent,
        }
        if term is not None:
            run.update(
                {
                    "log_odds_z": term.score,
                    "positive_doc_freq": term.positive_doc_freq,
                    "background_doc_freq": term.background_doc_freq,
                    "positive_occurrences": term.positive_occurrences,
                    "background_occurrences": term.background_occurrences,
                    "positive_doc_rate": term.positive_doc_rate,
                    "background_doc_rate": term.background_doc_rate,
                    "document_rate_lift": term.document_rate_lift,
                    "kind": term.kind,
                    "boundary_entropy": (
                        None if term.boundary_entropy == float("inf") else term.boundary_entropy
                    ),
                }
            )
        runs.append(run)
        runs = runs[-8:]
        qualified_runs = [
            item
            for item in runs
            if item.get("qualified") and item.get("independent")
        ]
        scores = [float(item.get("log_odds_z", 0.0)) for item in qualified_runs[-2:]]
        log_odds_stable = (
            len(scores) == 2
            and min(scores) > 0.0
            and min(scores) >= max(scores) * 0.5
            and bool(run["qualified"])
            and bool(run["independent"])
        )
        latest = _latest_qualified_run(runs)
        evidence = {
            "profile": _EVIDENCE_PROFILE,
            "kind": latest.get("kind") if latest else None,
            "log_odds_z": latest.get("log_odds_z") if latest else None,
            "positive_doc_freq": latest.get("positive_doc_freq") if latest else None,
            "background_doc_freq": latest.get("background_doc_freq") if latest else None,
            "positive_occurrences": latest.get("positive_occurrences") if latest else None,
            "background_occurrences": latest.get("background_occurrences") if latest else None,
            "positive_doc_rate": latest.get("positive_doc_rate") if latest else None,
            "background_doc_rate": latest.get("background_doc_rate") if latest else None,
            "document_rate_lift": latest.get("document_rate_lift") if latest else None,
            "boundary_entropy": latest.get("boundary_entropy") if latest else None,
            "runs": runs,
            "run_count": len(runs),
            "log_odds_stable": log_odds_stable,
            "review_ready": log_odds_stable,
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
        row.evidence_json = evidence
    db.commit()
    return created, updated


def _latest_qualified_run(runs: list[dict[str, object]]) -> dict[str, object] | None:
    for item in reversed(runs):
        if item.get("qualified"):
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


def _topic_profile_digest(profile: TopicProfile) -> str:
    return _digest(
        {
            "canonical_name": profile.canonical_name,
            "aliases": profile.aliases,
            "transliterations": profile.transliterations,
            "negative_terms": profile.negative_terms,
            "approved_terms": profile.approved_terms,
        }
    )


def _digest(value: object) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = ["mine_topic_terms_from_content"]
