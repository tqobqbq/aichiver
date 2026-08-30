from __future__ import annotations

from collections.abc import Iterator

from site_package_sdk import FeatureVector

from aichiver.application.learning.keyword_matcher import (
    TopicKeywordMatcherRuntime,
    build_topic_keyword_matcher_runtime,
)
from aichiver.application.learning.review import TopicReviewService
from aichiver.application.execution.coordination.leadership import PostgresCoordinatorLeadership
from aichiver.composition.coordinator_learning import (
    CoordinatorLearningRuntime,
    PageDirectRebuildSample,
    build_coordinator_learning_runtime,
)
from aichiver.composition.execution import ProductionExecutionRuntime
from aichiver.composition.execution_bootstrap import build_execution_runtime
from aichiver.db.session import DirectSessionLocal
from aichiver.settings import learning_settings


def build_coordinator_runtime() -> ProductionExecutionRuntime:
    """Build execution with the process-wide coordinator leadership lease."""

    leadership = PostgresCoordinatorLeadership.acquire(DirectSessionLocal)
    learning: CoordinatorLearningRuntime | None = None
    keyword_matcher: TopicKeywordMatcherRuntime | None = None
    try:
        settings = learning_settings()
        try:
            keyword_matcher = build_topic_keyword_matcher_runtime(
                session_factory=DirectSessionLocal,
            )
        except Exception:
            # An unavailable profile disables only the keyword rule channel.
            keyword_matcher = None
        learning = build_coordinator_learning_runtime(
            model_path=settings.learning_checkpoint_path,
            checkpoint_every_updates=(
                settings.learning_checkpoint_every_updates
            ),
            keyword_matcher_snapshot=(
                None if keyword_matcher is None else keyword_matcher.snapshot
            ),
            page_rebuild_samples=_page_rebuild_samples,
        )
        if keyword_matcher is not None and learning.enabled:
            try:
                with DirectSessionLocal() as db:
                    keyword_matcher.refresh_if_changed(db)
            except Exception:
                # The immutable profile snapshot is a complete safe fallback;
                # the poller retries durable state from a fresh Session.
                pass
            keyword_matcher.start()
        return build_execution_runtime(
            coordinator_leadership=leadership,
            learning_runtime=learning,
            auxiliary_resources=(
                () if keyword_matcher is None else (keyword_matcher,)
            ),
        )
    except BaseException as failure:
        for label, resource in (
            ("keyword matcher", keyword_matcher),
            ("learning", learning),
            ("leadership", leadership),
        ):
            if resource is None:
                continue
            try:
                resource.close()
            except BaseException as close_failure:
                failure.add_note(
                    f"coordinator {label} cleanup after composition failure "
                    f"also failed: {type(close_failure).__name__}"
                )
        raise


def _page_rebuild_samples() -> Iterator[PageDirectRebuildSample]:
    with DirectSessionLocal() as db:
        examples = TopicReviewService().iter_page_model_rebuild_examples(db)
        for example in examples:
            yield PageDirectRebuildSample(
                label_id=example.label_id,
                url_id=example.url_id,
                features=FeatureVector(example.features.indices),
                target=example.target,
                sample_weight=example.sample_weight,
            )


__all__ = ["build_coordinator_runtime"]
