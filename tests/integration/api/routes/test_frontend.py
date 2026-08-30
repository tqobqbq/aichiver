from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from site_package_sdk import FrontendActionResult
from aichiver.composition.api_application import build_api_application
from aichiver.api.deps import db_session
from aichiver.db.models import (
    FrontendReleaseManifest as FrontendReleaseManifestRow,
    SiteAiPackage,
)
from aichiver.site_ai.extensions.frontend import (
    FRONTEND_BASE_PLACEHOLDER,
    FrontendRegistrationIdentity,
    frontend_revision_token,
)
from aichiver.site_ai.source.contracts import RuntimeSnapshot
from aichiver.site_ai.runtime.frontend import (
    FrontendManifest,
    FrontendReleaseRepository,
    FrontendReleaseStorage,
    FrontendRuntime,
)
from aichiver.site_ai.runtime.protocol.codec import encode_operation_result
from aichiver.site_ai.runtime.worker import WorkerCrashed, WorkerExecutionError

NOW = datetime(2026, 8, 17, 12, 0, tzinfo=UTC)
pytestmark = pytest.mark.integration


class _Releases:
    def __init__(
        self,
        snapshot: RuntimeSnapshot,
        deployment: RuntimeSnapshot,
    ) -> None:
        self.snapshot = snapshot
        self.deployment = deployment

    def resolve(
        self,
        package_id: object,
        current_commit_oid: object | None,
    ) -> RuntimeSnapshot:
        if package_id == 0:
            assert current_commit_oid is None
            return self.deployment
        assert package_id == self.snapshot.package_id
        assert current_commit_oid == self.snapshot.revision
        return self.snapshot


class _Worker:
    def __init__(self, failure: BaseException | None = None) -> None:
        self.failure = failure
        self.envelopes: list[dict[str, object]] = []

    def execute(self, envelope: dict[str, object]) -> object:
        self.envelopes.append(envelope)
        if self.failure is not None:
            raise self.failure
        return encode_operation_result(
            FrontendActionResult({"accepted": True}, status_code=202)
        )


class _DeploymentReleases:
    def __init__(self, snapshot: RuntimeSnapshot) -> None:
        self.snapshot = snapshot

    def resolve(
        self,
        package_id: object,
        current_commit_oid: object | None,
    ) -> RuntimeSnapshot:
        assert package_id == 0
        assert current_commit_oid is None
        return self.snapshot


def _fixture(
    tmp_path: Path,
    engine: Engine,
    *,
    worker_failure: BaseException | None = None,
):
    db = Session(engine)
    package_id = 9
    commit = "b" * 40
    registration = FrontendRegistrationIdentity("console", "frontend/dist")
    revision = frontend_revision_token(
        package_id=package_id,
        source_revision=commit,
        registration=registration,
    )
    source = tmp_path / "source"
    static = source / "frontend" / "dist"
    assets = static / "assets"
    assets.mkdir(parents=True)
    (static / "index.html").write_text(
        f'<script src="{FRONTEND_BASE_PLACEHOLDER}assets/app.abcdef12.js"></script>',
        encoding="utf-8",
    )
    (assets / "app.abcdef12.js").write_text("window.ready=true", encoding="utf-8")
    storage = FrontendReleaseStorage(tmp_path / "browser")
    storage.materialize(
        package_id=package_id,
        source_root=source,
        registration=registration,
        package_revision=revision,
    )
    manifest = FrontendManifest(
        package_id=package_id,
        package_revision=revision,
        source_revision=commit,
        registered_name=registration.name,
        static_root=registration.static_root,
    )
    db.add(
        SiteAiPackage(
            id=package_id,
            is_active=True,
            current_commit_oid=commit,
            frontend_registered_name=registration.name,
            frontend_static_root=registration.static_root,
        )
    )
    db.flush()
    db.add(
        FrontendReleaseManifestRow(
            package_id=manifest.package_id,
            package_revision=manifest.package_revision,
            source_revision=manifest.source_revision,
            registered_name=manifest.registered_name,
            static_root=manifest.static_root,
            superseded_until=None,
        )
    )
    db.commit()
    snapshot = RuntimeSnapshot(
        package_id=package_id,
        source=source,
        revision=commit,
    )
    deployment_source = tmp_path / "deployment"
    deployment_source.mkdir()
    (deployment_source / "router.py").write_text(
        "def route(ctx, url):\n    return None\n",
        encoding="utf-8",
    )
    (deployment_source / "lifecycle.py").write_text(
        "def prepare(ctx):\n    pass\n\ndef trial(ctx):\n    pass\n",
        encoding="utf-8",
    )
    deployment = RuntimeSnapshot(
        package_id=0,
        source=deployment_source,
        revision="test-application-deployment",
    )
    worker = _Worker(worker_failure)
    runtime = FrontendRuntime(
        releases=_Releases(snapshot, deployment),
        storage=storage,
        repository=FrontendReleaseRepository(clock=lambda _session: NOW),
        worker=worker,
    )
    app = build_api_application(site_ai_frontend=runtime)

    def override_db():
        yield db

    app.dependency_overrides[db_session] = override_db
    return engine, db, manifest, worker, TestClient(app)


def test_current_url_redirects_to_revision_and_revision_serves_one_tree(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    engine, db, manifest, _worker, client = _fixture(
        tmp_path,
        postgres_database_engine,
    )
    try:
        redirect = client.get(
            "/frontend/console/settings/profile?tab=one",
            follow_redirects=False,
        )
        assert redirect.status_code == 307
        assert redirect.headers["location"] == (
            f"/frontend/console/_rev/{manifest.package_revision}/"
            "settings/profile?tab=one"
        )

        canonical_root = client.get(
            f"/frontend/console/_rev/{manifest.package_revision}",
            follow_redirects=False,
        )
        assert canonical_root.status_code == 307
        assert canonical_root.headers["location"].endswith(
            f"/_rev/{manifest.package_revision}/"
        )

        page = client.get(redirect.headers["location"])
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert page.headers["cache-control"] == "no-cache"
        assert page.headers["x-content-type-options"] == "nosniff"
        assert f"/_rev/{manifest.package_revision}/assets/" in page.text

        asset = client.get(
            f"/frontend/console/_rev/{manifest.package_revision}/"
            "assets/app.abcdef12.js"
        )
        assert asset.status_code == 200
        assert asset.headers["cache-control"] == ("public, max-age=31536000, immutable")
        assert asset.text == "window.ready=true"
        head = client.head(str(asset.request.url))
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["content-length"] == str(len(asset.content))
        not_modified = client.get(
            asset.request.url,
            headers={"If-None-Match": asset.headers["etag"]},
        )
        assert not_modified.status_code == 304
    finally:
        client.close()
        db.close()
        engine.dispose()


def test_package_zero_frontend_is_lazily_published_without_database_facts(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    engine = postgres_database_engine
    db = Session(engine)
    source = tmp_path / "deployment"
    browser = source / "browser"
    browser.mkdir(parents=True)
    (source / "router.py").write_text(
        "def route(ctx, url):\n    return None\n",
        encoding="utf-8",
    )
    (source / "lifecycle.py").write_text(
        "def prepare(ctx):\n    pass\n\ndef trial(ctx):\n    pass\n",
        encoding="utf-8",
    )
    (source / "frontend.json").write_text(
        '{"name":"builtin","static_root":"browser"}\n',
        encoding="utf-8",
    )
    (browser / "index.html").write_text(
        f'<base href="{FRONTEND_BASE_PLACEHOLDER}">',
        encoding="utf-8",
    )
    storage = FrontendReleaseStorage(tmp_path / "published")
    runtime = FrontendRuntime(
        releases=_DeploymentReleases(
            RuntimeSnapshot(0, source, "application-deployment-one")
        ),
        storage=storage,
        repository=FrontendReleaseRepository(clock=lambda _session: NOW),
        worker=_Worker(),
    )
    deployment = runtime.deployment_frontend
    assert deployment is not None
    assert not storage.release_root(
        deployment.manifest.package_id,
        deployment.manifest.package_revision,
    ).exists()
    app = build_api_application(site_ai_frontend=runtime)

    def override_db():
        yield db

    app.dependency_overrides[db_session] = override_db
    client = TestClient(app)
    try:
        redirect = client.get("/frontend/builtin/", follow_redirects=False)
        assert redirect.status_code == 307
        assert storage.locate(
            deployment.manifest.package_id,
            deployment.manifest.package_revision,
        ).root.is_dir()
        page = client.get(redirect.headers["location"])
        assert page.status_code == 200
        assert f"/_rev/{deployment.manifest.package_revision}/" in page.text
        assert (
            db.scalar(
                text("SELECT count(*) FROM site_ai_frontend_release_manifests")
            )
            == 0
        )
    finally:
        client.close()
        db.close()
        engine.dispose()


def test_action_requires_strict_same_origin_json_and_uses_worker(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    engine, db, manifest, worker, client = _fixture(
        tmp_path,
        postgres_database_engine,
    )
    endpoint = f"/frontend/console/_rev/{manifest.package_revision}/_action"
    try:
        rejected = client.post(
            endpoint,
            json={"action": "refresh", "payload": None},
        )
        assert rejected.status_code == 403

        duplicate = client.post(
            endpoint,
            content=b'{"action":"a","action":"b","payload":null}',
            headers={
                "Content-Type": "application/json",
                "Origin": "http://localhost:8000",
            },
        )
        assert duplicate.status_code == 400
        assert duplicate.json() == {"detail": "invalid_frontend_action_json"}

        non_finite = client.post(
            endpoint,
            content=b'{"action":"refresh","payload":NaN}',
            headers={
                "Content-Type": "application/json",
                "Origin": "http://localhost:8000",
            },
        )
        assert non_finite.status_code == 400
        assert non_finite.json() == {"detail": "invalid_frontend_action_json"}

        origin_with_path = client.post(
            endpoint,
            json={"action": "refresh", "payload": None},
            headers={"Origin": "http://localhost:8000/"},
        )
        assert origin_with_path.status_code == 403
        assert origin_with_path.json() == {
            "detail": "frontend_action_origin_rejected"
        }

        response = client.post(
            endpoint,
            json={"action": "refresh", "payload": {"limit": 3}},
            headers={"Origin": "http://localhost:8000"},
        )
        assert response.status_code == 202
        assert response.json() == {"accepted": True}
        assert response.headers["cache-control"] == "no-store"
        assert len(worker.envelopes) == 1
        envelope = worker.envelopes[0]
        assert envelope["operation"] == "frontend_action"
        assert envelope["payload"]["package_revision"] == manifest.package_revision
    finally:
        client.close()
        db.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("failure", "status_code", "detail"),
    [
        (
            WorkerExecutionError(
                "FrontendRevisionChanged",
                "frontend changed during execution",
            ),
            409,
            "frontend_revision_changed",
        ),
        (
            WorkerExecutionError("RuntimeError", "package action failed"),
            500,
            "frontend_action_failed",
        ),
        (
            WorkerCrashed("worker exited without a result"),
            503,
            "action_outcome_indeterminate",
        ),
    ],
)
def test_action_worker_failures_are_mapped_by_the_runtime_facade(
    tmp_path: Path,
    postgres_database_engine: Engine,
    failure: BaseException,
    status_code: int,
    detail: str,
) -> None:
    engine, db, manifest, worker, client = _fixture(
        tmp_path,
        postgres_database_engine,
        worker_failure=failure,
    )
    try:
        response = client.post(
            f"/frontend/console/_rev/{manifest.package_revision}/_action",
            json={"action": "refresh", "payload": None},
            headers={"Origin": "http://localhost:8000"},
        )

        assert response.status_code == status_code
        assert response.json() == {"detail": detail}
        assert len(worker.envelopes) == 1
    finally:
        client.close()
        db.close()
        engine.dispose()


def test_retained_static_remains_readable_while_action_returns_reload_conflict(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    engine, db, manifest, worker, client = _fixture(
        tmp_path,
        postgres_database_engine,
    )
    retention = db.get(FrontendReleaseManifestRow, manifest.package_revision)
    assert retention is not None
    retention.superseded_until = NOW + timedelta(minutes=5)
    db.commit()
    root = f"/frontend/console/_rev/{manifest.package_revision}"
    try:
        assert client.get(root + "/").status_code == 200
        action = client.post(
            root + "/_action",
            json={"action": "refresh", "payload": None},
            headers={"Origin": "http://localhost:8000"},
        )
        assert action.status_code == 409
        assert action.json()["detail"] == "frontend_revision_changed"
        assert worker.envelopes == []

        retention = db.get(FrontendReleaseManifestRow, manifest.package_revision)
        assert retention is not None
        retention.superseded_until = NOW - timedelta(seconds=1)
        db.commit()
        assert client.get(root + "/").status_code == 410
        expired_action = client.post(
            root + "/_action",
            json={"action": "refresh", "payload": None},
            headers={"Origin": "http://localhost:8000"},
        )
        assert expired_action.status_code == 410
    finally:
        client.close()
        db.close()
        engine.dispose()
