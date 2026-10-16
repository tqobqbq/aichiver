"""PostgreSQL and resident Cell proofs for the shared frontier queue."""

from __future__ import annotations

from types import SimpleNamespace

from contextlib import contextmanager
import json
from pathlib import Path

import httpx
import pytest
from tests.helpers.learning_features import page_features
from sqlalchemy.orm import Session, sessionmaker

from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.crawl.frontier.runner import FrontierRunner
from aichiver.crawl.learning.page_rewards import resolve_authoritative_page_rewards
from aichiver.crawl.learning.runtime import CoordinatorLearningRuntime
from aichiver.db.enums import PageLabelSource, TopicPageLabel
from aichiver.db.models import GetUrlState, SiteAiAuthoringPolicy, SiteAiPackage, TopicPageLabelRecord
from aichiver.learning.discovery.policy import topic_learning_policy_from_json
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import ModelFamilies
from aichiver.learning.topic.features import (
    PAGE_FEATURE_SCHEMA_VERSION, PageFeatureVector, encode_page_feature_vector,
)
from aichiver.crawl.blacklist import ApexBlacklist
from aichiver.packages.layout import PackageLayout
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.environment import ProductionRunEnvironment
from aichiver.packages.factory import apex_quota_reservation
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.db.url_persistence import find_get_url_by_identity, get_or_create_url


_ROUTER = """
from site_package_sdk import FeatureVector, HtmlLinkReference, ProcessUrlResult, learning, urls
from aichiver.learning.feature_keys import (
    HTML_LINK_FEATURE_FAMILY, PAGE_FEATURE_FAMILY, encode_feature_key,
)

LINK_FEATURES = FeatureVector(tuple(sorted(
    encode_feature_key(family=HTML_LINK_FEATURE_FAMILY, channel=0, value=value)
    for value in ("101", "211")
)))
PAGE_FEATURES = FeatureVector((
    encode_feature_key(family=PAGE_FEATURE_FAMILY, channel=0, value="307"),
))

class Site:
    def can_admit_url(self, url):
        return True

    def process_url(self, request):
        if request.url.endswith('-source'):
            target = request.url[:-7] + '-target'
            urls.submit_discovered_html((
                HtmlLinkReference(target, LINK_FEATURES),
            ))
            if request.url.endswith('/rollback-source'):
                raise RuntimeError('rollback after URL persistence')
            if request.url.endswith('/deferred-source'):
                return ProcessUrlResult.deferred('later', retry_after_seconds=30)
            if request.url.endswith('/skipped-source'):
                return ProcessUrlResult.skipped('not_needed')
        if request.url.endswith('-target'):
            prediction = learning.predict_page(PAGE_FEATURES)
            urls.stage_page_reward_observation(prediction)
            return ProcessUrlResult.completed()
        if request.url.endswith('/suppress'):
            urls.suppress(request.url_id, 'package_blocked')
        return ProcessUrlResult.completed()

SITE = Site()

def select(url, function_name, kwargs):
    return getattr(SITE, function_name)(**kwargs)
"""


class _Random:
    def random(self):
        return 0.0

    def randrange(self, stop):
        return 0


class _Environment(ProductionRunEnvironment):
    def _context(self, *args):
        ctx, urls, source = super()._context(*args)
        urls._rng = _Random()
        return ctx, urls, source


class _PublicationFailure(_Environment):
    def _publish_discovery(self, urls, source_url_id):
        raise OSError("post-commit discovery publication failed")


class _CommitAckLost(Session):
    def commit(self):
        super().commit()
        raise OSError("COMMIT acknowledgement lost")


def build_environment(snapshot, runtime, config):
    resources = config["resources"]
    environment = _PublicationFailure if config.get("publication_failure") else _Environment
    return environment(
        snapshot,
        runtime=runtime,
        learning=config["learning"],
        reserve_http=config["reserve_http"],
        session_factory=resources.session_factory,
        layout=resources.layout,
        http=resources.http,
        browser=resources.browser,
        storage=resources.storage,
        url_blacklist=ApexBlacklist(),
        page_rewards=resolve_authoritative_page_rewards,
    )


def _no_network(_request):
    raise AssertionError("this package must not fetch")


def _transport_timeout(request):
    raise httpx.ConnectTimeout("transport timeout", request=request)


def _no_storage():
    raise AssertionError("this package must not store artifact bytes")


@contextmanager
def _deployment(engine, factory, root, *, probability=0.5, mode="training", **faults):
    source = root / "source"
    source.mkdir()
    (source / "router.py").write_text(_ROUTER, encoding="utf-8")
    snapshot = RuntimeSnapshot(0, source, "frontier-test-commit")
    # Override the test's probability explicitly; it is independent of the
    # deployment's chosen default and remains strictly below one.
    policy_data = json.loads(Path("config/topic-learning-policy.json").read_text())
    policy_data["mode"] = mode
    policy_data["fast_feedback"] = {
        "fast_feedback_probability": probability,
        "uniform_exploration_probability": 0.0,
    }
    policy = topic_learning_policy_from_json(policy_data)
    learning = CoordinatorLearningRuntime(
        policy=policy,
        checkpoint_store=None if mode == "disabled" else FamilyCheckpointStore(root / "models"),
        families=None if mode == "disabled" else ModelFamilies.fresh(),
        checkpoint_every_updates=10_000,
    )
    outcomes = iter(faults.get("transport_outcomes", ()))

    def transport(request):
        if "transport_outcomes" not in faults:
            return (_transport_timeout if faults.get("transport_failure") else _no_network)(request)
        if next(outcomes) == "success":
            return httpx.Response(200, content=b"ok", request=request)
        return _transport_timeout(request)

    raw_http = httpx.Client(transport=httpx.MockTransport(transport))
    layout = PackageLayout(root / "state", source)
    layout.ensure_directories()
    resources = SimpleNamespace(
        engine=engine,
        session_factory=sessionmaker(
            engine,
            expire_on_commit=False,
            class_=_CommitAckLost if faults.get("lose_commit_ack") else Session,
        ),
        layout=layout,
        http=DirectHttpClient(raw_http),
        browser=DirectBrowserClient(),
        storage=SimpleNamespace(put_bytes=_no_storage, get_bytes=_no_storage),
    )
    config = {
        "resources": resources,
        "learning": learning,
        # Mock transport outcomes, not quota exhaustion, drive these tests.
        "reserve_http": apex_quota_reservation(
            PostgresApexThrottle(engine=engine, windows=((60, 1_000),))
        ),
        **faults,
    }
    runtime = PackageRuntime(
        lambda _package_id: snapshot,
        environment_factory=lambda source, runtime: build_environment(source, runtime, config),
        pycache=root / "pycache",
        startup_timeout=10.0,
        default_timeout=10.0,
    )
    runner = FrontierRunner(
        package_runtime=runtime,
        session_factory=factory,
        fast_feedback=learning,
        batch_size=16,
        flush_every=1,
        min_sweep_interval_seconds=3_600,
    )
    try:
        yield runner, learning, runtime
    finally:
        runtime.close()
        resources.browser.close()
        resources.http.close()
        raw_http.close()
        learning.close()


def _seed_urls(factory, *urls):
    with factory() as db:
        if db.get(SiteAiPackage, 0) is None:
            db.add(SiteAiPackage(id=0, is_active=True))
            db.flush()
        if db.get(SiteAiAuthoringPolicy, 1) is None:
            db.add(SiteAiAuthoringPolicy(
                id=1, success_weight=1, failure_weight=1,
                thresholds="", global_notes_auto=False,
            ))
            db.flush()
        rows = tuple(get_or_create_url(db, url) for url in urls)
        db.commit()
        return tuple(row.id for row in rows)


def _add_human_label(db: Session, url_id: int) -> None:
    vector = PageFeatureVector(
        schema_version=PAGE_FEATURE_SCHEMA_VERSION,
        indices=page_features(3, 7),
        readable_char_count=120,
        token_count=24,
        truncated=False,
    )
    db.add(
        TopicPageLabelRecord(
            url_id=url_id,
            label=TopicPageLabel.STRONG,
            feature_blob=encode_page_feature_vector(vector),
            confidence=1.0,
            source=PageLabelSource.HUMAN,
            provider="postgres-integration",
            model=None,
            prompt_version="postgres-proof-v1",
            reason_codes_json=["authoritative-proof"],
            evidence_json=[],
        )
    )



@pytest.mark.parametrize("outcome", ("completed", "skipped", "deferred"))
def test_known_commit_prepends_persisted_discovery_then_trains_its_own_result(
    postgres_database_engine, postgres_session_factory, tmp_path, outcome,
):
    source_url = f"https://learning.example/{outcome}-source"
    target_url = f"https://learning.example/{outcome}-target"
    source_id, ordinary_id = _seed_urls(
        postgres_session_factory, source_url, "https://learning.example/ordinary",
    )
    with _deployment(postgres_database_engine, postgres_session_factory, tmp_path) as (runner, learning, runtime):
        with postgres_session_factory() as db:
            selected = runner.reserve_next(db)
            assert selected is not None and selected.url_id == source_id
            result = runner.execute(db, selected)
            assert result["status"] == outcome, result
        with postgres_session_factory() as db:
            target = find_get_url_by_identity(db, target_url)
            assert target is not None
            target_id = target.id
            assert target_id > runner.status()["fixed_tail"]
            _add_human_label(db, target_id)
            db.commit()
        assert set(learning._fast_tickets) == {target_id}
        assert learning.families.html_link_direct.update_counter == 0
        with postgres_session_factory() as db:
            target = runner.reserve_next(db)
            assert target.url_id == target_id
            assert runner.execute(db, target)["status"] == "completed"
            ordinary = runner.reserve_next(db)
            assert ordinary.url_id == ordinary_id
        assert learning.families.html_link_direct.update_counter == 1
        assert learning._fast_tickets == {}
        assert runtime.status_snapshot()["active_count"] == 0
        with postgres_session_factory() as db:
            state = db.get(GetUrlState, target_id)
            assert state.processing_completed_count == 1
            assert state.last_processing_success_at is not None


@pytest.mark.parametrize("mode", ("disabled", "shadow"))
def test_known_commit_fast_uses_the_same_queue_without_training(
    postgres_database_engine, postgres_session_factory, tmp_path, mode,
):
    source_id, ordinary_id = _seed_urls(
        postgres_session_factory,
        "https://learning.example/fast-source",
        "https://learning.example/ordinary",
    )
    with _deployment(
        postgres_database_engine, postgres_session_factory, tmp_path, mode=mode,
    ) as (runner, learning, _runtime):
        with postgres_session_factory() as db:
            assert runner.run_next(db)["url_id"] == source_id
            target = find_get_url_by_identity(db, "https://learning.example/fast-target")
            target_id = target.id
            assert runner.reserve_next(db).url_id == target_id
            assert runner.reserve_next(db).url_id == ordinary_id
        assert learning._fast_tickets == {}
        if learning.families is not None:
            assert all(family.update_counter == 0 for family in learning.families.all())


def test_rollback_discards_url_writes_and_never_prepends(
    postgres_database_engine, postgres_session_factory, tmp_path,
):
    source_url = "https://learning.example/rollback-source"
    _seed_urls(postgres_session_factory, source_url)
    with _deployment(postgres_database_engine, postgres_session_factory, tmp_path) as (runner, learning, _runtime):
        with postgres_session_factory() as db:
            result = runner.run_next(db)
            assert result["status"] == "failed", result
            assert "rollback after URL persistence" in result["error"]
        assert learning._fast_tickets == {}
        assert runner.status()["queue_size"] == 0
        with postgres_session_factory() as db:
            assert find_get_url_by_identity(db, "https://learning.example/rollback-target") is None
            source = find_get_url_by_identity(db, source_url)
            state = db.get(GetUrlState, source.id)
            assert state.processing_completed_count == 0
            assert state.processing_consecutive_failures == 1


@pytest.mark.parametrize("fault", ("lose_commit_ack", "publication_failure"))
def test_lost_post_commit_ingress_leaves_durable_url_for_a_fresh_id_scan(
    postgres_database_engine, postgres_session_factory, tmp_path, fault,
):
    source_id, = _seed_urls(postgres_session_factory, "https://learning.example/lost-source")
    with _deployment(
        postgres_database_engine, postgres_session_factory, tmp_path, **{fault: True},
    ) as (runner, learning, runtime):
        with postgres_session_factory() as db:
            assert runner.run_next(db)["status"] == "failed"
        assert learning._fast_tickets == {}
        assert runner.status()["queue_size"] == 0
        with postgres_session_factory() as db:
            target = find_get_url_by_identity(db, "https://learning.example/lost-target")
            assert target is not None
            target_id = target.id
            assert target_id > runner.status()["fixed_tail"]
            state = db.get(GetUrlState, source_id)
            assert state.processing_completed_count == 0
            assert state.processing_consecutive_failures == 1
        restarted = FrontierRunner(
            package_runtime=runtime, session_factory=postgres_session_factory,
            min_sweep_interval_seconds=0,
        )
        with postgres_session_factory() as db:
            assert restarted.reserve_next(db) is None  # confirmed rollover
            queued = []
            while (selection := restarted.reserve_next(db)) is not None:
                queued.append(selection.url_id)
        assert target_id in queued


def test_probability_zero_persists_discoveries_without_fast_ingress(
    postgres_database_engine, postgres_session_factory, tmp_path,
):
    _seed_urls(postgres_session_factory, "https://learning.example/zero-source")
    with _deployment(
        postgres_database_engine, postgres_session_factory, tmp_path, probability=0,
    ) as (runner, learning, _runtime):
        with postgres_session_factory() as db:
            result = runner.run_next(db)
            assert result["status"] == "completed", result
        with postgres_session_factory() as db:
            assert find_get_url_by_identity(db, "https://learning.example/zero-target") is not None
        assert runner.status()["queue_size"] == 0
        assert learning._fast_tickets == {}


def test_package_suppresses_its_current_url_in_the_committed_transaction(
    postgres_database_engine, postgres_session_factory, tmp_path,
):
    url_id, = _seed_urls(postgres_session_factory, "https://learning.example/suppress")
    with _deployment(postgres_database_engine, postgres_session_factory, tmp_path) as (runner, _learning, _runtime):
        with postgres_session_factory() as db:
            result = runner.run_next(db)
            assert result["status"] == "completed", result
        with postgres_session_factory() as db:
            state = db.get(GetUrlState, url_id)
            assert state.suppression_reason == "package_blocked"
        assert not runner.enqueue_fast(url_id)
