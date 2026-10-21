from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import aichiver.app as application
from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable
from aichiver.config import Settings
from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.authoring.llm import LLMConfig
from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.db.models import SiteAiPackage
from aichiver.learning.discovery.policy import LearningMode, load_topic_learning_policy
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime


class _Authoring:
    def __init__(self) -> None:
        self.closed = False
        self.llm_config = LLMConfig("codex", "fake-model", "low")
        self.executor = SceneExecutor(default_execution_policy)

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("mode", [LearningMode.DISABLED, LearningMode.SHADOW, LearningMode.TRAINING])
def test_application_owns_one_runtime_and_releases_runs_resources_and_leadership(
    postgres_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: LearningMode,
) -> None:
    project_root = Path(__file__).resolve().parents[2]
    layout = PackageLayout(
        state_root=tmp_path / "package-store",
        default_package_root=project_root / "scripts" / "site_packages" / "0",
    )
    with postgres_database_engine.connect() as connection:
        owner_role = connection.scalar(text("SELECT current_user"))
    with Session(postgres_database_engine) as db:  # bootstrap's Package 0 row; calls route through it
        db.add(SiteAiPackage(id=0))
        db.commit()
    settings = Settings(
        _env_file=None,
        database_url=postgres_database_engine.url.render_as_string(hide_password=False),
        database_owner_role=owner_role,
        local_artifact_root=str(tmp_path / "artifacts"),
        learning_checkpoint_dir=str(tmp_path / "learning"),
        site_ai_package_store_root=str(layout.state_root),
        site_ai_authoring_run_root=str(tmp_path / "authoring"),
        site_ai_authoring_cgroup_root=str(tmp_path / "authoring-cgroups"),
        crawl_workers=1,
        periodic_workers=0,
        tldextract_offline=True,
    )
    authoring: list[_Authoring] = []
    runtimes: list[PackageRuntime] = []
    profile = TopicProfile(
        canonical_name="River", aliases=(), transliterations=(), negative_terms=(),
        seed_urls=(TopicSeedUrl("https://example.com/"),), approved_terms=(),
    )
    lexicon_path = Path(settings.learning_checkpoint_dir) / "lexicon.json"
    matcher = TopicKeywordMatcherRuntime(profile, checkpoint_path=lexicon_path)
    matcher.review("watershed", "pin")
    refreshes = []
    refresh = TopicKeywordMatcherRuntime.refresh

    def restore(matcher):
        refreshes.append(matcher)
        return refresh(matcher)

    policy = replace(load_topic_learning_policy(), mode=mode)
    monkeypatch.setattr("aichiver.crawl.learning.runtime.load_topic_learning_policy", lambda _path: policy)
    monkeypatch.setattr(application, "load_topic_profile", lambda _settings: profile)
    monkeypatch.setattr(TopicKeywordMatcherRuntime, "refresh", restore)

    def build_authoring(**_kwargs):
        service = _Authoring()
        authoring.append(service)
        return service, {"status": "ready", "checks": {}, "reasons": []}

    def build_runtime(*args, **kwargs):
        runtime = PackageRuntime(*args, **kwargs)
        runtimes.append(runtime)
        return runtime

    monkeypatch.setattr(application, "default_package_layout", lambda _settings=None: layout)
    monkeypatch.setattr(application, "PackageRuntime", build_runtime)
    monkeypatch.setattr(
        "aichiver.authoring.factory.build_authoring_service", build_authoring
    )
    monkeypatch.setenv("AICHIVER_TLDEXTRACT_OFFLINE", "true")
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)

    resources = application.build_app_resources(settings)
    try:
        assert refreshes == [resources.keyword_matcher]
        assert resources.keyword_matcher.snapshot().domain_terms == ("watershed",)
        assert (resources.stream_learning is not None) is mode.updates
        assert resources.topic_page_label_provider is not None
        runtime = resources.package_runtime
        assert runtimes == [runtime]
        assert resources.frontier_runner.package_runtime is runtime
        assert resources.periodic_runner.package_runtime is runtime
        assert resources.frontend_runtime.package_runtime is runtime
        assert resources.workflow.package_runtime is runtime
        assert resources.coordinator.pool.runner is resources.frontier_runner
        assert resources.coordinator.workflow is resources.workflow
        resources.coordinator.start()

        url = "https://example.com/app-resource-check"
        assert runtime.call(
            0, "router", "can_admit_url", {"url": url}, url=url, timeout=15.0
        ) is True
        status = runtime.status_snapshot()
        assert status["active_count"] == 0
        assert status["runs"] == []
        assert resources.script_resources.session_factory is resources.session_factory

        with pytest.raises(CoordinatorLeadershipUnavailable, match="another"):
            application.build_app_resources(settings)
        assert runtimes == [runtime]
        assert len(authoring) == 1
        resources.leadership.assert_held()
    finally:
        resources.close()

    resources.close()
    assert (Path(settings.learning_checkpoint_dir) / "sampling.json").exists() is mode.updates
    assert authoring[0].closed
    assert not resources.coordinator.accepting
    assert resources.package_runtime.status_snapshot()["closed"] is True
    assert resources.package_runtime.status_snapshot()["active_count"] == 0
    with pytest.raises(CoordinatorLeadershipUnavailable, match="closed"):
        resources.leadership.assert_held()

    replacement = application.build_app_resources(settings)
    try:
        replacement.leadership.assert_held()
        assert refreshes == [resources.keyword_matcher, replacement.keyword_matcher]
        assert len(runtimes) == 2
        assert replacement.package_runtime is not runtime
    finally:
        replacement.close()
    assert all(service.closed for service in authoring)
