from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from site_package_sdk import FrontendActionResult, RenderResult
from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.config import Settings
from aichiver.db.models import SiteAiPackage
from aichiver.packages.frontend.materialize import (
    FRONTEND_BASE_PLACEHOLDER,
    FrontendRegistrationIdentity,
)
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.packages.frontend.models import FrontendRelease
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.frontend.service import FrontendRuntime
from aichiver.packages.contracts import (
    HostProcessingError,
    PackageCallFailed,
    PackageCallTimedOut,
    PackageCellCrashed,
    PackageContractError,
    PackageDraining,
    PackageRevisionChanged,
    PackageSettlementFailed,
    PackageUnavailable,
)

pytestmark = pytest.mark.integration


class _PackageRuntime:
    def __init__(
        self,
        db: Session,
        failure: BaseException | None = None,
        result: object = FrontendActionResult({"accepted": True}, status_code=202),
    ) -> None:
        self.db = db
        self.failure = failure
        self.result = result
        self.calls: list[tuple[int, str, str, dict[str, object], str]] = []
        self.request_transactions: list[bool] = []

    def call(
        self,
        package_id: int,
        entry: str,
        function_name: str,
        kwargs: dict[str, object],
        *,
        expected_revision: str,
        allow_waiting: bool = False,
    ) -> object:
        self.calls.append((package_id, entry, function_name, kwargs, expected_revision))
        self.request_transactions.append(self.db.in_transaction())
        if self.failure is not None:
            raise self.failure
        return self.result


def _fixture(
    tmp_path: Path,
    engine: Engine,
    *,
    runtime_failure: BaseException | None = None,
):
    db = Session(engine)
    package_id = 9
    commit = "b" * 40
    registration = FrontendRegistrationIdentity("console", "frontend/dist")
    revision = commit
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
    manifest = FrontendRelease(package_id=package_id, revision=commit)
    db.add(
        SiteAiPackage(
            id=package_id,
            current_commit_oid=commit,
            frontend_registered_name=registration.name,
        )
    )
    db.flush()
    db.commit()
    deployment_source = tmp_path / "deployment"
    deployment_source.mkdir()
    (deployment_source / "router.py").write_text(
        "def select(url, function_name, kwargs):\n    return None\n",
        encoding="utf-8",
    )
    (deployment_source / "lifecycle.py").write_text(
        "def prepare():\n    pass\n\ndef trial():\n    pass\n",
        encoding="utf-8",
    )
    deployment = RuntimeSnapshot(
        package_id=0,
        source=deployment_source,
        revision="deployment",
    )
    package_runtime = _PackageRuntime(db, runtime_failure)
    runtime = FrontendRuntime(package_zero=deployment, storage=storage)
    app = create_app(settings=Settings(
        _env_file=None, app_origin="http://localhost:8000", enforce_write_origin=True,
    ))
    app.state.resources = SimpleNamespace(frontend_runtime=runtime, package_runtime=package_runtime)

    def override_db():
        yield db

    app.dependency_overrides[db_session] = override_db
    return engine, db, manifest, package_runtime, TestClient(app)


def test_current_url_redirects_to_revision_and_revision_serves_one_tree(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    engine, db, manifest, package_runtime, client = _fixture(
        tmp_path,
        postgres_database_engine,
    )
    try:
        redirect = client.get(
            "/frontend/console/settings/profile?tab=one",
            follow_redirects=False,
        )
        assert redirect.status_code == 307
        assert redirect.headers["cache-control"] == "no-store"
        assert redirect.headers["location"] == (
            f"/frontend/console/_rev/{manifest.revision}/" "settings/profile?tab=one"
        )

        canonical_root = client.get(
            f"/frontend/console/_rev/{manifest.revision}",
            follow_redirects=False,
        )
        assert canonical_root.status_code == 307
        assert canonical_root.headers["cache-control"] == "no-store"
        assert canonical_root.headers["location"].endswith(
            f"/_rev/{manifest.revision}/"
        )

        page = client.get(redirect.headers["location"])
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert page.headers["cache-control"] == "no-cache"
        assert page.headers["x-content-type-options"] == "nosniff"
        assert "img-src 'self' data: blob:;" in page.headers["content-security-policy"]
        assert f"/_rev/{manifest.revision}/assets/" in page.text

        asset = client.get(
            f"/frontend/console/_rev/{manifest.revision}/" "assets/app.abcdef12.js"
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
        assert package_runtime.calls == []
    finally:
        client.close()
        db.close()
        engine.dispose()


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("revision_bound", [False, True])
def test_redirects_preserve_the_raw_query_and_never_cache(
    tmp_path: Path, postgres_database_engine: Engine, method: str, revision_bound: bool,
) -> None:
    engine, db, manifest, package_runtime, client = _fixture(tmp_path, postgres_database_engine)
    query = "tab=one&tab=two&path=%2Fraw%20value&plus=+&blank="
    path = (
        f"/frontend/console/_rev/{manifest.revision}" if revision_bound
        else "/frontend/console/settings/my%20view"
    )
    expected_path = f"/frontend/console/_rev/{manifest.revision}/"
    if not revision_bound:
        expected_path += "settings/my%20view"
    try:
        response = client.request(method, path + "?" + query, follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == expected_path + "?" + query
        assert response.headers["cache-control"] == "no-store"
        assert package_runtime.calls == []
    finally:
        client.close()
        db.close()
        engine.dispose()


def test_package_zero_frontend_uses_deployment_before_first_publication(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    engine = postgres_database_engine
    db = Session(engine)
    db.add(SiteAiPackage(id=0))
    db.flush()
    source = tmp_path / "deployment"
    browser = source / "browser"
    browser.mkdir(parents=True)
    (source / "router.py").write_text(
        "def select(url, function_name, kwargs):\n    return None\n",
        encoding="utf-8",
    )
    (source / "lifecycle.py").write_text(
        "def prepare():\n    pass\n\ndef trial():\n    pass\n",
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
    package_runtime = _PackageRuntime(db)
    runtime = FrontendRuntime(
        package_zero=RuntimeSnapshot(0, source, "deployment"), storage=storage,
    )
    deployment = FrontendRelease(0, "deployment")
    assert storage.release_root(deployment.package_id, deployment.revision).is_dir()
    app = create_app()
    app.state.resources = SimpleNamespace(frontend_runtime=runtime, package_runtime=package_runtime)

    def override_db():
        yield db

    app.dependency_overrides[db_session] = override_db
    client = TestClient(app)
    try:
        redirect = client.get("/frontend/builtin/", follow_redirects=False)
        assert redirect.status_code == 307
        page = client.get(redirect.headers["location"])
        assert page.status_code == 200
        assert f"/_rev/{deployment.revision}/" in page.text
        assert page.headers["cache-control"] == "no-store"
        assert "etag" not in page.headers

        commit = "a" * 40
        storage.materialize(package_id=0, source_root=source,
                            registration=FrontendRegistrationIdentity("builtin", "browser"),
                            package_revision=commit)
        package = db.get(SiteAiPackage, 0)
        package.current_commit_oid = commit
        package.frontend_registered_name = "builtin"
        db.flush()
        published = client.get(f"/frontend/builtin/_rev/{commit}/")
        assert published.status_code == 200
        assert "etag" in published.headers
        assert client.get(f"/frontend/builtin/_rev/{commit}/",
                          headers={"If-None-Match": published.headers["etag"]}).status_code == 304
        assert client.get(redirect.headers["location"]).status_code == 410

    finally:
        client.close()
        db.close()
        engine.dispose()


def test_action_requires_strict_same_origin_json_and_calls_named_function(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    engine, db, manifest, package_runtime, client = _fixture(
        tmp_path,
        postgres_database_engine,
    )
    endpoint = f"/frontend/console/_rev/{manifest.revision}/_action"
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
        assert origin_with_path.json() == {"detail": "frontend_action_origin_rejected"}

        response = client.post(
            endpoint,
            json={"action": "refresh", "payload": {"limit": 3}},
            headers={"Origin": "http://localhost:8000"},
        )
        assert response.status_code == 202
        assert response.json() == {"accepted": True}
        assert response.headers["cache-control"] == "no-store"
        assert package_runtime.request_transactions == [False]
        assert package_runtime.calls == [
            (
                manifest.package_id,
                "frontend",
                "refresh",
                {"payload": {"limit": 3}},
                manifest.revision,
            )
        ]
    finally:
        client.close()
        db.close()
        engine.dispose()


@pytest.mark.parametrize("action", ["_private", "reload.page", "reload-page", "class", "read"])
def test_action_rejects_names_that_are_not_public_python_functions(
    tmp_path: Path,
    postgres_database_engine: Engine,
    action: str,
) -> None:
    engine, db, manifest, package_runtime, client = _fixture(
        tmp_path,
        postgres_database_engine,
    )
    try:
        response = client.post(
            f"/frontend/console/_rev/{manifest.revision}/_action",
            json={"action": action, "payload": None},
            headers={"Origin": "http://localhost:8000"},
        )

        assert response.status_code == 400
        assert response.json() == {"detail": "invalid_frontend_action_shape"}
        assert package_runtime.calls == []
    finally:
        client.close()
        db.close()
        engine.dispose()


@pytest.mark.parametrize("result", [{"accepted": True}, [1, "ready"], None])
def test_action_accepts_builtin_json_results(
    tmp_path: Path,
    postgres_database_engine: Engine,
    result: object,
) -> None:
    engine, db, manifest, package_runtime, client = _fixture(
        tmp_path,
        postgres_database_engine,
    )
    package_runtime.result = result
    try:
        response = client.post(
            f"/frontend/console/_rev/{manifest.revision}/_action",
            json={"action": "refresh", "payload": None},
            headers={"Origin": "http://localhost:8000"},
        )

        assert response.status_code == 200
        assert response.json() == result
        assert response.headers["cache-control"] == "no-store"
        assert len(package_runtime.calls) == 1
    finally:
        client.close()
        db.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("failure", "status_code", "detail"),
    [
        (
            PackageRevisionChanged("frontend changed during execution"),
            409,
            "frontend_revision_changed",
        ),
        (
            PackageCallFailed("RuntimeError", "package action failed"),
            502,
            "frontend_action_failed",
        ),
        (
            PackageContractError("frontend action is not callable"),
            502,
            "frontend_action_failed",
        ),
        (
            PackageDraining("package is draining"),
            503,
            "frontend_unavailable",
        ),
        (
            PackageUnavailable("package is inactive"),
            503,
            "frontend_unavailable",
        ),
        (
            PackageCellCrashed("cell exited without a result"),
            503,
            "action_outcome_indeterminate",
        ),
        (
            PackageCallTimedOut("action deadline exceeded"),
            504,
            "action_outcome_indeterminate",
        ),
        (HostProcessingError("host processing failed"), 503, "action_outcome_indeterminate"),
        (PackageSettlementFailed("settlement failed"), 503, "action_outcome_indeterminate"),
    ],
)
def test_action_runtime_failures_have_stable_http_responses(
    tmp_path: Path,
    postgres_database_engine: Engine,
    failure: BaseException,
    status_code: int,
    detail: str,
) -> None:
    engine, db, manifest, package_runtime, client = _fixture(
        tmp_path,
        postgres_database_engine,
        runtime_failure=failure,
    )
    try:
        response = client.post(
            f"/frontend/console/_rev/{manifest.revision}/_action",
            json={"action": "refresh", "payload": None},
            headers={"Origin": "http://localhost:8000"},
        )

        assert response.status_code == status_code
        assert response.json() == {"detail": detail}
        assert len(package_runtime.calls) == 1
        assert package_runtime.request_transactions == [False]
    finally:
        client.close()
        db.close()
        engine.dispose()


def test_noncurrent_static_is_gone_and_action_returns_reload_conflict(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    engine, db, manifest, package_runtime, client = _fixture(
        tmp_path,
        postgres_database_engine,
    )
    package = db.get(SiteAiPackage, manifest.package_id)
    package.current_commit_oid = "c" * 40
    db.commit()
    root = f"/frontend/console/_rev/{manifest.revision}"
    try:
        assert client.get(root + "/").status_code == 410
        action = client.post(
            root + "/_action",
            json={"action": "refresh", "payload": None},
            headers={"Origin": "http://localhost:8000"},
        )
        assert action.status_code == 409
        assert action.json()["detail"] == "frontend_revision_changed"
        assert not db.in_transaction()
        assert client.get(root + "/_read/items/7").status_code == 409
        assert not db.in_transaction()
        assert package_runtime.calls == []

    finally:
        client.close()
        db.close()
        engine.dispose()


@pytest.mark.parametrize("result", [
    RenderResult.html("<p>本地内容</p>"),
    RenderResult.json({"id": "9007199254740993"}),
    RenderResult(b"\x00\xff\x01", "image/png"),
    RenderResult.empty(status_code=404),
])
def test_read_serves_local_bytes_with_revision_and_query_contract(
    tmp_path: Path, postgres_database_engine: Engine, result: RenderResult,
) -> None:
    engine, db, manifest, package_runtime, client = _fixture(tmp_path, postgres_database_engine)
    package_runtime.result = result
    try:
        # Stable public URL redirects into the same revision-bound read route.
        response = client.get("/frontend/console/_read/items/7?tab=old&tab=body")
        assert response.status_code == result.status_code
        assert response.content == result.body
        assert response.headers["content-type"].startswith(result.media_type)
        assert response.headers["cache-control"] == "no-store"
        assert package_runtime.calls == [(
            manifest.package_id, "frontend", "read",
            {"path": "items/7", "query": {"tab": "body"}}, manifest.revision,
        )]
        head = client.head(str(response.request.url))
        assert head.content == b""
        assert head.headers["content-length"] == str(len(result.body))
        package_runtime.result = {"wrong": "return type"}
        invalid = client.get(str(response.request.url))
        assert invalid.status_code == 502
        assert invalid.json() == {"detail": "frontend_read_failed"}
        assert package_runtime.request_transactions == [False, False, False]
    finally:
        client.close()
        db.close()
        engine.dispose()
