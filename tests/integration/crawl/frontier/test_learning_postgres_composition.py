"""Real resident package, PostgreSQL frontier and page-model composition."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from sqlalchemy.orm import Session, sessionmaker

from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.crawl.frontier.runner import FrontierRunner
from aichiver.crawl.learning.runtime import CoordinatorLearningRuntime
from aichiver.db.models import GetUrlState, SiteAiAuthoringPolicy, SiteAiPackage
from aichiver.db.enums import LabelArm
from aichiver.db.models.frontier import FRONTIER_RANK_ADMITTED, FRONTIER_RANK_HOP, FRONTIER_RANK_TRUSTED
from aichiver.db.url_persistence import find_get_url_by_identity, get_or_create_url
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient
from aichiver.learning.page_model import ModelParameters, PageModel
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.learning.reference import ReferenceSample
from aichiver.packages.environment import ProductionRunEnvironment
from aichiver.packages.factory import apex_quota_reservation
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot
from tests.helpers.crawl import HeldLeadership

pytestmark = pytest.mark.integration

_ROUTER = """
from site_package_sdk import DiscoveredLinkReference, LearningPrediction, ProcessUrlResult, learning, urls

PAGE = (
    "<main><p>Rosarium notes describe the characters and their school in readable detail, "
    "with chapter summaries and a list of the people who appear in each volume.</p></main>"
)


class Site:
    def can_admit_url(self, url):
        return True

    def process_url(self, request):
        if request.url.endswith('-source'):
            stem = request.url[:-7]
            urls.submit_discovered((
                DiscoveredLinkReference(stem + '-mid', source=LearningPrediction(0.01, 0.999)),
                DiscoveredLinkReference(stem + '-top', source=LearningPrediction(0.5, 0.9)),
                DiscoveredLinkReference(stem + '-low', source=LearningPrediction(0.01, 0.6)),
            ))
            if request.url.endswith('/rollback-source'):
                raise RuntimeError('rollback after URL persistence')
            if request.url.endswith('/deferred-source'):
                return ProcessUrlResult.deferred('later', retry_after_seconds=30)
            if request.url.endswith('/skipped-source'):
                return ProcessUrlResult.skipped('not_needed')
        if request.url.endswith('/page'):
            urls.stage_page_prediction(learning.predict_page(PAGE))
        if request.url.endswith('/suppress'):
            urls.suppress(request.url_id, 'package_blocked')
        return ProcessUrlResult.completed()

SITE = Site()

def select(url, function_name, kwargs):
    return getattr(SITE, function_name)(**kwargs)
"""


class _Encoder:
    dimension = 4

    def encode(self, text: str) -> np.ndarray:
        vector = np.random.default_rng(sum(map(ord, text)) % 997).normal(size=self.dimension)
        return vector / np.linalg.norm(vector)


class _Draw:
    def __init__(self, value: float) -> None:
        self.value = value

    def random(self) -> float:
        return self.value


class _Environment(ProductionRunEnvironment):
    draw = 0.99

    def _context(self, *args):
        ctx, urls, source = super()._context(*args)
        urls._rng = _Draw(self.draw)
        return ctx, urls, source


class _PublicationFailure(_Environment):
    def _publish_discovery(self, urls, source_url_id):
        raise OSError("post-commit discovery publication failed")


class _CommitAckLost(Session):
    def commit(self):
        super().commit()
        raise OSError("COMMIT acknowledgement lost")


def _no_network(_request):
    raise AssertionError("this package must not fetch")


def _transport_timeout(request):
    raise httpx.ConnectTimeout("transport timeout", request=request)


def _no_storage():
    raise AssertionError("this package must not store artifact bytes")


def _learning(root, *, enabled: bool) -> CoordinatorLearningRuntime:
    policy = load_topic_learning_policy() if enabled else None
    parameters = ModelParameters(
        prior_intercept=-2.0, prior_keyword_weight=1.0, intercept_variance=4.0, weight_variance_total=4.0,
    )
    reference = ReferenceSample(
        np.random.default_rng(0).normal(size=(100, _Encoder.dimension)).astype(np.float32),
        ("ordinary page text",) * 100,
    )
    arms = tuple(arm.name.lower() for arm in LabelArm)
    return CoordinatorLearningRuntime(
        policy=policy, encoder=_Encoder() if enabled else None,
        model=PageModel(_Encoder.dimension, parameters, arms, reference=reference) if enabled else None,
        checkpoint_path=root / "models" / "page-model.npz", checkpoint_every_updates=10_000,
    )


@contextmanager
def _deployment(engine, factory, root, *, learning_enabled=True, draw=0.99, **faults):
    source = root / "source"
    source.mkdir()
    (source / "router.py").write_text(faults.get("router", _ROUTER), encoding="utf-8")
    snapshot = RuntimeSnapshot(0, source, "frontier-test-commit")
    learning = _learning(root, enabled=learning_enabled)
    outcomes = iter(faults.get("transport_outcomes", ()))

    def transport(request):
        if "transport" in faults:
            return faults["transport"](request)
        if "transport_outcomes" not in faults:
            return (_transport_timeout if faults.get("transport_failure") else _no_network)(request)
        if next(outcomes) == "success":
            return httpx.Response(200, stream=httpx.ByteStream(b"ok"), request=request)
        return _transport_timeout(request)

    raw_http = httpx.Client(transport=httpx.MockTransport(transport))
    layout = PackageLayout(root / "state", source)
    layout.ensure_directories()
    session_class = faults.get("session_class") or (_CommitAckLost if faults.get("lose_commit_ack") else Session)
    http, browser = DirectHttpClient(raw_http), DirectBrowserClient()
    storage = faults.get("storage") or SimpleNamespace(put_bytes=_no_storage, get_bytes=_no_storage)
    # Mock transport outcomes, not quota exhaustion, drive these tests.
    reserve_http = apex_quota_reservation(PostgresApexThrottle(engine=engine, windows=((60, 1_000),)))
    environment = type("Environment", (_PublicationFailure if faults.get("publication_failure") else _Environment,),
                       {"draw": draw})

    def build_environment(snapshot, runtime):
        return environment(
            snapshot, runtime=runtime, learning=learning, reserve_http=reserve_http,
            session_factory=sessionmaker(engine, expire_on_commit=False, class_=session_class),
            layout=layout, http=http, browser=browser, storage=storage,
        )

    runtime = PackageRuntime(
        lambda _package_id: snapshot, environment_factory=build_environment,
        pycache=root / "pycache", startup_timeout=10.0, default_timeout=10.0,
    )
    runner = FrontierRunner(
        package_runtime=runtime, session_factory=factory, leadership=HeldLeadership(),
        batch_size=16, flush_every=1, min_sweep_interval_seconds=3_600,
        # Rescan the new lane on every reservation so fresh discoveries are visible at once.
        new_lane_restart_seconds=0.0,
    )
    try:
        yield runner, learning, runtime
    finally:
        runtime.close()
        browser.close()
        http.close()
        raw_http.close()
        learning.close()


def _seed_urls(factory, *urls):
    with factory() as db:
        if db.get(SiteAiPackage, 0) is None:
            db.add(SiteAiPackage(id=0))
            db.flush()
        if db.get(SiteAiAuthoringPolicy, 1) is None:
            db.add(SiteAiAuthoringPolicy(
                id=1, success_weight=1, failure_weight=1,
                thresholds=[], global_notes_auto=False,
            ))
            db.flush()
        rows = tuple(get_or_create_url(db, url) for url in urls)
        db.commit()
        return tuple(row.id for row in rows)


def _url_id(db, url: str) -> int | None:
    row = find_get_url_by_identity(db, url)
    return None if row is None else row.id


def _drain(runner, db) -> list[int]:
    selected = []
    while (selection := runner.reserve_next(db)) is not None:
        selected.append(selection.url_id)
    return selected


@pytest.mark.parametrize("outcome", ("completed", "skipped", "deferred"))
def test_committed_discovery_is_ranked_by_its_source_page_and_prunes_ordinary_parents(
    postgres_database_engine, postgres_session_factory, tmp_path, outcome,
):
    base = f"https://learning.example/{outcome}"
    source_id, ordinary_id = _seed_urls(postgres_session_factory, f"{base}-source", "https://learning.example/ordinary")
    with _deployment(postgres_database_engine, postgres_session_factory, tmp_path) as (runner, learning, runtime):
        with postgres_session_factory() as db:
            selected = runner.reserve_next(db)
            assert selected is not None and selected.url_id == source_id
            assert runner.execute(db, selected)["status"] == outcome
        with postgres_session_factory() as db:
            top_id, mid_id = _url_id(db, f"{base}-top"), _url_id(db, f"{base}-mid")
            assert _url_id(db, f"{base}-low") is None
            top, mid = db.get(GetUrlState, top_id), db.get(GetUrlState, mid_id)
            assert (top.frontier_rank, top.best_parent_pct, top.admission_propensity) == (
                FRONTIER_RANK_TRUSTED, 900, 1000,
            )
            assert (mid.frontier_rank, mid.best_parent_pct) == (FRONTIER_RANK_ADMITTED, 999)
            # Links of trusted pages first, then of admitted pages, then the earlier seed.
            assert _drain(runner, db) == [top_id, mid_id, ordinary_id]
        assert learning.frontier_decision_counts() == {"trusted": 1, "percentile": 1, "pruned": 1}
        log = (learning.checkpoint_path.parent / "frontier-decisions.jsonl").read_text().splitlines()
        assert len(log) == 1
        assert runtime.status_snapshot()["active_count"] == 0


def test_random_admission_keeps_a_low_parent_link_with_its_propensity(
    postgres_database_engine, postgres_session_factory, tmp_path,
):
    _seed_urls(postgres_session_factory, "https://learning.example/random-source")
    with _deployment(postgres_database_engine, postgres_session_factory, tmp_path, draw=0.0) as (runner, learning, _):
        with postgres_session_factory() as db:
            assert runner.run_next(db)["status"] == "completed"
        with postgres_session_factory() as db:
            low = db.get(GetUrlState, _url_id(db, "https://learning.example/random-low"))
            assert (low.admitted, low.best_parent_pct, low.admission_propensity) == (True, 600, 10)
        assert learning.frontier_decision_counts()["random"] == 1


def test_disabled_learning_admits_every_page_link_in_discovery_order(
    postgres_database_engine, postgres_session_factory, tmp_path,
):
    _seed_urls(postgres_session_factory, "https://learning.example/plain-source")
    with _deployment(
        postgres_database_engine, postgres_session_factory, tmp_path, learning_enabled=False,
    ) as (runner, learning, _):
        with postgres_session_factory() as db:
            assert runner.run_next(db)["status"] == "completed"
        with postgres_session_factory() as db:
            ids = [_url_id(db, f"https://learning.example/plain-{name}") for name in ("mid", "top", "low")]
            states = [db.get(GetUrlState, url_id) for url_id in ids]
            assert all(state.admitted and state.frontier_rank == FRONTIER_RANK_HOP for state in states)
            assert _drain(runner, db) == sorted(ids)
        assert learning.frontier_decision_counts() == {"disabled": 3}


def test_staged_page_prediction_updates_the_page_score_and_percentile(
    postgres_database_engine, postgres_session_factory, tmp_path,
):
    url_id, = _seed_urls(postgres_session_factory, "https://learning.example/page")
    with _deployment(postgres_database_engine, postgres_session_factory, tmp_path) as (runner, _learning, _):
        with postgres_session_factory() as db:
            assert runner.run_next(db)["status"] == "completed"
        with postgres_session_factory() as db:
            state = db.get(GetUrlState, url_id)
            assert state.page_pct is not None and state.score > 0


def test_late_failure_preserves_submitted_urls(postgres_database_engine, postgres_session_factory, tmp_path):
    source_url = "https://learning.example/rollback-source"
    _seed_urls(postgres_session_factory, source_url)
    with _deployment(postgres_database_engine, postgres_session_factory, tmp_path) as (runner, learning, _):
        with postgres_session_factory() as db:
            result = runner.run_next(db)
            assert result["status"] == "failed", result
            assert "rollback after URL persistence" in result["error"]
        with postgres_session_factory() as db:
            target_id = _url_id(db, "https://learning.example/rollback-top")
            assert target_id is not None
            assert db.get(GetUrlState, target_id).last_processing_attempted_at is None
            state = db.get(GetUrlState, _url_id(db, source_url))
            assert state.processing_completed_count == 0
            assert state.processing_consecutive_failures == 1
            assert target_id in _drain(runner, db)
        assert learning.frontier_decision_counts() == {}


@pytest.mark.parametrize("fault", ("lose_commit_ack", "publication_failure"))
def test_lost_post_commit_ingress_leaves_durable_urls_for_the_new_lane(
    postgres_database_engine, postgres_session_factory, tmp_path, fault,
):
    source_id, = _seed_urls(postgres_session_factory, "https://learning.example/lost-source")
    with _deployment(
        postgres_database_engine, postgres_session_factory, tmp_path, **{fault: True},
    ) as (runner, _learning, runtime):
        with postgres_session_factory() as db:
            # A missing commit acknowledgement cannot be classified as a confirmed failure.
            expected = "settlement_failed" if fault == "lose_commit_ack" else "failed"
            assert runner.run_next(db)["status"] == expected
        with postgres_session_factory() as db:
            target_id = _url_id(db, "https://learning.example/lost-top")
            assert target_id is not None
            state = db.get(GetUrlState, source_id)
            assert state.processing_completed_count == 0
            assert state.processing_consecutive_failures == (0 if fault == "lose_commit_ack" else 1)
        restarted = FrontierRunner(
            package_runtime=runtime, session_factory=postgres_session_factory, leadership=HeldLeadership(),
        )
        with postgres_session_factory() as db:
            assert target_id in _drain(restarted, db)


def test_package_suppresses_its_current_url_in_the_committed_transaction(
    postgres_database_engine, postgres_session_factory, tmp_path,
):
    url_id, = _seed_urls(postgres_session_factory, "https://learning.example/suppress")
    with _deployment(postgres_database_engine, postgres_session_factory, tmp_path) as (runner, _learning, _):
        with postgres_session_factory() as db:
            result = runner.run_next(db)
            assert result["status"] == "completed", result
        with postgres_session_factory() as db:
            assert db.get(GetUrlState, url_id).suppression_reason == "package_blocked"
        assert not runner.prioritize(url_id)
