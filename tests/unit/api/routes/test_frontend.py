from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from site_package_sdk import FrontendActionResult
from aichiver.composition.api_application import build_api_application
from aichiver.api.deps import db_session
from aichiver.db.models import (
    FrontendRegistration,
    FrontendReleaseManifest as FrontendReleaseManifestRow,
    FrontendReleaseRetention,
    SiteAiPackage,
)
from aichiver.site_ai.extensions.frontend import (
    FRONTEND_BASE_PLACEHOLDER,
    FrontendRegistrationIdentity,
    frontend_revision_token,
    materialize_frontend,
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


class _Releases:
    def __init__(self, snapshot: RuntimeSnapshot) -> None:
        self.snapshot = snapshot

    def current(self, package_id: object) -> RuntimeSnapshot:
        assert package_id == self.snapshot.package_id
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


def _fixture(
    tmp_path: Path,
    *,
    worker_failure: BaseException | None = None,
):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    _create_frontend_schema(engine)
    db = Session(engine)
    package_id = 9
    source_digest = "a" * 64
    commit = "b" * 40
    registration = FrontendRegistrationIdentity("console", "frontend/dist")
    revision = frontend_revision_token(
        package_id=package_id,
        source_commit_oid=commit,
        source_digest=source_digest,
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
    materialized = materialize_frontend(
        source_root=source,
        registration=registration,
        package_revision=revision,
        destination=storage.release_root(revision),
    )
    manifest = FrontendManifest(
        package_id=package_id,
        package_revision=revision,
        source_commit_oid=commit,
        source_digest=source_digest,
        registered_name=registration.name,
        static_root=registration.static_root,
        materialized_digest=materialized.materialized_digest,
    )
    db.add_all(
        [
            SiteAiPackage(
                id=package_id,
                is_active=True,
                created_at=NOW,
                updated_at=NOW,
            ),
            FrontendRegistration(
                package_id=package_id,
                registered_name=registration.name,
                static_root=registration.static_root,
                created_at=NOW,
                updated_at=NOW,
            ),
            FrontendReleaseManifestRow(
                package_id=manifest.package_id,
                package_revision=manifest.package_revision,
                source_commit_oid=manifest.source_commit_oid,
                source_digest=manifest.source_digest,
                registered_name=manifest.registered_name,
                static_root=manifest.static_root,
                materialized_digest=manifest.materialized_digest,
            ),
        ]
    )
    db.commit()
    snapshot = RuntimeSnapshot(
        package_id=package_id,
        source=source,
        digest=source_digest,
        commit_oid=commit,
        tree_oid="c" * 40,
    )
    worker = _Worker(worker_failure)
    runtime = FrontendRuntime(
        releases=_Releases(snapshot),
        storage=storage,
        repository=FrontendReleaseRepository(clock=lambda _session: NOW),
        worker=worker,
    )
    app = build_api_application(site_ai_frontend=runtime)

    def override_db():
        yield db

    app.dependency_overrides[db_session] = override_db
    return engine, db, manifest, worker, TestClient(app)


def _create_frontend_schema(engine) -> None:
    statements = (
        "CREATE TABLE site_ai_packages ("
        "created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, "
        "id INTEGER PRIMARY KEY, is_active BOOLEAN NOT NULL)",
        "CREATE TABLE site_ai_frontend_registrations ("
        "created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, "
        "package_id INTEGER PRIMARY KEY, registered_name VARCHAR(120) NOT NULL UNIQUE, "
        "static_root VARCHAR(500) NOT NULL)",
        "CREATE TABLE site_ai_frontend_release_manifests ("
        "package_id INTEGER NOT NULL, package_revision VARCHAR(43) PRIMARY KEY, "
        "source_commit_oid VARCHAR(64), source_digest VARCHAR(64) NOT NULL, "
        "registered_name VARCHAR(120), static_root VARCHAR(500), "
        "materialized_digest VARCHAR(64))",
        "CREATE TABLE site_ai_frontend_release_retentions ("
        "superseded_until INTEGER NOT NULL, package_revision VARCHAR(43) PRIMARY KEY)",
    )
    with engine.begin() as connection:
        for statement in statements:
            connection.exec_driver_sql(statement)


def test_current_url_redirects_to_revision_and_revision_serves_one_tree(
    tmp_path: Path,
) -> None:
    engine, db, manifest, _worker, client = _fixture(tmp_path)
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


def test_action_requires_strict_same_origin_json_and_uses_worker(
    tmp_path: Path,
) -> None:
    engine, db, manifest, worker, client = _fixture(tmp_path)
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
    failure: BaseException,
    status_code: int,
    detail: str,
) -> None:
    engine, db, manifest, worker, client = _fixture(
        tmp_path,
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
) -> None:
    engine, db, manifest, worker, client = _fixture(tmp_path)
    db.add(
        FrontendReleaseRetention(
            package_revision=manifest.package_revision,
            superseded_until=NOW + timedelta(minutes=5),
        )
    )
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

        retention = db.get(FrontendReleaseRetention, manifest.package_revision)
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
