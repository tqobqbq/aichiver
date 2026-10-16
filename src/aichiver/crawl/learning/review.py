from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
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
from aichiver.crawl.learning.term_mining import list_term_candidates
from aichiver.archive.persistence import (
    latest_get_capture_id,
    lock_get_url_state_and_latest_capture,
)
from aichiver.capture_identity import unpack_capture_id
from aichiver.db.enums import PageLabelSource, TopicPageLabel
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
    TopicTermCandidate,
)
from aichiver.extract.document_text import decode_artifact_document
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import (
    PageFeatureExtraction,
    PageFeatureVector,
    decode_page_feature_vector,
    encode_page_feature_vector,
    extract_vocabulary_page_features,
)
from aichiver.learning.model.families import FamilyPrediction
from aichiver.fixed_point import clamp_fixed_point, normalize_one_hop_score
from aichiver.link_value import url_value
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay import capture_lookup
from aichiver.archive.replay.capture_lookup import ReplayGraphError, ReplayStorageError
from aichiver.time import unix_microseconds, unix_seconds
from aichiver.url_identity import reconstruct_persisted_url


@dataclass(frozen=True, slots=True)
class PageTrainingExample:
    label_id: int
    url_id: int
    label: TopicPageLabel
    target: float
    sample_weight: float
    source: PageLabelSource
    features: PageFeatureVector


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
        query = query.filter(GetUrlState.suppression_reason.is_(None))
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
        items = [
            self._serialize_review_item(
                db,
                row=row,
                vocabulary=vocabulary,
                predictor=predictor,
            )
            for row in page
            if is_reviewable_url(row[1])
        ]
        next_cursor = None
        if len(rows) > limit and page:
            last_url, last_state = page[-1][:2]
            next_cursor = {
                "topic_score": int(last_state.topic_score),
                "uncertainty": int(last_state.uncertainty),
                "priority": int(last_state.score),
                "url_id": int(last_url.id),
            }
        return {
            "items": items,
            "has_more": len(rows) > limit,
            "next_cursor": next_cursor,
        }

    def review_item(
        self,
        db: Session,
        *,
        url_id: int,
        vocabulary: KeywordMatcherSnapshot | None,
        predictor: PageReviewPredictor | None = None,
    ) -> dict[str, object]:
        """Return a fresh review snapshot for an exact persisted URL.

        History lookup uses this path so a previously labeled page can append
        a correction with current immutable evidence and the same capture CAS
        used by queue labeling.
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
        if latest_get_capture_id(db, url_id) is None:
            raise PageEvidenceUnavailable(
                "page has no complete current GET capture evidence"
            )
        features = self._page_features_from_state(
            db,
            state=state,
            vocabulary=vocabulary,
            required=True,
        )
        if features is None:
            raise AssertionError("required page evidence disappeared")
        return features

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

        queue = self.review_queue(
            db,
            vocabulary=vocabulary,
            limit=limit,
            after=after,
            unlabeled_only=True,
        )
        results: list[dict[str, object]] = []
        for item in queue["items"]:
            url_id = int(item["url_id"])
            if item.get("evidence_complete") is not True:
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
            features = self.page_features(db, url_id=url_id, vocabulary=vocabulary)
            decision = provider.label(PageLabelRequest(url_id=url_id, features=features, evidence_complete=True))
            if decision.provenance.source is not PageLabelSource.LLM:
                raise ProviderDecisionError(
                    "LLM batch provider returned non-LLM provenance"
                )
            row = self.record_page_label(
                db,
                url_id=url_id,
                decision=decision,
                features=features,
                expected_capture_id=int(item["observed_capture_id"]),
            )
            results.append(
                {
                    "url_id": url_id,
                    "label": decision.label.value,
                    "persisted": row is not None,
                    "label_id": None if row is None else int(row.id),
                    "outcome": "persisted" if row is not None else "abstained",
                }
            )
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
            "has_more": bool(queue.get("has_more")),
            "next_cursor": queue.get("next_cursor"),
        }

    def list_term_candidates(
        self,
        db: Session,
        *,
        vocabulary: KeywordMatcherSnapshot | None,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        return list_term_candidates(db, vocabulary=vocabulary, limit=limit)

    def record_term_candidate_decision(
        self,
        db: Session,
        *,
        candidate_id: int,
        approved: bool,
        matcher: TopicKeywordMatcherRuntime,
    ) -> TopicTermCandidate | None:
        candidate = (
            db.query(TopicTermCandidate)
            .filter(TopicTermCandidate.id == candidate_id)
            .with_for_update()
            .populate_existing()
            .one_or_none()
        )
        if candidate is None:
            return None
        candidate.is_approved = approved
        candidate.reviewed_at = datetime.now(UTC)
        matcher.commit_review(db)
        return candidate

    def record_page_label(
        self,
        db: Session,
        *,
        url_id: int,
        decision: PageLabelDecision,
        features: PageFeatureExtraction,
        expected_capture_id: int,
    ) -> TopicPageLabelRecord | None:
        """Append one label with its pre-projection immutable page ``X``."""

        validate_page_label_decision(
            PageLabelRequest(
                url_id=url_id,
                features=features,
                evidence_complete=True,
            ),
            decision,
        )
        if not decision.should_persist:
            return None
        capture_id = unpack_capture_id(expected_capture_id).capture_id
        provenance = decision.provenance
        row = TopicPageLabelRecord(
            url_id=url_id,
            label=decision.persistent_label,
            feature_blob=encode_page_feature_vector(features.vector),
            confidence=decision.confidence,
            source=provenance.source,
            provider=provenance.provider,
            model=provenance.model,
            prompt_version=provenance.prompt_version,
            reason_codes_json=list(decision.reason_codes),
            evidence_json=[
                {"code": item.code, "excerpt": item.excerpt}
                for item in decision.evidence
            ],
        )
        try:
            state, current_capture_id = lock_get_url_state_and_latest_capture(db, url_id)
            if current_capture_id != capture_id:
                raise PageEvidenceUnavailable(
                    "page evidence changed after review; reload before labeling"
                )
            db.add(row)
            db.flush()
            authoritative = self._authoritative_page_label(db, url_id=url_id)
            if authoritative.id == row.id:
                self._apply_authoritative_page_label(state, authoritative)
            db.commit()
        except Exception:
            db.rollback()
            raise
        return row

    def page_label_history(
        self,
        db: Session,
        *,
        url_id: int,
        before: tuple[datetime, int] | None,
        limit: int,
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
        query = db.query(TopicPageLabelRecord).filter(
            TopicPageLabelRecord.url_id == url_id
        )
        latest_append = query.order_by(
            TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc()
        ).first()
        authoritative = self._authoritative_page_label(db, url_id=url_id)
        if before is not None:
            created_at, label_id = before
            query = query.filter(
                sa.or_(
                    TopicPageLabelRecord.created_at < created_at,
                    sa.and_(
                        TopicPageLabelRecord.created_at == created_at,
                        TopicPageLabelRecord.id < label_id,
                    ),
                )
            )
        rows = (
            query.order_by(
                TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc()
            )
            .limit(limit + 1)
            .all()
        )
        page = rows[:limit]
        next_cursor = None
        if len(rows) > limit and page:
            next_cursor = {
                "created_us": unix_microseconds(page[-1].created_at),
                "id": int(page[-1].id),
            }
        return {
            "subject": {
                "url_id": url.id,
                "url": _original_url(url, full_domain, apex),
            },
            "items": [self._page_label(row) for row in page],
            "authoritative": (
                self._page_label(authoritative) if authoritative is not None else None
            ),
            "latest": (
                self._page_label(authoritative) if authoritative is not None else None
            ),
            "latest_append": (
                self._page_label(latest_append) if latest_append is not None else None
            ),
            "has_more": len(rows) > limit,
            "next_cursor": next_cursor,
        }

    def iter_page_model_rebuild_examples(
        self,
        db: Session,
        *,
        batch_size: int = 512,
    ) -> Iterator[PageTrainingExample]:
        """Stream every authoritative immutable X/Y pair in stable URL order."""

        rows = (
            authoritative_page_labels_query(db)
            .order_by(TopicPageLabelRecord.url_id.asc())
            .execution_options(stream_results=True)
            .yield_per(batch_size)
        )
        for row in rows:
            yield _page_training_example(row)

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
        features = self._page_features_from_state(
            db,
            state=state,
            vocabulary=vocabulary,
            required=False,
        )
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
            observed_capture_id=latest_get_capture_id(db, int(state.url_id)),
            page_features=features,
            page_prediction=prediction,
        )

    @staticmethod
    def _apply_authoritative_page_label(
        state: GetUrlState,
        row: TopicPageLabelRecord,
    ) -> None:
        label = row.label
        target = page_label_target(label)
        topic_score = round(target * 100)
        one_hop_score = state.one_hop_score
        normalized_one_hop = normalize_one_hop_score(one_hop_score)
        if label is TopicPageLabel.STRONG:
            score = 100
            uncertainty = 0
        elif normalized_one_hop is not None:
            score = clamp_fixed_point(
                100 * url_value(target, normalized_one_hop),
                minimum=0,
                maximum=100,
            )
            uncertainty = int(state.uncertainty)
        elif label is TopicPageLabel.WEAK:
            score = max(int(state.score), 40)
            uncertainty = int(state.uncertainty)
        else:
            score = int(state.score)
            uncertainty = int(state.uncertainty)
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

    def _page_features_from_state(
        self,
        db: Session,
        *,
        state: GetUrlState,
        vocabulary: KeywordMatcherSnapshot | None,
        required: bool,
    ) -> PageFeatureExtraction | None:
        capture_id = latest_get_capture_id(db, int(state.url_id))
        if capture_id is None:
            if required:
                raise PageEvidenceUnavailable(
                    "page has no complete current GET capture evidence"
                )
            return None
        try:
            selection = capture_lookup.capture_selection(
                db,
                capture_kind="get",
                capture_id=int(capture_id),
            )
            if (
                selection is None
                or int(selection.capture.url_id) != int(state.url_id)
            ):
                raise ReplayGraphError(
                    "page capture is missing or belongs to another URL"
                )
            raw = capture_lookup.read_selection_bytes(selection, storage=self._storage)
        except (ReplayGraphError, ReplayStorageError) as exc:
            if required:
                raise PageEvidenceUnavailable(
                    "current page capture evidence is unavailable"
                ) from exc
            return None
        return extract_vocabulary_page_features(
            decode_artifact_document(raw), vocabulary,
        )

    @staticmethod
    def _page_label(row: TopicPageLabelRecord) -> dict[str, object]:
        return {
            "id": row.id,
            "url_id": row.url_id,
            "label": row.label.value,
            "target": page_label_target(row.label),
            "sample_weight": _page_label_sample_weight(row),
            "source": row.source.value,
            "provider": row.provider,
            "model": row.model,
            "prompt_version": row.prompt_version,
            "confidence": row.confidence,
            "reason_codes": row.reason_codes_json,
            "evidence": row.evidence_json,
            "feature_schema_version": decode_page_feature_vector(bytes(row.feature_blob)).schema_version,
            "created_at": unix_seconds(row.created_at),
        }


def _original_url(url: GetUrl, full_domain: FullDomain, apex: ApexDomain) -> str:
    return reconstruct_persisted_url(
        apex_hostname=str(apex.apex_hostname),
        subdomain=full_domain.subdomain,
        is_https=bool(url.is_https),
        path=str(url.path),
    )


def _page_training_example(row: TopicPageLabelRecord) -> PageTrainingExample:
    return PageTrainingExample(
        label_id=row.id,
        url_id=row.url_id,
        label=row.label,
        target=page_label_target(row.label),
        sample_weight=_page_label_sample_weight(row),
        source=row.source,
        features=decode_page_feature_vector(bytes(row.feature_blob)),
    )


def _page_label_sample_weight(row: TopicPageLabelRecord) -> float:
    return 1.0 if row.source is PageLabelSource.HUMAN else row.confidence
