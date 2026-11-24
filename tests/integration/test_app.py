from __future__ import annotations

import json
from dataclasses import replace
import math
from pathlib import Path

import numpy as np
import pytest
from site_package_sdk import FetchedResponse
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import aichiver.app as application
from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable
from aichiver.config import Settings
from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.authoring.llm import LLMConfig
from aichiver.crawl.frontier.state import RECRAWL_ALL_POLICY
from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.crawl.learning.providers import PageLabelChoice
from aichiver.db.enums import PageDiscoveryLabel
from aichiver.db.models import GetUrl, GetUrlState, SiteAiPackage
from aichiver.learning.policy import PolicyError, load_topic_learning_policy
from aichiver.learning.reference import ReferenceSample
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl
from aichiver.packages.context.archive import DirectArchive
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime


class _Authoring:
    def __init__(self) -> None:
        self.closed = False
        self.llm_config = LLMConfig("codex", "fake-model", "low")
        self.executor = SceneExecutor(default_execution_policy)

    def close(self) -> None:
        self.closed = True


class _Encoder:
    """Stands in for the 500 MB static model; the encoder has its own smoke test."""

    dimension = 4

    def __init__(self, model_dir) -> None:
        pass

    def raw_features(self, text: str, keyword_score: float) -> np.ndarray:
        vector = np.random.default_rng(len(text)).normal(size=self.dimension)
        return np.append(vector, 3.0 * math.log1p(keyword_score))


@pytest.mark.parametrize("learning_state,rejected_lexicon,console_only", [
    ("enabled", False, False),
    pytest.param("invalid-policy", False, False, id="invalid-policy"),
    pytest.param("missing-encoder", False, False, id="missing-encoder"),
    pytest.param("enabled", True, False, id="rejected-lexicon"),
    pytest.param("enabled", False, True, id="console-only"),
])
def test_application_owns_one_runtime_and_releases_runs_resources_and_leadership(
    postgres_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    learning_state: str,
    rejected_lexicon: bool,
    console_only: bool,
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
    reference = ReferenceSample(
        np.random.default_rng(0).normal(size=(8, _Encoder.dimension)),
        tuple(f"ordinary page {index} about weather and travel" for index in range(8)),
    )
    reference.save(tmp_path / "reference.npz")
    settings = Settings(
        _env_file=None,
        topic_reference_path=str(tmp_path / "reference.npz"),
        database_url=postgres_database_engine.url.render_as_string(hide_password=False),
        database_owner_role=owner_role,
        local_artifact_root=str(tmp_path / "artifacts"),
        learning_checkpoint_dir=str(tmp_path / "learning"),
        site_ai_package_store_root=str(layout.state_root),
        site_ai_authoring_run_root=str(tmp_path / "authoring"),
        site_ai_authoring_cgroup_root=str(tmp_path / "authoring-cgroups"),
        crawl_workers=1,
        periodic_workers=0,
        background_crawl_enabled=False,
        console_only=console_only,
        tldextract_offline=True,
        # Missing model files disable learning without blocking startup.
        page_encoder_dir=str(tmp_path / "no-encoder"),
    )
    authoring: list[_Authoring] = []
    runtimes: list[PackageRuntime] = []
    profile = TopicProfile(
        canonical_name="River", aliases=(), transliterations=(), negative_terms=(),
        seed_urls=(TopicSeedUrl("https://example.com/"),), approved_terms=(),
    )
    lexicon_path = Path(settings.learning_checkpoint_dir) / "lexicon.json"
    saved_profile = replace(profile, canonical_name="Mountain") if rejected_lexicon else profile
    matcher = TopicKeywordMatcherRuntime(saved_profile, reference_texts=reference.texts, checkpoint_path=lexicon_path)
    matcher.review("watershed", "pin")
    saved_lexicon = lexicon_path.read_bytes()
    refreshes = []
    refresh = TopicKeywordMatcherRuntime.refresh

    def restore(matcher):
        refreshes.append(matcher)
        return refresh(matcher)

    invalid_policy_path = tmp_path / "invalid-policy.json"
    invalid_policy_path.write_text("{", encoding="utf-8")
    policy_reads = []

    def read_policy(path):
        policy_reads.append(path)
        return load_topic_learning_policy(invalid_policy_path if learning_state == "invalid-policy" else None)

    monkeypatch.setattr("aichiver.crawl.learning.runtime.load_topic_learning_policy", read_policy)
    if learning_state != "missing-encoder":
        monkeypatch.setattr("aichiver.crawl.learning.runtime.PageEncoder", _Encoder)

    profile_reads = []

    def read_profile(selected_settings):
        profile_reads.append(selected_settings)
        return profile

    monkeypatch.setattr(application, "load_topic_profile", read_profile)
    monkeypatch.setattr(TopicKeywordMatcherRuntime, "refresh", restore)

    def build_authoring(**kwargs):
        assert kwargs["topic_profile"] is profile
        service = _Authoring()
        service.audit_root = tmp_path / "authoring-audit"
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
        assert profile_reads == [settings]
        assert policy_reads == [None]
        assert refreshes == [resources.keyword_matcher]
        if rejected_lexicon:
            assert resources.keyword_matcher.snapshot() == resources.keyword_matcher.base_snapshot()
            assert lexicon_path.with_name("lexicon.json.rejected").read_bytes() == saved_lexicon
            resources.keyword_matcher.review("delta", "pin")
        else:
            assert "watershed" in resources.keyword_matcher.snapshot().approved_terms
        enabled = learning_state == "enabled"
        assert resources.learning.enabled is enabled
        assert (resources.label_sampler is not None) is (enabled and not console_only)
        assert resources.topic_page_label_provider is not None
        if learning_state == "invalid-policy":
            assert resources.learning.policy is None
            assert isinstance(resources.learning.failure, PolicyError)
            assert resources.frontier_runner.sweep_policy is RECRAWL_ALL_POLICY
        elif learning_state == "missing-encoder":
            assert isinstance(resources.learning.failure, FileNotFoundError)
            assert resources.learning.status_lineage().frontier is None
        runtime = resources.package_runtime
        assert runtimes == [runtime]
        assert resources.frontier_runner.package_runtime is runtime
        assert resources.periodic_runner.package_runtime is runtime
        assert resources.workflow.package_runtime is runtime
        assert resources.coordinator.pool.runner is resources.frontier_runner
        assert resources.coordinator.workflow is resources.workflow
        if not console_only:
            resources.coordinator.start()

        url = "https://example.com/app-resource-check"
        assert runtime.call(
            0, "router", "can_admit_url", {"url": url}, url=url, timeout=15.0
        ) is True
        status = runtime.status_snapshot()
        assert status["active_count"] == 0
        assert status["runs"] == []
        assert resources.script_resources.session_factory is resources.session_factory

        # Ordinary captures are not the sampler's learning page. Their first human
        # classification still reaches the independent term evidence observer,
        # including console-only and disabled-learning application assemblies.
        response = FetchedResponse(
            requested_url="https://example.com/manual-review", request_method="GET",
            request_body=None, request_content_type=None, status_code=200,
            content_type="text/html", final_url="https://example.com/manual-review",
            body=("<article><p>「星灯りの航路」 explores a river observatory and its "
                  "history through detailed maps, scientific records and local stories."
                  "</p></article>").encode(),
        )
        with resources.session_factory() as db:
            capture = DirectArchive(db, storage=resources.script_resources.storage).store(response).capture
            url_id = db.query(GetUrl.id).filter(GetUrl.path == "/manual-review").scalar()
            db.commit()
            assert db.get(GetUrlState, url_id).learning_capture_id is None
            label = resources.topic_review.record_human_label(
                db, url_id=url_id, capture_id=capture.id,
                label=PageLabelChoice.STRONG, discovery=PageDiscoveryLabel.UNKNOWN,
                vocabulary=resources.keyword_matcher.snapshot(),
            )
            assert label["source"] == "human"
            first_evidence = resources.keyword_matcher.to_payload()["term_evidence"]
            assert first_evidence["exposure"] == 1
            assert "星灯りの航路" in first_evidence["terms"]
            assert json.loads(lexicon_path.read_text())["term_evidence"] == json.loads(json.dumps(first_evidence))
            resources.topic_review.record_human_label(
                db, url_id=url_id, capture_id=capture.id,
                label=PageLabelChoice.IRRELEVANT, discovery=PageDiscoveryLabel.UNKNOWN,
                vocabulary=resources.keyword_matcher.snapshot(),
            )
            assert resources.keyword_matcher.to_payload()["term_evidence"] == first_evidence

        with pytest.raises(CoordinatorLeadershipUnavailable, match="another"):
            application.build_app_resources(settings)
        assert runtimes == [runtime]
        assert len(authoring) == 1
        resources.leadership.assert_held()
    finally:
        resources.close()

    resources.close()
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
        assert policy_reads == [None, None]
        if rejected_lexicon:
            assert "delta" in replacement.keyword_matcher.snapshot().approved_terms
            assert lexicon_path.with_name("lexicon.json.rejected").read_bytes() == saved_lexicon
        assert len(runtimes) == 2
        assert replacement.package_runtime is not runtime
        assert replacement.keyword_matcher.to_payload()["term_evidence"] == first_evidence
    finally:
        replacement.close()
    assert all(service.closed for service in authoring)
