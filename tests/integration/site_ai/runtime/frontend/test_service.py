from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from aichiver.site_ai.extensions.frontend import FRONTEND_BASE_PLACEHOLDER
from aichiver.site_ai.runtime.frontend import (
    FrontendReleaseRepository,
    FrontendReleaseStorage,
    FrontendRuntime,
)
from aichiver.site_ai.source.contracts import RuntimeSnapshot

pytestmark = pytest.mark.integration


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


class _UnusedWorker:
    def execute(self, _envelope: dict[str, object]) -> object:
        raise AssertionError("static frontend resolution must not invoke a worker")


def test_package_zero_is_lazily_materialized_without_database_facts(
    db: Session,
    tmp_path: Path,
) -> None:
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
        repository=FrontendReleaseRepository(),
        worker=_UnusedWorker(),
    )
    deployment = runtime.deployment_frontend
    assert deployment is not None
    target = storage.release_root(
        deployment.manifest.package_id,
        deployment.manifest.package_revision,
    )
    assert not target.exists()

    resolved = runtime.resolve_current(db, "builtin")
    manifest = runtime.resolve_static(
        db,
        "builtin",
        resolved.manifest.package_revision,
    )
    asset = runtime.read_asset(manifest, "")

    assert storage.locate(
        manifest.package_id,
        manifest.package_revision,
    ).root == target
    assert f"/_rev/{manifest.package_revision}/".encode() in asset.content
    assert (
        db.scalar(text("SELECT count(*) FROM site_ai_frontend_release_manifests"))
        == 0
    )
