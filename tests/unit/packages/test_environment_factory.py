from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from aichiver.packages import factory as package_runtime
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.contracts import RuntimeSnapshot


def test_runs_share_host_resources_but_own_separate_environments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=QueuePool, pool_size=2, max_overflow=0,
    )
    sessions = sessionmaker(engine)
    dispose_engine = engine.dispose
    monkeypatch.setattr(
        engine, "dispose", lambda: pytest.fail("only AppResources may dispose its database pool")
    )
    monkeypatch.setattr(
        "aichiver.db.session.build_session_factory",
        lambda *args, **kwargs: pytest.fail("runs must use the host database pool"),
    )
    monkeypatch.setattr(package_runtime.ApexBlacklist, "load", classmethod(lambda _cls, _session: object()))
    monkeypatch.setattr(
        "aichiver.archive.artifacts.factory.get_settings",
        lambda: pytest.fail("host storage must use explicit settings"),
    )
    learning = object()

    source = tmp_path / "default"
    resources = package_runtime.build_host_resources(
        session_factory=sessions,
        layout=PackageLayout(tmp_path / "state", source),
        settings=SimpleNamespace(
            local_artifact_root=tmp_path / "artifacts",
            local_artifact_packfile_max_bytes=4096,
            default_request_timeout_seconds=37.0,
            site_ai_authoring_proxy_pool_json=SecretStr(
                '{"routes":[{"name":"relay","url":"http://proxy.test:8080"}]}'
            ),
        ),
    )
    snapshot = RuntimeSnapshot(0, source, "test")
    build = package_runtime.production_environment_factory(resources, learning=learning)
    runtime = object()
    first, second = (build(snapshot, runtime) for _ in range(2))
    try:
        assert first is not second
        for name in ("session_factory", "layout", "http", "browser", "storage", "url_blacklist"):
            assert getattr(first, name) is getattr(second, name) is getattr(resources, name)
        assert first.runtime is second.runtime is runtime
        assert first.learning_runtime is second.learning_runtime is learning
        with first.session_factory() as first_session, second.session_factory() as second_session:
            assert first_session is not second_session
        assert resources.storage.root == tmp_path / "artifacts"
        assert resources.storage.packfile_max_bytes == 4096
        from aichiver.crawl.learning.term_mining import observe_capture_terms

        assert first.observe_capture is observe_capture_terms
        # Without a quota backend the environment fails closed on its first request.
        assert first.reserve_http is None
        assert resources.http._client.timeout.read == 37.0
        assert resources.http._proxy_routes == {"relay": "http://proxy.test:8080"}
        assert resources.browser._timeout_seconds == 37.0
        assert not resources.http._client.is_closed
    finally:
        resources.close()
    try:
        assert resources.http._client.is_closed
        assert resources.browser._closed
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT 1")) == 1
    finally:
        dispose_engine()
