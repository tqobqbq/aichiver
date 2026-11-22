from __future__ import annotations

import pytest

from aichiver.authoring.factory import build_authoring_service
from aichiver.authoring.generation.errors import AuthoringError
from aichiver.authoring.preflight import report
from aichiver.config import Settings
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl
from aichiver.packages.layout import PackageLayout


@pytest.mark.parametrize("failure", [None, OSError("profile unavailable"), ValueError("invalid profile")])
def test_factory_uses_the_application_topic_result_without_reloading(monkeypatch, tmp_path, failure):
    settings = Settings(
        _env_file=None, topic_profile_path=str(tmp_path / "not-read.json"),
        site_ai_authoring_run_root=str(tmp_path / "runs"),
        site_ai_authoring_cgroup_root=str(tmp_path / "cgroup"),
    )
    profile = TopicProfile(
        canonical_name="Example topic", aliases=(), transliterations=(), negative_terms=(),
        seed_urls=(TopicSeedUrl(url="https://example.com"),), approved_terms=(),
    )
    monkeypatch.setattr(report, "_cgroup_operational", lambda _root: True)
    service, preflight = build_authoring_service(
        session_scope=lambda: pytest.fail("constructing authoring must not access the database"),
        exports=None, layout=PackageLayout(tmp_path / "state", tmp_path / "package-zero"),
        settings=settings, topic_profile=profile if failure is None else failure,
    )
    try:
        assert not (tmp_path / "not-read.json").exists()
        if failure is None:
            assert preflight["status"] == "ready" and preflight["reasons"] == []
            assert service._topic == profile.canonical_name
            service._require_ready()
        else:
            assert preflight["status"] == "not_ready"
            assert preflight["checks"]["topic_profile_available"] is False
            assert preflight["reasons"] == [
                f"authoring topic profile is unavailable: {type(failure).__name__}",
            ]
            with pytest.raises(AuthoringError, match="authoring preflight is not ready"):
                service.select_target(None)
    finally:
        service.close()
