from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from threading import Lock
from typing import Protocol

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased
from site_package_sdk import LearningPrediction

from aichiver.authoring.llm import AuthoringProcessCancelled
from aichiver.crawl.learning.label_authority import authoritative_page_labels_query, page_label_target
from aichiver.crawl.learning.providers import (
    PageLabelChoice,
    PageLabelDecision,
    PageLabelProvider,
    PageLabelProviderClosed,
    PageLabelRequest,
    ProviderDecisionError,
    human_page_label_decision,
)
from aichiver.crawl.learning.review_payloads import serialize_review_candidate
from aichiver.archive.persistence import (
    lock_get_url_state_and_latest_capture,
)
from aichiver.db.enums import LabelArm, PageDiscoveryLabel, PageLabelSource
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
)
from aichiver.extract.document_text import looks_like_challenge
from aichiver.parsing.text_encoding import decode_document
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import (
    PageFeatureExtraction,
    extract_vocabulary_page_features,
)
from aichiver.fixed_point import unit_to_url_score
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay import capture_lookup
from aichiver.archive.replay.capture_lookup import ReplayGraphError, ReplayStorageError
from aichiver.http_content_encoding import ContentDecodingError
from aichiver.time import unix_seconds
from aichiver.url_identity import reconstruct_persisted_url
from aichiver.url_kinds import is_page_response


_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PageEvidence:
    capture_id: int
    features: PageFeatureExtraction


class PageReviewPredictor(Protocol):
    """Read-only page-model facade; it must never own checkpoint writes."""

    def predict_page(self, extraction: PageFeatureExtraction) -> LearningPrediction: ...


class PageEvidenceUnavailable(RuntimeError):
    pass


class ManualBatchRunning(RuntimeError):
    pass


class TopicReviewService:
    def __init__(self, *, storage: LocalArtifactStorage) -> None:
        self._storage = storage
        self._manual_batch = Lock()
        self._online_label: Callable[..., None] | None = None
        self._term_label: Callable[..., None] | None = None

    def bind_online_label(self, callback: Callable[..., None]) -> None:
        self._online_label = callback

    def bind_term_label(self, callback: Callable[..., None]) -> None:
        """Observe only a Capture's first persisted result, if categorical."""
        self._term_label = callback

    def review_queue(
        self,
        db: Session,
        *,
        limit: int = 25,
        after: tuple[int, int] | None = None,
        predictor: PageReviewPredictor | None = None,
        vocabulary: KeywordMatcherSnapshot | None = None,
    ) -> dict[str, object]:
        page, next_cursor = self._review_page(
            db, limit=limit, after=after, unlabeled_only=False,
        )
        items = []
        for url, _state, domain, apex in page:
            item = {"url_id": url.id, "url": _original_url(url, domain, apex)}
            if predictor is not None:
                # Rank only the requested window. The DB cursor always follows the durable score order.
                evidence = self.page_evidence(db, url_id=url.id, vocabulary=vocabulary)
                prediction = None if evidence is None else predictor.predict_page(evidence.features)
                item["strong"] = None if prediction is None else prediction.strong
                item["discovery"] = None if prediction is None else prediction.discovery
            items.append(item)
        return {
            "items": items,
            "has_more": next_cursor is not None,
            "next_cursor": next_cursor,
        }

    def _review_page(
        self,
        db: Session,
        *,
        limit: int,
        after: tuple[int, int] | None,
        unlabeled_only: bool,
    ):
        query = self._review_subject_query(db)
        if unlabeled_only:
            query = query.outerjoin(
                TopicPageLabelRecord,
                TopicPageLabelRecord.url_id == GetUrl.id,
            ).filter(TopicPageLabelRecord.url_id.is_(None))
        else:
            human_label = aliased(TopicPageLabelRecord)
            query = query.outerjoin(
                human_label,
                sa.and_(
                    human_label.url_id == GetUrl.id,
                    human_label.source == PageLabelSource.HUMAN,
                ),
            ).filter(human_label.url_id.is_(None))
        query = query.filter(
            GetUrlState.suppression_reason.is_(None),
            GetUrlState.learning_capture_id.is_not(None),
        )
        if after is not None:
            score, url_id = after
            query = query.filter(sa.tuple_(-GetUrlState.score, GetUrl.id) > sa.tuple_(-score, url_id))
        rows = (
            query.order_by(GetUrlState.score.desc(), GetUrl.id.asc())
            .limit(limit + 1)
            .all()
        )
        page = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last_url, last_state = page[-1][:2]
            next_cursor = {
                "score": int(last_state.score),
                "url_id": int(last_url.id),
            }
        return page, next_cursor

    def review_item(
        self,
        db: Session,
        *,
        url_id: int,
        vocabulary: KeywordMatcherSnapshot | None,
        predictor: PageReviewPredictor,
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
        url, state, full_domain, apex = row
        evidence = self.page_evidence(db, url_id=url_id, vocabulary=vocabulary)
        features = None if evidence is None else evidence.features
        prediction = None if features is None else predictor.predict_page(features)
        return serialize_review_candidate(
            url,
            state,
            original_url=_original_url(url, full_domain, apex),
            observed_capture_id=None if evidence is None else evidence.capture_id,
            page_features=features,
            page_prediction=prediction,
        )

    def record_human_label(
        self,
        db: Session,
        *,
        url_id: int,
        capture_id: int,
        label: PageLabelChoice,
        discovery: PageDiscoveryLabel,
        vocabulary: KeywordMatcherSnapshot | None,
    ) -> dict[str, object] | None:
        decision = human_page_label_decision(label, discovery)
        if not decision.should_persist:
            return None
        state = db.query(GetUrlState).filter(GetUrlState.url_id == url_id).one_or_none()
        if state is None:
            raise LookupError("Topic review URL not found.")
        evidence = self.page_evidence(db, url_id=url_id, vocabulary=vocabulary)
        if evidence is None:
            raise PageEvidenceUnavailable("page has no complete current GET capture evidence")
        if evidence.capture_id != capture_id:
            raise PageEvidenceUnavailable("page evidence changed after review; reload before labeling")
        row = self.record_page_label(
            db, url_id=url_id, decision=decision, features=evidence.features,
            expected_capture_id=capture_id,
        )
        return self._page_label(row)

    def label_pages_with_provider(
        self,
        db: Session,
        *,
        provider: PageLabelProvider,
        vocabulary: KeywordMatcherSnapshot | None,
        limit: int,
        after: tuple[int, int] | None = None,
    ) -> dict[str, object]:
        """Run one bounded manual batch; already committed pages remain saved."""
        if not self._manual_batch.acquire(blocking=False):
            raise ManualBatchRunning("LLM batch already running")
        try:
            return self._label_pages_with_provider(
                db, provider=provider, vocabulary=vocabulary, limit=limit, after=after,
            )
        finally:
            self._manual_batch.release()

    def _label_pages_with_provider(
        self,
        db: Session,
        *,
        provider: PageLabelProvider,
        vocabulary: KeywordMatcherSnapshot | None,
        limit: int,
        after: tuple[int, int] | None,
    ) -> dict[str, object]:
        page, next_cursor = self._review_page(db, limit=limit, after=after, unlabeled_only=True)
        counts: Counter[str] = Counter()
        pending: list[tuple[int, PageEvidence]] = []
        for url, _state, _domain, _apex in page:
            url_id = int(url.id)
            evidence = self.page_evidence(db, url_id=url_id, vocabulary=vocabulary)
            if evidence is not None and evidence.features.label_skip_reason is not None:
                counts["skipped_input_limit"] += 1
                continue
            if evidence is None or not evidence.features.has_sufficient_label_evidence:
                counts["skipped_no_evidence"] += 1
                continue
            pending.append((url_id, evidence))
        if pending:
            # Only immutable evidence crosses threads. The provider shares its
            # live limit with automatic labels; this Session stays on its caller.
            with ThreadPoolExecutor(max_workers=len(pending), thread_name_prefix="manual-page-label") as pool:
                calls = {}
                next_index = 0
                try:
                    while next_index < len(pending) or calls:
                        concurrency = provider.concurrency_limit()
                        while next_index < len(pending) and len(calls) < concurrency:
                            item = pending[next_index]
                            next_index += 1
                            url_id, evidence = item
                            call = pool.submit(provider.label, PageLabelRequest(
                                url_id, evidence.features, capture_id=evidence.capture_id,
                            ))
                            calls[call] = item
                        completed, _ = wait(calls, timeout=0.1, return_when=FIRST_COMPLETED)
                        for call in completed:
                            url_id, evidence = calls.pop(call)
                            try:
                                decision = call.result()
                            except AuthoringProcessCancelled:
                                counts["cancelled"] += 1
                                continue
                            except PageLabelProviderClosed:
                                raise
                            except ProviderDecisionError:
                                counts["failed"] += 1
                                continue
                            try:
                                row = self.record_page_label(
                                    db, url_id=url_id, decision=decision, features=evidence.features,
                                    expected_capture_id=evidence.capture_id,
                                )
                            except PageEvidenceUnavailable:
                                counts["skipped_evidence_changed"] += 1
                                continue
                            outcome = "persisted" if row is not None else (
                                "human_label_kept" if decision.should_persist else "abstained"
                            )
                            counts[outcome] += 1
                finally:
                    def discard_pending(call):
                        if not call.cancelled() and call.exception() is None:
                            call.result().record_outcome(outcome="discarded", reason="manual_batch_aborted")

                    for call in calls:
                        if not call.cancel():
                            call.add_done_callback(discard_pending)
        return {
            "persisted_count": counts["persisted"],
            "abstained_count": counts["abstained"],
            "cancelled_count": counts["cancelled"],
            "failed_count": counts["failed"],
            "human_label_kept_count": counts["human_label_kept"],
            "skipped_no_evidence_count": counts["skipped_no_evidence"],
            "skipped_input_limit_count": counts["skipped_input_limit"],
            "skipped_evidence_changed_count": counts["skipped_evidence_changed"],
            "next_cursor": next_cursor,
        }

    def record_page_label(
        self,
        db: Session,
        *,
        url_id: int,
        decision: PageLabelDecision,
        features: PageFeatureExtraction,
        expected_capture_id: int,
        arm: LabelArm = LabelArm.MANUAL,
        propensity: float = 1.0,
    ) -> TopicPageLabelRecord | None:
        """Replace the current label, then train the page model on it after COMMIT.

        ``arm`` and ``propensity`` record how the page was chosen for labeling;
        operator and manual batch labels are MANUAL with propensity one.
        """

        if not decision.should_persist:
            decision.record_outcome(outcome="discarded", reason="no_training_target")
            return None
        if not features.has_sufficient_label_evidence:
            raise ProviderDecisionError("insufficient current page evidence requires abstain")
        capture_id = expected_capture_id
        provenance = decision.provenance
        discard_reason = "stale_capture"
        apex_id: int | None = None
        try:
            state, current_capture_id = lock_get_url_state_and_latest_capture(db, url_id)
            if state.response_kind not in {None, "page"}:
                discard_reason = "response_not_page"
                raise PageEvidenceUnavailable("response type changed; this URL is no longer a page")
            if current_capture_id != capture_id:
                raise PageEvidenceUnavailable(
                    "page evidence changed after review; reload before labeling"
                )
            apex_id = db.scalar(
                sa.select(FullDomain.apex_domain_id)
                .join(GetUrl, GetUrl.full_domain_id == FullDomain.id)
                .where(GetUrl.id == url_id)
            )
            row = self._authoritative_page_label(db, url_id=url_id)
            if (
                provenance.source is PageLabelSource.LLM
                and row is not None
                and row.source is PageLabelSource.HUMAN
                and row.capture_id == capture_id
            ):
                db.rollback()
                decision.record_outcome(outcome="discarded", reason="human_label_current")
                return None
            # The current row is our only deduplication state. A Capture has one
            # opportunity, at its first persisted result; later corrections or
            # a discovery-only result followed by classification never replay it.
            observe_term = decision.persistent_label is not None and (
                row is None or row.capture_id != capture_id
            )
            if row is None:
                row = TopicPageLabelRecord(url_id=url_id)
                db.add(row)
            row.label = decision.persistent_label
            row.discovery = decision.discovery
            row.capture_id = capture_id
            row.source = provenance.source
            row.provider = provenance.provider
            row.model = provenance.model
            row.prompt_version = provenance.prompt_version
            row.arm = arm
            row.propensity = propensity
            row.created_at = datetime.now(UTC)
            db.flush()
            if row.label is not None:
                state.score = unit_to_url_score(page_label_target(row.label))
                state.score_version += 1
            db.commit()
        except Exception as exc:
            db.rollback()
            decision.record_outcome(
                outcome="discarded", reason=discard_reason if isinstance(exc, PageEvidenceUnavailable)
                else "persistence_failed", error_kind=type(exc).__name__,
            )
            raise
        decision.record_outcome(outcome="persisted", url_id=row.url_id, capture_id=str(capture_id))
        if self._online_label is not None:
            try:
                self._online_label(
                    features, decision.label.value, arm, discovery=decision.discovery.value,
                    propensity=propensity, apex_key=apex_id, capture_id=capture_id,
                )
            except Exception:
                _LOG.exception("Online learning failed after the page label committed", extra={"url_id": url_id})
        if observe_term and self._term_label is not None:
            try:
                self._term_label(features.readable_text, decision.label.value, apex_key=apex_id)
            except Exception:
                _LOG.exception("Term evidence learning failed after the page label committed", extra={"url_id": url_id})
        return row

    def current_page_label(
        self,
        db: Session,
        *,
        url_id: int,
        vocabulary: KeywordMatcherSnapshot | None,
        predictor: PageReviewPredictor,
    ) -> dict[str, object]:
        item = self.review_item(db, url_id=url_id, vocabulary=vocabulary, predictor=predictor)
        current = self._authoritative_page_label(db, url_id=url_id)
        return {
            "subject": {"url_id": item["url_id"], "url": item["url"]},
            "label": None if current is None else self._page_label(current),
            "review_item": item,
        }

    @staticmethod
    def _review_subject_query(db: Session):
        return (
            db.query(GetUrl, GetUrlState, FullDomain, ApexDomain)
            .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        )

    @staticmethod
    def _authoritative_page_label(
        db: Session,
        *,
        url_id: int,
    ) -> TopicPageLabelRecord | None:
        return authoritative_page_labels_query(
            db,
            url_ids=(url_id,),
        ).populate_existing().one_or_none()

    def page_evidence(
        self,
        db: Session,
        *,
        url_id: int,
        vocabulary: KeywordMatcherSnapshot | None,
    ) -> PageEvidence | None:
        try:
            selection = capture_lookup.latest_capture_selection(
                db,
                capture_kind="get",
                url_id=url_id,
            )
            if selection is None:
                return None
            status = selection.capture.http_status
            if selection.capture.error_kind is not None or status is None or not 200 <= status < 300 or status in {204, 205}:
                return None
            if not is_page_response(selection.capture.url_kind, selection.response_content_type):
                return None
            raw = capture_lookup.read_decoded_selection_bytes(selection, storage=self._storage)
        except (ReplayGraphError, ReplayStorageError, ContentDecodingError):
            return None
        document = decode_document(raw, selection.response_content_type).text
        if looks_like_challenge(document):
            return None
        return PageEvidence(
            capture_id=int(selection.capture.id),
            features=extract_vocabulary_page_features(
                document, vocabulary,
            ),
        )

    @staticmethod
    def _page_label(row: TopicPageLabelRecord) -> dict[str, object]:
        return {
            "url_id": row.url_id,
            "label": "abstain" if row.label is None else row.label.value,
            "discovery": row.discovery.value,
            "capture_id": None if row.capture_id is None else str(row.capture_id),
            "target": None if row.label is None else page_label_target(row.label),
            "source": row.source.value,
            "provider": row.provider,
            "model": row.model,
            "prompt_version": row.prompt_version,
            "arm": row.arm.name.lower(),
            "propensity": row.propensity,
            "created_at": unix_seconds(row.created_at),
        }


def _original_url(url: GetUrl, full_domain: FullDomain, apex: ApexDomain) -> str:
    return reconstruct_persisted_url(
        apex_hostname=str(apex.apex_hostname),
        subdomain=full_domain.subdomain,
        is_https=bool(url.is_https),
        path=str(url.path),
    )
