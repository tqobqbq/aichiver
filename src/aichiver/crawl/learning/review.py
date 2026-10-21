from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from typing import Protocol

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased
from site_package_sdk import FeatureVector

from aichiver.crawl.learning.label_authority import page_label_target
from aichiver.crawl.learning.authoritative_labels import authoritative_page_labels_query
from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.crawl.learning.providers import (
    PageLabelDecision,
    PageLabelProvider,
    PageLabelRequest,
    ProviderDecisionError,
    validate_page_label_decision,
)
from aichiver.crawl.learning.review_payloads import (
    is_reviewable_url,
    serialize_review_candidate,
)
from aichiver.archive.persistence import (
    latest_get_capture_id,
    lock_get_url_state_and_latest_capture,
)
from aichiver.capture_identity import unpack_capture_id
from aichiver.db.enums import PageDiscoveryLabel, PageLabelSource, TopicPageLabel
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
)
from aichiver.extract.document_text import decode_artifact_document, looks_like_challenge
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import (
    PageFeatureExtraction,
    extract_vocabulary_page_features,
)
from aichiver.learning.model.families import FamilyPrediction
from aichiver.fixed_point import normalize_one_hop_score
from aichiver.link_value import scheduling_value
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay import capture_lookup
from aichiver.archive.replay.capture_lookup import ReplayGraphError, ReplayStorageError
from aichiver.http_content_encoding import ContentDecodingError
from aichiver.time import unix_seconds
from aichiver.url_identity import reconstruct_persisted_url


_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PageEvidence:
    capture_id: int
    features: PageFeatureExtraction


class PageReviewPredictor(Protocol):
    """Read-only page-head facade; it must never own checkpoint writes."""

    def review_page_prediction(
        self,
        features: FeatureVector,
    ) -> FamilyPrediction | None: ...


class PageEvidenceUnavailable(RuntimeError):
    pass


class TopicReviewService:
    def __init__(self, *, storage: LocalArtifactStorage) -> None:
        self._storage = storage
        self._online_label: Callable[[int, PageFeatureExtraction, PageLabelDecision], None] | None = None

    def bind_online_label(
        self, callback: Callable[[int, PageFeatureExtraction, PageLabelDecision], None],
    ) -> None:
        self._online_label = callback

    def review_queue(
        self,
        db: Session,
        *,
        vocabulary: KeywordMatcherSnapshot | None,
        limit: int = 25,
        after: tuple[int, int, int, int] | None = None,
        predictor: PageReviewPredictor | None = None,
        unlabeled_only: bool = False,
    ) -> dict[str, object]:
        page, next_cursor = self._review_page(
            db, limit=limit, after=after, unlabeled_only=unlabeled_only,
        )
        return {
            "items": [
                self._serialize_review_item(
                    db, row=row, vocabulary=vocabulary, predictor=predictor,
                )
                for row in page
            ],
            "has_more": next_cursor is not None,
            "next_cursor": next_cursor,
        }

    def _review_page(
        self,
        db: Session,
        *,
        limit: int,
        after: tuple[int, int, int, int] | None,
        unlabeled_only: bool,
    ):
        query = self._review_subject_query(db)
        if unlabeled_only:
            query = query.outerjoin(
                TopicPageLabelRecord,
                TopicPageLabelRecord.url_id == GetUrl.id,
            ).filter(TopicPageLabelRecord.id.is_(None))
        else:
            human_label = aliased(TopicPageLabelRecord)
            query = query.outerjoin(
                human_label,
                sa.and_(
                    human_label.url_id == GetUrl.id,
                    human_label.source == PageLabelSource.HUMAN,
                ),
            ).filter(human_label.id.is_(None))
        query = query.filter(
            GetUrlState.suppression_reason.is_(None),
            GetUrlState.learning_capture_id.is_not(None),
        )
        if after is not None:
            topic_score, uncertainty, priority, url_id = after
            query = query.filter(
                sa.or_(
                    GetUrlState.topic_score < topic_score,
                    sa.and_(
                        GetUrlState.topic_score == topic_score,
                        GetUrlState.uncertainty < uncertainty,
                    ),
                    sa.and_(
                        GetUrlState.topic_score == topic_score,
                        GetUrlState.uncertainty == uncertainty,
                        GetUrlState.score < priority,
                    ),
                    sa.and_(
                        GetUrlState.topic_score == topic_score,
                        GetUrlState.uncertainty == uncertainty,
                        GetUrlState.score == priority,
                        GetUrl.id > url_id,
                    ),
                )
            )
        rows = (
            query.order_by(
                GetUrlState.topic_score.desc(),
                GetUrlState.uncertainty.desc(),
                GetUrlState.score.desc(),
                GetUrl.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        page = rows[:limit]
        next_cursor = None
        if len(rows) > limit and page:
            last_url, last_state = page[-1][:2]
            next_cursor = {
                "topic_score": int(last_state.topic_score),
                "uncertainty": int(last_state.uncertainty),
                "priority": int(last_state.score),
                "url_id": int(last_url.id),
            }
        return [row for row in page if is_reviewable_url(row[1])], next_cursor

    def review_item(
        self,
        db: Session,
        *,
        url_id: int,
        vocabulary: KeywordMatcherSnapshot | None,
        predictor: PageReviewPredictor | None = None,
    ) -> dict[str, object]:
        """Return a fresh review snapshot for an exact persisted URL.

        Current-label lookup uses the same fresh evidence and capture CAS as
        queue labeling when replacing a previous judgment.
        """

        row = (
            self._review_subject_query(db)
            .filter(GetUrl.id == url_id)
            .one_or_none()
        )
        if row is None:
            raise LookupError("Topic review URL not found.")
        return self._serialize_review_item(
            db,
            row=row,
            vocabulary=vocabulary,
            predictor=predictor,
        )

    def page_features(
        self,
        db: Session,
        *,
        url_id: int,
        vocabulary: KeywordMatcherSnapshot | None,
    ) -> PageFeatureExtraction:
        state = (
            db.query(GetUrlState)
            .filter(GetUrlState.url_id == url_id)
            .one_or_none()
        )
        if state is None:
            raise LookupError("Topic review URL not found.")
        evidence = self.page_evidence(db, url_id=url_id, vocabulary=vocabulary)
        if evidence is None:
            raise PageEvidenceUnavailable(
                "page has no complete current GET capture evidence"
            )
        return evidence.features

    def label_pages_with_provider(
        self,
        db: Session,
        *,
        provider: PageLabelProvider,
        vocabulary: KeywordMatcherSnapshot | None,
        limit: int,
        after: tuple[int, int, int, int] | None = None,
    ) -> dict[str, object]:
        """Run a bounded LLM batch through the exact human write path."""

        page, next_cursor = self._review_page(
            db,
            limit=limit,
            after=after,
            unlabeled_only=True,
        )
        results: list[dict[str, object]] = []
        pending = []
        for url, _state, _domain, _apex in page:
            url_id = int(url.id)
            evidence = self.page_evidence(db, url_id=url_id, vocabulary=vocabulary)
            if evidence is None or not evidence.features.vector.has_sufficient_label_evidence:
                results.append(
                    {
                        "url_id": url_id,
                        "label": None,
                        "persisted": False,
                        "label_id": None,
                        "outcome": "skipped_no_evidence",
                    }
                )
                continue
            pending.append((len(results), url_id, evidence))
            results.append({})
        if pending:
            # Only immutable evidence crosses threads. The provider shares its
            # live limit with automatic labels; this Session stays on its caller.
            with ThreadPoolExecutor(max_workers=len(pending), thread_name_prefix="manual-page-label") as pool:
                calls = {}
                next_index = 0
                try:
                    while next_index < len(pending) or calls:
                        concurrency = getattr(provider, "concurrency_limit", lambda: 5)()
                        while next_index < len(pending) and len(calls) < concurrency:
                            item = pending[next_index]
                            next_index += 1
                            _, url_id, evidence = item
                            call = pool.submit(provider.label, PageLabelRequest(
                                url_id, evidence.features, capture_id=evidence.capture_id,
                            ))
                            calls[call] = item
                        completed, _ = wait(calls, timeout=0.1, return_when=FIRST_COMPLETED)
                        for call in completed:
                            index, url_id, evidence = calls.pop(call)
                            decision = call.result()
                            if decision.provenance.source is not PageLabelSource.LLM:
                                raise ProviderDecisionError("LLM batch provider returned non-LLM provenance")
                            row = self.record_page_label(
                                db, url_id=url_id, decision=decision, features=evidence.features,
                                expected_capture_id=evidence.capture_id,
                            )
                            results[index] = {
                                "url_id": url_id, "label": decision.label.value,
                                "discovery": decision.discovery.value,
                                "persisted": row is not None,
                                "label_id": None if row is None else int(row.id),
                                "outcome": "persisted" if row is not None else "abstained",
                            }
                finally:
                    for call in calls:
                        call.cancel()
        return {
            "requested_limit": limit,
            "processed_count": len(results),
            "persisted_count": sum(
                int(item["persisted"] is True) for item in results
            ),
            "abstained_count": sum(
                int(item["outcome"] == "abstained") for item in results
            ),
            "skipped_no_evidence_count": sum(
                int(item["outcome"] == "skipped_no_evidence")
                for item in results
            ),
            "items": results,
            "has_more": next_cursor is not None,
            "next_cursor": next_cursor,
        }

    def list_term_candidates(
        self, *, matcher: TopicKeywordMatcherRuntime, limit: int = 50,
    ) -> list[dict[str, object]]:
        return matcher.candidates(limit=limit)

    def record_term_candidate_decision(
        self, *, term: str, decision: str, matcher: TopicKeywordMatcherRuntime,
    ) -> dict[str, object]:
        return matcher.review(term, decision)

    def record_page_label(
        self,
        db: Session,
        *,
        url_id: int,
        decision: PageLabelDecision,
        features: PageFeatureExtraction,
        expected_capture_id: int,
        notify_learning: bool = True,
    ) -> TopicPageLabelRecord | None:
        """Replace the current label, then consume transient online evidence."""

        validate_page_label_decision(
            PageLabelRequest(
                url_id=url_id,
                features=features,
            ),
            decision,
        )
        if not decision.should_persist:
            return None
        capture_id = unpack_capture_id(expected_capture_id).capture_id
        provenance = decision.provenance
        try:
            state, current_capture_id = lock_get_url_state_and_latest_capture(db, url_id)
            if current_capture_id != capture_id:
                raise PageEvidenceUnavailable(
                    "page evidence changed after review; reload before labeling"
                )
            row = self._authoritative_page_label(db, url_id=url_id)
            if row is None:
                row = TopicPageLabelRecord(url_id=url_id)
                db.add(row)
            row.label = decision.persistent_label
            row.discovery = decision.discovery
            row.capture_id = capture_id
            row.confidence = decision.confidence
            row.source = provenance.source
            row.provider = provenance.provider
            row.model = provenance.model
            row.prompt_version = provenance.prompt_version
            row.reason_codes_json = list(decision.reason_codes)
            row.created_at = datetime.now(UTC)
            db.flush()
            self._apply_authoritative_page_label(state, row)
            eligible = state.learning_capture_id == current_capture_id
            db.commit()
        except Exception:
            db.rollback()
            raise
        if notify_learning and eligible and self._online_label is not None:
            try:
                self._online_label(url_id, features, decision)
            except Exception:
                _LOG.exception("Online learning failed after the page label committed", extra={"url_id": url_id})
        return row

    def current_page_label(
        self,
        db: Session,
        *,
        url_id: int,
    ) -> dict[str, object]:
        identity = (
            db.query(GetUrl, FullDomain, ApexDomain)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(GetUrl.id == url_id)
            .one_or_none()
        )
        if identity is None:
            raise LookupError("Topic review URL not found.")
        url, full_domain, apex = identity
        current = self._authoritative_page_label(db, url_id=url_id)
        payload = None if current is None else self._page_label(current)
        return {
            "subject": {"url_id": url.id, "url": _original_url(url, full_domain, apex)},
            "label": payload,
        }

    @staticmethod
    def _review_subject_query(db: Session):
        return (
            db.query(GetUrl, GetUrlState, FullDomain, ApexDomain)
            .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        )

    def _serialize_review_item(
        self,
        db: Session,
        *,
        row: tuple[GetUrl, GetUrlState, FullDomain, ApexDomain],
        vocabulary: KeywordMatcherSnapshot | None,
        predictor: PageReviewPredictor | None,
    ) -> dict[str, object]:
        url, state, full_domain, apex = row
        evidence = self.page_evidence(db, url_id=int(url.id), vocabulary=vocabulary)
        features = None if evidence is None else evidence.features
        prediction = (
            None
            if features is None or predictor is None
            else predictor.review_page_prediction(
                FeatureVector(features.vector.indices)
            )
        )
        return serialize_review_candidate(
            url,
            state,
            original_url=_original_url(url, full_domain, apex),
            observed_capture_id=None if evidence is None else evidence.capture_id,
            page_features=features,
            page_prediction=prediction,
        )

    @staticmethod
    def _apply_authoritative_page_label(
        state: GetUrlState,
        row: TopicPageLabelRecord,
    ) -> None:
        label = row.label
        target = state.topic_score / 100 if label is None else page_label_target(label)
        topic_score = round(target * 100)
        one_hop_score = state.one_hop_score
        normalized_one_hop = normalize_one_hop_score(one_hop_score)
        uncertainty = 0 if label is TopicPageLabel.STRONG else int(state.uncertainty)
        discovery = row.discovery or PageDiscoveryLabel.UNKNOWN
        state.discovery_score = (
            None if discovery is PageDiscoveryLabel.UNKNOWN
            else 100 if discovery is PageDiscoveryLabel.USEFUL else 0
        )
        score = round(100 * scheduling_value(
            target, normalized_one_hop or 0.0, (state.discovery_score or 0) / 100,
        ))
        (
            state.score,
            state.topic_score,
            state.one_hop_score,
            state.uncertainty,
        ) = (score, topic_score, one_hop_score, uncertainty)
        state.score_version += 1

    @staticmethod
    def _authoritative_page_label(
        db: Session,
        *,
        url_id: int,
    ) -> TopicPageLabelRecord | None:
        return authoritative_page_labels_query(
            db,
            url_ids=(url_id,),
        ).one_or_none()

    def page_evidence(
        self,
        db: Session,
        *,
        url_id: int,
        vocabulary: KeywordMatcherSnapshot | None,
    ) -> PageEvidence | None:
        capture_id = latest_get_capture_id(db, url_id)
        if capture_id is None:
            return None
        try:
            selection = capture_lookup.capture_selection(
                db,
                capture_kind="get",
                capture_id=int(capture_id),
            )
            if (
                selection is None
                or int(selection.capture.url_id) != url_id
            ):
                raise ReplayGraphError(
                    "page capture is missing or belongs to another URL"
                )
            status = selection.capture.http_status
            if selection.capture.error_kind is not None or status is None or not 200 <= status < 300 or status in {204, 205}:
                return None
            media_type = selection.response_content_type.partition(";")[0].strip().casefold()
            if media_type not in {"text/html", "application/xhtml+xml"}:
                return None
            raw = capture_lookup.read_decoded_selection_bytes(selection, storage=self._storage)
        except (ReplayGraphError, ReplayStorageError, ContentDecodingError):
            return None
        document = decode_artifact_document(raw)
        if looks_like_challenge(document):
            return None
        return PageEvidence(
            capture_id=capture_id,
            features=extract_vocabulary_page_features(
                document, vocabulary,
            ),
        )

    @staticmethod
    def _page_label(row: TopicPageLabelRecord) -> dict[str, object]:
        return {
            "id": row.id,
            "url_id": row.url_id,
            "label": "abstain" if row.label is None else row.label.value,
            "discovery": (row.discovery or PageDiscoveryLabel.UNKNOWN).value,
            "capture_id": None if row.capture_id is None else str(row.capture_id),
            "target": None if row.label is None else page_label_target(row.label),
            "sample_weight": _page_label_sample_weight(row),
            "source": row.source.value,
            "provider": row.provider,
            "model": row.model,
            "prompt_version": row.prompt_version,
            "confidence": row.confidence,
            "reason_codes": row.reason_codes_json,
            "created_at": unix_seconds(row.created_at),
        }


def _original_url(url: GetUrl, full_domain: FullDomain, apex: ApexDomain) -> str:
    return reconstruct_persisted_url(
        apex_hostname=str(apex.apex_hostname),
        subdomain=full_domain.subdomain,
        is_https=bool(url.is_https),
        path=str(url.path),
    )


def _page_label_sample_weight(row: TopicPageLabelRecord) -> float:
    return 1.0 if row.source is PageLabelSource.HUMAN else row.confidence
