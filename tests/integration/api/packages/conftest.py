from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.db.models import ApexDomain, SiteAiAuthoringPolicy, SiteAiPackage
from aichiver.packages.console.service import SiteAiConsoleService
from aichiver.packages.layout import PackageLayout
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore
from aichiver.authoring.jobs import WorkflowService
from tests.helpers.llm import workflow_executor


@pytest.fixture()
def api(
    tmp_path: Path,
    postgres_session: Session,
    postgres_session_factory: sessionmaker[Session],
):
    db = postgres_session
    default = tmp_path / "default-package"
    default.mkdir()
    (default / "router.py").write_text(
        "def select(url, function_name, kwargs):\n    return None\n"
    )
    (default / "lifecycle.py").write_text(
        "def prepare(): pass\ndef trial(): pass\n"
    )
    layout = PackageLayout(state_root=tmp_path / "state", default_package_root=default)
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    workspaces = CandidateWorkspaceStore(layout)
    workspaces.prepare(job_id=0, source=default)
    initial = repository.commit_candidate(job_id=0, claim_epoch=1, base_commit=None)
    workspaces.discard_job(0)
    exports = CommitExportStore(layout, repository)
    workflow = WorkflowService(
        candidate_validator=lambda *args, **kwargs: pytest.fail("unexpected candidate validation"),
        session_scope=postgres_session_factory,
        package_runtime=SimpleNamespace(
            drain=lambda _package_id, **kwargs: nullcontext(), status_snapshot=lambda: {"runs": []},
        ),
        workspaces=workspaces,
        repository=repository,
        exports=exports,
        frontend_storage=FrontendReleaseStorage(layout.frontend_releases),
        generator=SimpleNamespace(
            cancel=lambda _job_id: None, audit_root=tmp_path / "audit",
            executor=workflow_executor(tmp_path / "runs"), design_principles=lambda: "test principles",
        ),
    )
    console = SiteAiConsoleService(layout=layout, exports=exports, workflow=workflow)
    db.add_all(
        [
            SiteAiPackage(id=0),
            SiteAiPackage(id=1, current_commit_oid=initial),
            SiteAiAuthoringPolicy(
                id=1, success_weight=5, failure_weight=1,
                thresholds=[50, 200, 500], global_notes_auto=True,
            ),
        ]
    )
    db.flush()
    db.add(ApexDomain(id=1, apex_hostname="example.com"))
    db.commit()
    app = create_app()
    app.state.resources = SimpleNamespace(
        console=console, workflow=workflow, session_factory=postgres_session_factory
    )
    app.dependency_overrides[db_session] = lambda: db
    with TestClient(app, headers={"Origin": "http://localhost:8000"}) as client:
        yield client, db, console
    workflow.close()
