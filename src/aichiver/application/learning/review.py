from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased
from site_package_sdk import FeatureVector

from aichiver.application.learning.label_authority import (
    PageLabel,
    PageLabelSource,
    authoritative_page_label,
    page_label_source_code,
    page_label_source_from_code,
    page_label_target,
)
from aichiver.application.learning.authoritative_labels import (
    authoritative_page_labels_query,
)
from aichiver.application.learning.keyword_matcher import (
    commit_topic_keyword_vocabulary,
)
from aichiver.application.learning.providers import (
    PageLabelDecision,
    PageLabelProvider,
    PageLabelRequest,
    ProviderDecisionError,
    ProviderEvidence,
    TermDecision,
    TermDecisionRequest,
    request_page_label,
    validate_term_decision,
    validate_page_label_decision,
)
from aichiver.application.learning.review_payloads import (
    is_reviewable_url,
    serialize_review_candidate,
    serialize_term_candidate,
    serialize_training_example,
    training_dataset_evaluation_report,
)
from aichiver.application.learning.term_mining import mine_topic_terms_from_content
from aichiver.capture.persistence import (
    latest_get_capture_id,
    lock_get_url_state_and_latest_capture,
)
from aichiver.capture_identity import unpack_capture_id
from aichiver.db.enums import TopicPageLabel
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
    TopicTermCandidate,
)
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.learning.topic.features import (
    PageFeatureExtraction,
    PageFeatureVector,
    decode_page_feature_vector,
    encode_page_feature_vector,
    extract_page_features,
)
from aichiver.learning.topic.profile import TopicProfile
from aichiver.learning.topic.term_mining import TermMiningParameters
from aichiver.fixed_point import (
    clamp_fixed_point,
    normalize_one_hop_score,
)
from aichiver.link_value import url_value
from aichiver.replay import capture_lookup
from aichiver.replay.capture_lookup import ReplayGraphError, ReplayStorageError
from aichiver.time import unix_microseconds, unix_seconds
from aichiver.url_identity import reconstruct_persisted_url

from .term_mining import decode_artifact_document, runtime_topic_profile


@dataclass(frozen=True, slots=True)
class PageTrainingExample:
    label_id: int
    url_id: int
    label: PageLabel
    target: float
    sample_weight: float
    source: PageLabelSource
    features: PageFeatureVector


class PageReviewPredictor(Protocol):
    """Read-only page-head facade; it must never own checkpoint writes."""

    def predict_page(self, features: FeatureVector) -> object: ...


class PageEvidenceUnavailable(RuntimeError):
    pass


class TopicReviewService:
    def review_queue(
        self,
        db: Session,
        *,
        limit: int = 25,
        after: tuple[int, int, int, int] | None = None,
        predictor: PageReviewPredictor | None = None,
        unlabeled_only: bool = False,
    ) -> dict[str, object]:
        if type(unlabeled_only) is not bool:
            raise TypeError("unlabeled_only must be a boolean")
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
                    human_label.source_code == page_label_source_code(PageLabelSource.HUMAN),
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
        profile = runtime_topic_profile(db)
        items = [
            self._serialize_review_item(
                db,
                row=row,
                profile=profile,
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
        profile = runtime_topic_profile(db)
        return self._serialize_review_item(
            db,
            row=row,
            profile=profile,
            predictor=predictor,
        )

    def page_features(
        self,
        db: Session,
        *,
        url_id: int,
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
            profile=runtime_topic_profile(db),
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
        limit: int,
        after: tuple[int, int, int, int] | None = None,
    ) -> dict[str, object]:
        """Run a bounded LLM batch through the exact human write path."""

        bounded_limit = _review_batch_limit(limit)
        queue = self.review_queue(
            db,
            limit=bounded_limit,
            after=after,
            unlabeled_only=True,
        )
        results: list[dict[str, object]] = []
        for item in queue["items"]:
            if not isinstance(item, dict):
                raise AssertionError("review queue returned an invalid item")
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
            features = self.page_features(db, url_id=url_id)
            observed_capture_id = item.get("observed_capture_id")
            if not isinstance(observed_capture_id, str):
                raise PageEvidenceUnavailable(
                    "review queue lost its observed capture identity"
                )
            request = PageLabelRequest(
                url_id=url_id,
                features=features,
                evidence_complete=True,
            )
            decision = request_page_label(provider, request)
            if decision.provenance.source is not PageLabelSource.LLM:
                raise ProviderDecisionError(
                    "LLM batch provider returned non-LLM provenance"
                )
            row = self.record_page_label(
                db,
                url_id=url_id,
                decision=decision,
                features=features,
                expected_capture_id=int(observed_capture_id),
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
            "requested_limit": bounded_limit,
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
        self, db: Session, *, limit: int = 50
    ) -> list[dict[str, object]]:
        rows = (
            db.query(TopicTermCandidate)
            .order_by(TopicTermCandidate.id.desc())
            .limit(limit)
            .all()
        )
        return [serialize_term_candidate(row) for row in rows]

    def record_term_candidate_decision(
        self,
        db: Session,
        *,
        candidate_id: int,
        decision: TermDecision,
    ) -> TopicTermCandidate | None:
        candidate = (
            db.query(TopicTermCandidate)
            .filter(TopicTermCandidate.id == candidate_id)
            .with_for_update()
            .one_or_none()
        )
        if candidate is None:
            return None
        request = self._term_decision_request(candidate)
        validate_term_decision(request, decision)
        if not decision.should_persist:
            return candidate
        is_approved = decision.is_approved
        if is_approved is None:  # guarded by should_persist
            raise AssertionError("persisted term decision lost its approval value")
        approval_changed = candidate.is_approved is not is_approved
        candidate.is_approved = is_approved
        evidence = dict(candidate.evidence_json or {})
        reviews = evidence.get("reviews")
        if not isinstance(reviews, list):
            reviews = []
        reviewed_at = unix_seconds(datetime.now(UTC))
        review = {
            "decision": decision.decision.value,
            **decision.persistence_metadata(),
            "reviewed_at": reviewed_at,
        }
        evidence["last_review"] = review
        evidence["reviews"] = [*reviews[-9:], review]
        candidate.evidence_json = evidence
        commit_topic_keyword_vocabulary(
            db,
            approval_changed=approval_changed,
        )
        return candidate

    def term_decision_request(
        self,
        db: Session,
        *,
        candidate_id: int,
    ) -> TermDecisionRequest | None:
        candidate = (
            db.query(TopicTermCandidate)
            .filter(TopicTermCandidate.id == candidate_id)
            .one_or_none()
        )
        return (
            None
            if candidate is None
            else self._term_decision_request(candidate)
        )

    def mine_content_term_candidates(
        self, db: Session, *, limit: int = 50
    ) -> dict[str, object]:
        """Mine candidates from captured readable text, never from URL identity.

        The content miner owns corpus construction, contrastive scoring, and
        candidate upserts. This service only adapts its run result to the
        review API, so there is one authoritative vocabulary source.
        """
        limit = max(1, int(limit))
        run = mine_topic_terms_from_content(
            db,
            parameters=TermMiningParameters(top_k=limit),
        )
        return {
            "run": run,
            "items": self.list_term_candidates(db, limit=limit),
        }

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
        persistent_label = decision.persistent_label
        if persistent_label is None:
            raise AssertionError("persisted page decision lost its label")
        feature_blob = encode_page_feature_vector(features.vector)
        provenance = decision.provenance
        row = TopicPageLabelRecord(
            url_id=url_id,
            label=TopicPageLabel(persistent_label.value),
            feature_blob=feature_blob,
            confidence=decision.confidence,
            source_code=page_label_source_code(provenance.source),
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
            if authoritative is None:
                raise AssertionError("appended page label is not queryable")
            if int(authoritative.id) == int(row.id):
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

    def export_training_examples(
        self,
        db: Session,
        *,
        limit: int = 100,
    ) -> list[dict[str, object]]:
        return [
            serialize_training_example(example)
            for example in self.page_model_rebuild_examples(db, limit=limit)
        ]

    def page_model_rebuild_examples(
        self,
        db: Session,
        *,
        limit: int = 10_000,
    ) -> tuple[PageTrainingExample, ...]:
        """Read one authoritative immutable ``X/Y`` pair per URL."""

        bounded_limit = _training_limit(limit)
        rows = (
            authoritative_page_labels_query(db)
            .order_by(
                TopicPageLabelRecord.created_at.desc(),
                TopicPageLabelRecord.id.desc(),
            )
            .limit(bounded_limit)
            .all()
        )
        return tuple(_page_training_example(row) for row in rows)

    def iter_page_model_rebuild_examples(
        self,
        db: Session,
        *,
        batch_size: int = 512,
    ) -> Iterator[PageTrainingExample]:
        """Stream every authoritative immutable X/Y pair in stable URL order."""

        bounded_batch = _rebuild_batch_size(batch_size)
        rows = (
            authoritative_page_labels_query(db)
            .order_by(TopicPageLabelRecord.url_id.asc())
            .execution_options(stream_results=True)
            .yield_per(bounded_batch)
        )
        previous_url_id = 0
        for row in rows:
            url_id = int(row.url_id)
            if url_id <= previous_url_id:
                raise RuntimeError("page rebuild stream is not strictly ordered")
            previous_url_id = url_id
            yield _page_training_example(row)

    def create_training_dataset_snapshot(
        self,
        db: Session,
        *,
        limit: int = 100,
    ) -> dict[str, object]:
        examples = self.export_training_examples(db, limit=limit)
        return {
            "evaluation_report": training_dataset_evaluation_report(examples),
            "examples": examples,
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
        profile: TopicProfile | None,
        predictor: PageReviewPredictor | None,
    ) -> dict[str, object]:
        url, state, full_domain, apex = row
        features = self._page_features_from_state(
            db,
            state=state,
            profile=profile,
            required=False,
        )
        prediction = (
            None
            if features is None or predictor is None
            else predictor.predict_page(FeatureVector(features.vector.indices))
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
    def _locked_url_state(db: Session, *, url_id: int) -> GetUrlState:
        state = (
            db.query(GetUrlState)
            .filter(GetUrlState.url_id == url_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if state is None:
            raise RuntimeError("persisted GET URL is missing its 1:1 state row")
        return state

    @staticmethod
    def _apply_authoritative_page_label(
        state: GetUrlState,
        row: TopicPageLabelRecord,
    ) -> None:
        if state.score_version >= SIGNED_INT32_MAX:
            raise RuntimeError("persisted GET URL exhausted score_version")
        label = PageLabel(row.label.value)
        target = page_label_target(label)
        topic_score = round(target * 100)
        one_hop_score = state.one_hop_score
        normalized_one_hop = normalize_one_hop_score(one_hop_score)
        if label is PageLabel.STRONG:
            score = 100
            uncertainty = 0
        elif normalized_one_hop is not None:
            score = clamp_fixed_point(
                100 * url_value(target, normalized_one_hop),
                minimum=0,
                maximum=100,
            )
            uncertainty = int(state.uncertainty)
        elif label is PageLabel.WEAK:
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

    @staticmethod
    def _page_features_from_state(
        db: Session,
        *,
        state: GetUrlState,
        profile: TopicProfile | None,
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
            raw = capture_lookup.read_selection_bytes(selection)
        except (ReplayGraphError, ReplayStorageError) as exc:
            if required:
                raise PageEvidenceUnavailable(
                    "current page capture evidence is unavailable"
                ) from exc
            return None
        if profile is None:
            raise AssertionError("page evidence requires a topic profile")
        return extract_page_features(
            decode_artifact_document(raw),
            approved_terms=(
                profile.canonical_name,
                *profile.aliases,
                *profile.transliterations,
                *profile.approved_terms,
            ),
            negative_terms=profile.negative_terms,
        )

    @staticmethod
    def _page_label(row: TopicPageLabelRecord) -> dict[str, object]:
        return {
            "id": row.id,
            "url_id": row.url_id,
            "label": row.label.value,
            "target": page_label_target(row.label.value),
            "sample_weight": _page_label_sample_weight(row),
            "source": page_label_source_from_code(row.source_code).value,
            "provider": row.provider,
            "model": row.model,
            "prompt_version": row.prompt_version,
            "confidence": row.confidence,
            "reason_codes": row.reason_codes_json,
            "evidence": row.evidence_json,
            "feature_schema_version": decode_page_feature_vector(bytes(row.feature_blob)).schema_version,
            "created_at": unix_seconds(row.created_at),
        }

    @staticmethod
    def _term_decision_request(
        candidate: TopicTermCandidate,
    ) -> TermDecisionRequest:
        evidence = candidate.evidence_json
        excerpt = _term_candidate_evidence_excerpt(evidence)
        bounded_evidence = (
            ()
            if excerpt is None
            else (
                ProviderEvidence(
                    code="term_candidate_corpus",
                    excerpt=excerpt,
                ),
            )
        )
        return TermDecisionRequest(
            candidate_id=int(candidate.id),
            term=str(candidate.term),
            evidence=bounded_evidence,
            evidence_complete=bool(bounded_evidence),
        )


def _original_url(url: GetUrl, full_domain: FullDomain, apex: ApexDomain) -> str:
    return reconstruct_persisted_url(
        apex_hostname=str(apex.apex_hostname),
        subdomain=full_domain.subdomain,
        is_https=bool(url.is_https),
        path=str(url.path),
    )


def _page_training_example(row: TopicPageLabelRecord) -> PageTrainingExample:
    # Re-validate the selected row through the same pure authority contract
    # used by writes and term mining before trusting its immutable feature blob.
    authoritative = authoritative_page_label((row,))
    if authoritative is None:
        raise AssertionError("ranked authoritative label disappeared")
    label = PageLabel(row.label.value)
    vector = decode_page_feature_vector(bytes(row.feature_blob))
    source = page_label_source_from_code(row.source_code)
    return PageTrainingExample(
        label_id=int(row.id),
        url_id=int(row.url_id),
        label=label,
        target=page_label_target(label),
        sample_weight=_page_label_sample_weight(row),
        source=source,
        features=vector,
    )


def _page_label_sample_weight(row: TopicPageLabelRecord) -> float:
    source = page_label_source_from_code(row.source_code)
    return 1.0 if source is PageLabelSource.HUMAN else float(row.confidence)


def _training_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("training example limit must be an integer")
    if not 1 <= value <= 10_000:
        raise ValueError("training example limit must be in 1..10000")
    return value


def _rebuild_batch_size(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("page rebuild batch size must be an integer")
    if not 1 <= value <= 1_000:
        raise ValueError("page rebuild batch size must be in 1..1000")
    return value


def _review_batch_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("LLM review batch limit must be an integer")
    if not 1 <= value <= 100:
        raise ValueError("LLM review batch limit must be in 1..100")
    return value


def _term_candidate_evidence_excerpt(evidence: object) -> str | None:
    if not isinstance(evidence, dict):
        return None
    fields = (
        "profile",
        "kind",
        "log_odds_z",
        "positive_doc_freq",
        "background_doc_freq",
        "document_rate_lift",
        "stability_basis",
        "review_ready",
    )
    values = [
        f"{field}={evidence[field]}"
        for field in fields
        if evidence.get(field) is not None
    ]
    if not values:
        return None
    return "; ".join(values)[:512]
