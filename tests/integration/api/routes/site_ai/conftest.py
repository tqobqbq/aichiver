from __future__ import annotations

from pathlib import Path

from types import SimpleNamespace

import pytest

from fastapi.testclient import TestClient

from sqlalchemy.orm import Session

from aichiver.api.routes.site_ai.dependencies import console_service

from aichiver.composition.api_application import build_api_application

from aichiver.api.deps import db_session, global_execution_scope

from aichiver.db.models import ApexDomain, SiteAiPackage

from aichiver.site_ai.console.service import SiteAiConsoleService

from aichiver.site_ai.package.layout import PackageLayout

from aichiver.site_ai.source.releases import PackageReleaseStore

from aichiver.site_ai.source.repository import PackageRepository

from aichiver.site_ai.workflow.review import ReviewWorkflow

from aichiver.site_ai.workflow.store import WorkflowStore


class _Commands:
    def __init__(self, db: Session) -> None:
        self.db = db

    def _write(self, operation):
        try:
            result = operation()
            self.db.commit()
            return result
        except BaseException:
            self.db.rollback()
            raise

    def accept(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ):
        return self._write(
            lambda: ReviewWorkflow(WorkflowStore(self.db)).accept(
                job_id,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        )

    def modify(
        self,
        job_id: int,
        *,
        instruction: str,
        expected_digest: str | None,
        expected_review_epoch: int,
    ):
        return self._write(
            lambda: ReviewWorkflow(WorkflowStore(self.db)).modify(
                job_id,
                instruction=instruction,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        )

    def reject(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ):
        return self._write(
            lambda: ReviewWorkflow(WorkflowStore(self.db)).reject(
                job_id,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        )

    def cancel(self, job_id: int):
        return self._write(lambda: WorkflowStore(self.db).request_user_cancel(job_id))


@pytest.fixture()
def api(tmp_path: Path, postgres_session: Session):
    db = postgres_session
    default = tmp_path / "default-package"
    default.mkdir()
    (default / "router.py").write_text("def route(ctx, url):\n    return object()\n")
    (default / "lifecycle.py").write_text(
        "def prepare(ctx):\n    pass\n" "def trial(ctx):\n    pass\n"
    )
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
    )
    repository = PackageRepository(layout)
    releases = PackageReleaseStore(layout, repository)
    releases.deploy_default()
    console = SiteAiConsoleService(
        layout=layout,
        repository=repository,
        releases=releases,
        command_provider=lambda: _Commands(db),
    )
    db.add_all(
        [
            SiteAiPackage(id=0, is_active=True),
            SiteAiPackage(id=1, is_active=True),
        ]
    )
    db.flush()
    db.add(ApexDomain(id=1, apex_hostname="example.com"))
    db.flush()
    db.commit()
    app = build_api_application()
    app.dependency_overrides[console_service] = lambda: console
    app.dependency_overrides[db_session] = lambda: db
    app.dependency_overrides[global_execution_scope] = lambda: SimpleNamespace()
    client = TestClient(app)
    try:
        yield client, db, console
    finally:
        client.close()
