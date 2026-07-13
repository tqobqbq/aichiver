"""Offline content-level term mining job (graft P5+B).

Bridges the pure miner in scoring.term_mining to the existing lexicon gate:
positive/background corpora are bucketed by the get_urls topic_score written
at page scoring time, the readable text is loaded from each URL's latest
capture artifact, and surviving terms are upserted into topic_term_candidates
as PENDING — the human review → APPROVED → runtime-profile merge path is
unchanged, so mined vocabulary can never self-approve into the scorer.

Crawl-path cost is zero: this runs only via the mine-topic-terms-content CLI.
"""

from __future__ import annotations

import json
from typing import Callable

from sqlalchemy.orm import Session

from webarchiver.application.topic_review_payloads import normalize_term_key
from webarchiver.db.enums import TopicTermStatus
from webarchiver.db.models import ApexDomain, Artifact, FullDomain, GetCapture, GetUrl, TopicTermCandidate
from webarchiver.extract.readable_text import readable_text_preview
from webarchiver.scoring.term_mining import MinedDocument, MinedTerm, TermMiningParameters, mine_terms
from webarchiver.scoring.topic_profile import load_topic_profile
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
    documents: list[MinedDocument] = []
    scanned = {"positive": 0, "background": 0, "unreadable": 0}
    for bucket, rows in (
        ("positive", _corpus_rows(db, minimum=params.positive_threshold, maximum=None, limit=per_corpus_limit)),
        ("background", _corpus_rows(db, minimum=None, maximum=params.background_threshold, limit=per_corpus_limit)),
    ):
        for url_row, host in rows:
            text = loader(db, url_row.last_capture_id) if url_row.last_capture_id else None
            if not text:
                scanned["unreadable"] += 1
                continue
            scanned[bucket] += 1
            documents.append(MinedDocument(text=text, host=host, topic_score=int(url_row.topic_score or 0)))

    mined = mine_terms(documents, params)
    known = _known_terms(db)
    fresh = [term for term in mined if normalize_term_key(term.term) not in known]
    upserted = _upsert_candidates(db, fresh)
    return {
        "profile": "content-term-mining-v1",
        "source": "get_urls.topic_score buckets over latest capture readable text",
        "positive_documents": scanned["positive"],
        "background_documents": scanned["background"],
        "unreadable_documents": scanned["unreadable"],
        "mined_terms": len(mined),
        "new_candidates": upserted,
        "skipped_known_terms": len(mined) - len(fresh),
        "limitations": [
            "latest_capture_only",
            f"per_corpus_limit_{per_corpus_limit}",
            "candidates_require_human_approval",
        ],
    }


def _corpus_rows(db: Session, *, minimum: int | None, maximum: int | None, limit: int):
    query = (
        db.query(GetUrl, ApexDomain.apex_hostname)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.last_capture_id.isnot(None))
    )
    if minimum is not None:
        query = query.filter(GetUrl.topic_score >= minimum)
    if maximum is not None:
        query = query.filter(GetUrl.topic_score < maximum)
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


def _known_terms(db: Session) -> set[str]:
    known = {normalize_term_key(row.term) for row in db.query(TopicTermCandidate.term).all()}
    try:
        profile = load_topic_profile(get_settings())
    except Exception:
        return known
    for term in (profile.canonical_name, *profile.aliases, *profile.transliterations, *profile.approved_terms, *profile.negative_terms):
        known.add(normalize_term_key(term))
    return known


def _upsert_candidates(db: Session, terms: list[MinedTerm]) -> int:
    for term in terms:
        db.add(
            TopicTermCandidate(
                term=term.term,
                status=TopicTermStatus.PENDING,
                evidence_json={
                    "profile": "content-term-mining-v1",
                    "kind": term.kind,
                    "log_odds_z": term.score,
                    "positive_doc_freq": term.positive_doc_freq,
                    "background_doc_freq": term.background_doc_freq,
                    "host_count": term.host_count,
                    "boundary_entropy": None if term.boundary_entropy == float("inf") else term.boundary_entropy,
                },
            )
        )
    db.commit()
    return len(terms)


__all__ = ["mine_topic_terms_from_content"]
