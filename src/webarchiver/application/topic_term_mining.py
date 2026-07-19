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
from typing import Callable

from sqlalchemy.orm import Session

from webarchiver.application.topic_review_payloads import normalize_term_key
from webarchiver.db.enums import TopicTermStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    FullDomain,
    GetCapture,
    GetUrl,
    TopicTermCandidate,
)
from webarchiver.extract.readable_text import readable_text_preview
from webarchiver.scoring.term_mining import MinedDocument, MinedTerm, TermMiningParameters, mine_terms
from webarchiver.scoring.topic_page_scorer import TOPIC_PAGE_SCORER_VERSION, score_topic_page
from webarchiver.scoring.topic_profile import TopicProfile, load_topic_profile
from webarchiver.settings import get_settings

_USEFUL_ARTIFACT_PROFILE = "webarchiver.site-ai-useful-artifact-v1"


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
    profile = load_topic_profile(get_settings())
    profile_digest = _topic_profile_digest(profile)
    per_corpus_limit = max(1, int(per_corpus_limit))
    documents: list[MinedDocument] = []
    scanned = {"positive": 0, "background": 0, "unreadable": 0}
    capture_rows = _capture_rows(db, limit=per_corpus_limit * 4)
    input_ids: list[tuple[int, int]] = []
    for url_row, host in capture_rows:
        text = loader(db, url_row.last_capture_id) if url_row.last_capture_id else None
        if not text:
            scanned["unreadable"] += 1
            continue
        page_score = score_topic_page(text, profile)
        bucket = (
            "positive"
            if page_score >= params.positive_threshold
            else "background"
            if page_score < params.background_threshold
            else None
        )
        if bucket is None or scanned[bucket] >= per_corpus_limit:
            continue
        scanned[bucket] += 1
        input_ids.append((int(url_row.id), int(url_row.last_capture_id)))
        documents.append(MinedDocument(text=text, host=host, topic_score=page_score))

    mined = mine_terms(documents, params)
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
            "positive_threshold": params.positive_threshold,
            "background_threshold": params.background_threshold,
        }
    )
    created, updated = _upsert_candidates(db, fresh, run_id=run_id, min_hosts=params.min_hosts)
    return {
        "profile": "content-term-mining-v1",
        "source": "post-fetch score_topic_page buckets over a deterministic capture window",
        "topic_profile_digest": profile_digest,
        "topic_page_scorer_version": TOPIC_PAGE_SCORER_VERSION,
        "capture_window_digest": input_digest,
        "run_id": run_id,
        "positive_documents": scanned["positive"],
        "background_documents": scanned["background"],
        "unreadable_documents": scanned["unreadable"],
        "mined_terms": len(mined),
        "new_candidates": created,
        "updated_pending_candidates": updated,
        "skipped_known_terms": len(mined) - len(fresh),
        "limitations": [
            "latest_capture_only",
            f"per_corpus_limit_{per_corpus_limit}",
            "candidates_require_human_approval",
        ],
    }


def _capture_rows(db: Session, *, limit: int):
    query = (
        db.query(GetUrl, ApexDomain.apex_hostname)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.last_capture_id.isnot(None))
    )
    return query.order_by(GetUrl.id.desc()).limit(limit).all()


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
    text = raw.decode("utf-8", errors="ignore")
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
    min_hosts: int,
) -> tuple[int, int]:
    existing = _existing_terms(db)
    created = 0
    updated = 0
    for term in terms:
        key = normalize_term_key(term.term)
        row = existing.get(key)
        if row is not None and row.status in {TopicTermStatus.APPROVED, TopicTermStatus.REJECTED}:
            continue
        evidence = dict(row.evidence_json or {}) if row is not None else {}
        runs = list(evidence.get("runs") or [])
        if any(isinstance(item, dict) and item.get("run_id") == run_id for item in runs):
            continue
        runs.append(
            {
                "run_id": run_id,
                "log_odds_z": term.score,
                "positive_doc_freq": term.positive_doc_freq,
                "background_doc_freq": term.background_doc_freq,
                "host_count": term.host_count,
            }
        )
        runs = runs[-8:]
        scores = [float(item.get("log_odds_z", 0.0)) for item in runs]
        log_odds_stable = (
            len(scores) >= 2
            and min(scores) > 0.0
            and min(scores) >= max(scores) * 0.5
        )
        evidence.update(
            {
                "profile": "content-term-mining-v1",
                "kind": term.kind,
                "log_odds_z": term.score,
                "positive_doc_freq": term.positive_doc_freq,
                "background_doc_freq": term.background_doc_freq,
                "host_count": term.host_count,
                "boundary_entropy": None if term.boundary_entropy == float("inf") else term.boundary_entropy,
                "runs": runs,
                "run_count": len(runs),
                "log_odds_stable": log_odds_stable,
                "review_ready": (
                    log_odds_stable
                    and max(int(item.get("host_count", 0)) for item in runs) >= min_hosts
                ),
            }
        )
        if row is None:
            row = TopicTermCandidate(term=term.term, status=TopicTermStatus.PENDING)
            db.add(row)
            existing[key] = row
            created += 1
        else:
            updated += 1
        row.evidence_json = evidence
    db.commit()
    return created, updated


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
