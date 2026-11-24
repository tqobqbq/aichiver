"""One serve lifespan owns every live application resource."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, field
import logging
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

from fastapi import FastAPI
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from aichiver.api.app import create_app
from aichiver.application.platform.display_counts import DisplayCountsCache
from aichiver.infra.postgres_locks import CoordinatorLeadership
from aichiver.crawl.coordinator import ResidentCoordinator
from aichiver.crawl.frontier.pool import CrawlPool
from aichiver.crawl.frontier.runner import FrontierRunner
from aichiver.crawl.periodic.runner import PeriodicTaskRunner
from aichiver.crawl.capture_requests import CaptureRequestRunner
from aichiver.authoring.runtime_failures import runtime_failure_handler
from aichiver.authoring.runtime_failure_batches import enqueue_due_package_zero_failures, package_zero_failure_delay
from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.crawl.learning.llm_labels import LLMPageLabelProvider
from aichiver.crawl.learning.review import TopicReviewService
from aichiver.crawl.learning.runtime import (
    CoordinatorLearningRuntime,
    build_coordinator_learning_runtime,
)
from aichiver.db.session import build_session_factory
from aichiver.crawl.learning.label_sampler import LabelSampler
from aichiver.learning.policy import TopicLearningPolicy
from aichiver.learning.reference import load_reference_sample
from aichiver.learning.topic.profile import TopicProfile, load_topic_profile
from aichiver.learning.scheduling import (
    RoundThresholdController, ThresholdParameters, UrgencyParameters,
    UrlUrgencyState, fetch_urgency,
)
from aichiver.config import require_single_worker, Settings, get_settings
from aichiver.crawl.frontier.state import (
    URGENCY_MAX,
    FrontierRoundStats,
    FrontierSweepPolicy,
)
from aichiver.packages.layout import default_package_layout
from aichiver.packages.frontend.service import FrontendRuntime
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.routing import RouteReader
from aichiver.packages.factory import (
    HostResources, build_apex_throttle, build_host_resources, production_environment_factory,
)
from aichiver.packages.source.current import CurrentReleaseReader
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore

if TYPE_CHECKING:
    from aichiver.authoring.review_preview import CandidatePreviewManager
    from aichiver.authoring.service import AuthoringService
    from aichiver.packages.console.service import SiteAiConsoleService
    from aichiver.authoring.jobs import WorkflowService

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class AppResources:
    engine: Engine
    session_factory: Callable[[], Session]
    leadership: CoordinatorLeadership
    package_runtime: PackageRuntime
    frontend_runtime: FrontendRuntime
    frontier_runner: FrontierRunner
    periodic_runner: PeriodicTaskRunner
    capture_requests: CaptureRequestRunner
    learning: CoordinatorLearningRuntime
    authoring: AuthoringService
    authoring_preflight: dict[str, object]
    workflow: WorkflowService
    console: SiteAiConsoleService
    coordinator: ResidentCoordinator
    script_resources: HostResources
    topic_review: TopicReviewService
    label_sampler: LabelSampler | None = None
    keyword_matcher: TopicKeywordMatcherRuntime | None = None
    topic_page_label_provider: LLMPageLabelProvider | None = None
    console_only: bool = False
    candidate_previews: CandidatePreviewManager | None = None
    # Display-only operator counts; never consulted by a decision path.
    display_counts: DisplayCountsCache = field(default_factory=DisplayCountsCache)
    _closed: bool = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        failures: list[BaseException] = []
        # Signal both schedulers before stopping package calls. Their threads may
        # wait on those calls or an authoring drain, so join only afterwards.
        # Leadership stays held until resource cleanup has finished.
        cleanups = [
            self.coordinator.request_stop, self.workflow.request_stop,
        ]
        if self.label_sampler is not None:
            cleanups.append(self.label_sampler.request_stop)
        if self.topic_page_label_provider is not None:
            cleanups.append(self.topic_page_label_provider.close)
        if self.candidate_previews is not None:
            cleanups.append(self.candidate_previews.close)
        cleanups.extend([
            self.package_runtime.close, self.coordinator.stop, self.workflow.close,
            self.authoring.close,
        ])
        if self.label_sampler is not None:
            cleanups.append(self.label_sampler.close)
        cleanups.extend([
            self.learning.close, self.script_resources.close, self.leadership.close, self.engine.dispose,
        ])
        for close in cleanups:
            try:
                close()
            except BaseException as failure:
                failures.append(failure)
        if failures:
            raise BaseExceptionGroup("Application shutdown failed", failures)

    def status_snapshot(self) -> dict[str, object]:
        return {
            "console_only": self.console_only,
            "package_runtime": self.package_runtime.status_snapshot(),
            "coordinator": self.coordinator.status_snapshot(),
            "learning": self.learning.status_snapshot(),
        }


def build_app_resources(settings: Settings | None = None) -> AppResources:
    """Called once by serve startup, after parsing the deployment settings."""
    from aichiver.authoring.factory import build_authoring_service
    from aichiver.infra.process.resources import settle_all_authoring_cgroups
    from aichiver.authoring.jobs import WorkflowService
    from aichiver.packages.console.service import SiteAiConsoleService

    settings = settings or get_settings()
    require_single_worker()
    with ExitStack() as cleanup:
        engine, sessions = build_session_factory(
            settings.database_url, owner_role=settings.database_owner_role,
        )
        cleanup.callback(engine.dispose)
        leadership = CoordinatorLeadership.acquire(sessions)
        cleanup.callback(leadership.close)
        authoring_cgroups = Path(settings.site_ai_authoring_cgroup_root).expanduser()
        if authoring_cgroups.exists():
            settle_all_authoring_cgroups(
                authoring_cgroups,
                deadline=monotonic() + settings.site_ai_authoring_cleanup_seconds,
            )

        layout = default_package_layout(settings)
        layout.ensure_directories()
        repository = PackageRepository(layout)
        repository.ensure()
        exports = CommitExportStore(layout, repository)
        workspaces = CandidateWorkspaceStore(layout)
        current = CurrentReleaseReader(layout, exports, sessions)
        try:
            topic_profile = load_topic_profile(settings)
        except (OSError, ValueError) as exc:
            topic_profile = exc
            _LOG.exception("Topic profile unavailable")
        reference = None
        if settings.topic_reference_path:
            try:
                reference = load_reference_sample(settings.topic_reference_path)
            except Exception:
                reference = None
                _LOG.exception("Reference sample unavailable; falling back to online reservoir")
        keyword_matcher = None
        if isinstance(topic_profile, TopicProfile):
            try:
                keyword_matcher = TopicKeywordMatcherRuntime(
                    topic_profile,
                    reference_texts=() if reference is None else reference.texts,
                    checkpoint_path=Path(settings.learning_checkpoint_dir) / "lexicon.json",
                )
            except Exception:
                _LOG.exception("Keyword matcher unavailable")

        script_resources = build_host_resources(session_factory=sessions, layout=layout, settings=settings)
        cleanup.callback(script_resources.close)
        topic_review = TopicReviewService(storage=script_resources.storage)
        if keyword_matcher is not None:
            topic_review.bind_term_label(keyword_matcher.observe_term_label)

        learning = build_coordinator_learning_runtime(
            checkpoint_dir=settings.learning_checkpoint_dir,
            checkpoint_every_updates=settings.learning_checkpoint_every_updates,
            encoder_dir=settings.page_encoder_dir,
            reference=reference,
            keyword_matcher=keyword_matcher,
        )
        cleanup.callback(learning.close)
        throttle = build_apex_throttle(engine, settings)
        runtime = PackageRuntime(
            current.current,
            route_reader=RouteReader(sessions),
            failure_handler=runtime_failure_handler(sessions),
            environment_factory=production_environment_factory(
                script_resources, learning=learning, throttle=throttle,
            ),
            pycache=layout.pycache,
            diagnostics_path=layout.pycache.parent / "runtime-diagnostics.jsonl",
        )
        cleanup.callback(runtime.close)
        frontier = FrontierRunner(
            package_runtime=runtime, session_factory=sessions, leadership=leadership,
            min_sweep_interval_seconds=settings.sweep_min_round_interval_seconds,
            **_frontier_policy(learning.policy),
        )
        periodic = PeriodicTaskRunner(package_runtime=runtime, leadership=leadership)
        capture_requests = CaptureRequestRunner(runtime)
        with sessions() as db:
            capture_requests.recover(db)
        frontend_storage = FrontendReleaseStorage(layout.frontend_releases)
        frontend = FrontendRuntime(
            package_zero=current.package_zero(), storage=frontend_storage,
        )

        authoring, preflight = build_authoring_service(
            session_scope=sessions, exports=exports, layout=layout, settings=settings,
            topic_profile=topic_profile,
        )
        cleanup.callback(authoring.close)
        page_label_provider = None
        if keyword_matcher is not None:
            page_label_provider = LLMPageLabelProvider(
                vocabulary=keyword_matcher.base_snapshot,
                authoring_cgroup_root=authoring_cgroups,
                executor=authoring.executor,
                concurrency=lambda: authoring.executor.policy().concurrency.labeling,
                usage_log=layout.state_root / "label-usage.jsonl",
            )
            cleanup.callback(page_label_provider.close)
            if settings.console_only:
                page_label_provider.close()
        label_sampler = None
        if learning.enabled and page_label_provider is not None and not settings.console_only:
            label_sampler = LabelSampler(
                learning=learning, review=topic_review, sessions=sessions, provider=page_label_provider,
                policy=learning.policy.labeling,
                checkpoint_path=Path(settings.learning_checkpoint_dir) / "sampling.json",
            )

            def close_sampler_on_startup_failure() -> None:
                label_sampler.request_stop()
                try:
                    page_label_provider.close()
                finally:
                    label_sampler.close()

            cleanup.callback(close_sampler_on_startup_failure)
            learning.bind_page_observer(label_sampler.offer, status=label_sampler.status_snapshot)
        topic_review.bind_online_label(learning.record_page_label)
        from aichiver.authoring.review_preview import CandidatePreviewManager
        previews = CandidatePreviewManager(root=authoring.audit_root / "review-previews", settings=settings, sessions=sessions)
        cleanup.callback(previews.close)
        workflow = WorkflowService(
            session_scope=sessions, package_runtime=runtime, workspaces=workspaces,
            repository=repository, exports=exports, frontend_storage=frontend_storage,
            generator=authoring,
            execution_policy=lambda: authoring.executor.policy(),
            candidate_validator=previews.validate,
            queue_capacity=settings.site_ai_llm_queue_capacity,
            queue_low_watermark=settings.site_ai_llm_queue_low_watermark,
            sweep_batch_size=settings.site_ai_llm_sweep_batch_size,
        )
        cleanup.callback(workflow.close)
        console = SiteAiConsoleService(layout=layout, exports=exports, workflow=workflow)
        pool = CrawlPool(
            frontier, session_factory=sessions, workers=settings.crawl_workers,
            periodic_runner=periodic, periodic_workers=settings.periodic_workers,
            capture_requests=capture_requests,
        )
        coordinator = ResidentCoordinator(
            pool, workflow,
            background_crawl_enabled=settings.background_crawl_enabled,
            runtime_failure_flush=lambda: enqueue_due_package_zero_failures(sessions),
            runtime_failure_delay=lambda: package_zero_failure_delay(sessions),
        )
        resources = AppResources(
            engine=engine, session_factory=sessions, leadership=leadership,
            package_runtime=runtime, frontend_runtime=frontend, frontier_runner=frontier, periodic_runner=periodic,
            capture_requests=capture_requests,
            learning=learning, authoring=authoring, authoring_preflight=preflight,
            workflow=workflow, console=console, coordinator=coordinator,
            keyword_matcher=keyword_matcher,
            label_sampler=label_sampler,
            topic_page_label_provider=page_label_provider,
            script_resources=script_resources,
            topic_review=topic_review,
            console_only=settings.console_only,
            candidate_previews=previews,
        )
        cleanup.pop_all()
        return resources


def create_serve_application(
    *, resources_factory: Callable[[], AppResources] = build_app_resources,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        build = asyncio.create_task(asyncio.to_thread(resources_factory))
        try:
            resources = await asyncio.shield(build)
        except asyncio.CancelledError:
            resources = await _settle(build)
            await _settle(asyncio.create_task(asyncio.to_thread(resources.close)))
            raise
        application.state.resources = resources
        try:
            if resources.console_only:
                resources.coordinator.request_stop()
                resources.workflow.request_stop()
            else:
                resources.coordinator.start()
            yield
        finally:
            close = asyncio.create_task(asyncio.to_thread(resources.close))
            try:
                await asyncio.shield(close)
            except asyncio.CancelledError:
                await _settle(close)
                raise
            finally:
                application.state.resources = None

    return create_app(lifespan=lifespan)


async def _settle(task: asyncio.Task):
    """Finish an owned resource operation before cancellation can drop it."""
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()


def _frontier_policy(policy: TopicLearningPolicy | None) -> dict[str, object]:
    """Frontier runner keywords; without a policy every URL is fetched and recrawled."""
    if policy is None:
        return {}
    sweep = policy.sweep
    urgency_parameters = UrgencyParameters(
        urgency_max=URGENCY_MAX, interest_floor=sweep.interest_floor,
        base_interval_seconds=sweep.base_interval_seconds,
        completion_exponent=sweep.completion_exponent, urgency_scale=sweep.urgency_scale,
    )
    threshold_parameters = ThresholdParameters(
        threshold_min=sweep.threshold_min, urgency_max=URGENCY_MAX,
        target_fraction=sweep.target_fraction, adapt_rate=sweep.adapt_rate,
        deadband=sweep.deadband, min_change_factor=sweep.min_change_factor,
        max_change_factor=sweep.max_change_factor,
    )

    def urgency(facts: UrlUrgencyState) -> int:
        return fetch_urgency(facts, urgency_parameters)

    def next_threshold(stats: FrontierRoundStats) -> int:
        return RoundThresholdController(
            threshold_round=stats.threshold_round, recovered_round=stats.recovered_round,
            considered_count=stats.considered_count, selected_count=stats.selected_count,
        ).next_threshold(threshold_parameters)

    return {
        "sweep_policy": FrontierSweepPolicy(
            urgency_policy_state=sweep.exact_state, threshold_initial=sweep.threshold_initial,
            fetch_urgency=urgency, next_threshold=next_threshold,
        ),
        "new_lane_restart_seconds": policy.frontier.new_lane_restart_seconds,
        "recrawl_share": policy.frontier.recrawl_share,
    }


app = create_serve_application()

__all__ = ["AppResources", "app", "build_app_resources", "create_serve_application"]
