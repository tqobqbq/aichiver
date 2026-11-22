from __future__ import annotations

from tests.helpers.authoring import job_with_conversation

from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from aichiver.application.platform.maintenance import PackageStoreMaintenance
from aichiver.db.enums import LlmOperation, LlmState
from aichiver.db.models import ApexDomain, AuthoringWorkflow, SiteAiPackage
from aichiver.packages.frontend.materialize import (
    FRONTEND_BASE_PLACEHOLDER,
    FrontendRegistrationIdentity,
)
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.repository import PackageRepository, PackageRepositoryError
from aichiver.packages.source.workspaces import CandidateWorkspaceStore

PACKAGE_ID = 7
CURRENT_JOB_ID = 101
FINISHED_JOB_ID = 102


@dataclass(frozen=True, slots=True)
class _Store:
    layout: PackageLayout
    repository: PackageRepository
    exports: CommitExportStore
    workspaces: CandidateWorkspaceStore
    frontend: FrontendReleaseStorage
    current: str
    stale: str
    candidate: str
    finished: str


@pytest.fixture()
def store(tmp_path: Path) -> _Store:
    default_package = tmp_path / "project" / "scripts" / "site_packages" / "0"
    default_package.mkdir(parents=True)
    layout = PackageLayout(tmp_path / "state", default_package)
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    workspaces = CandidateWorkspaceStore(layout)

    def commit(job_id: int, claim_epoch: int, body: bytes) -> str:
        workspaces.prepare(job_id=job_id, source=None).joinpath("router.py").write_bytes(body)
        return repository.commit_candidate(job_id=job_id, claim_epoch=claim_epoch, base_commit=None)

    current = commit(CURRENT_JOB_ID, 1, b"current\n")
    repository.retain_revision(PACKAGE_ID, current)
    stale = commit(CURRENT_JOB_ID, 3, b"stale\n")
    candidate = commit(CURRENT_JOB_ID, 4, b"candidate\n")
    finished = commit(FINISHED_JOB_ID, 1, b"finished\n")
    exports = CommitExportStore(layout, repository)
    for commit_oid in (current, candidate, finished):
        exports.materialize(package_id=PACKAGE_ID, commit_oid=commit_oid)

    frontend = FrontendReleaseStorage(layout.frontend_releases)
    source = tmp_path / "browser-source"
    (source / "frontend" / "dist").mkdir(parents=True)
    (source / "frontend" / "dist" / "index.html").write_text(f'<base href="{FRONTEND_BASE_PLACEHOLDER}">')
    for package_id, revision in ((PACKAGE_ID, current), (PACKAGE_ID, finished), (PACKAGE_ID, stale), (0, "deployment")):
        frontend.materialize(
            package_id=package_id, source_root=source,
            registration=FrontendRegistrationIdentity("console", "frontend/dist"), package_revision=revision,
        )
    return _Store(layout, repository, exports, workspaces, frontend, current, stale, candidate, finished)


def _seed_database(session_factory: sessionmaker[Session], store: _Store) -> None:
    with session_factory() as db:
        db.add(SiteAiPackage(id=0))
        db.add(SiteAiPackage(
            id=PACKAGE_ID, current_commit_oid=store.current,
            frontend_registered_name="console",
        ))
        apexes = [ApexDomain(apex_hostname=name, site_ai_package_id=0) for name in ("a.example", "b.example")]
        db.add_all(apexes)
        db.flush()
        db.add_all([
            job_with_conversation(db,
                id=CURRENT_JOB_ID, apex_domain_id=apexes[0].id, target_package_id=PACKAGE_ID, claim_epoch=4,
                operation=LlmOperation.CHANGE, state=LlmState.AWAITING_REVIEW, candidate_commit_oid=store.candidate,
            ),
            job_with_conversation(db,
                id=FINISHED_JOB_ID, apex_domain_id=apexes[1].id, target_package_id=PACKAGE_ID, claim_epoch=1,
                operation=LlmOperation.CREATE, state=LlmState.SUCCEEDED, candidate_commit_oid=store.finished,
            ),
        ])
        db.commit()


def _run(store: _Store, session_factory: sessionmaker[Session]) -> dict[str, object]:
    return PackageStoreMaintenance(
        session_factory=session_factory, repository=store.repository, exports=store.exports,
        workspaces=store.workspaces, frontend_storage=store.frontend,
    ).run()


def _export_revisions(store: _Store) -> list[str]:
    return sorted(path.name for _package, path in store.exports.entries())


def test_one_pass_reclaims_garbage_and_preserves_every_required_fact(
    store: _Store, postgres_session_factory: sessionmaker[Session],
) -> None:
    _seed_database(postgres_session_factory, store)

    report = _run(store, postgres_session_factory)

    assert (report["status"], report["failed"]) == ("completed", [])
    assert _export_revisions(store) == sorted((store.current, store.candidate))
    assert store.workspaces.job_ids() == [CURRENT_JOB_ID]
    assert [path.name for path in (store.layout.candidate(CURRENT_JOB_ID) / "claims").iterdir()] == ["4"]
    assert store.repository.job_claim_refs() == [(store.layout.job_ref(CURRENT_JOB_ID, 4), store.candidate)]
    assert store.repository.revision_refs(PACKAGE_ID) == [
        (store.layout.revision_ref(PACKAGE_ID, store.current), store.current)
    ]
    assert store.frontend.revisions(PACKAGE_ID) == [store.current]
    assert store.frontend.revisions(0) == ["deployment"]
    assert _run(store, postgres_session_factory) == {"status": "completed", "cleaned": [], "failed": []}


@pytest.mark.parametrize("failing", ["exports", "repository"])
def test_a_failed_step_is_reported_and_the_rerun_finishes(
    store: _Store, postgres_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, failing: str,
) -> None:
    _seed_database(postgres_session_factory, store)

    def crash(*_args: object, **_kwargs: object) -> None:
        raise PackageRepositoryError("volume is unavailable")

    target, method = (store.exports, "discard_path") if failing == "exports" else (store.repository, "collect_garbage")
    monkeypatch.setattr(target, method, crash)
    failed = _run(store, postgres_session_factory)

    assert failed["status"] == "incomplete"
    assert all("PackageRepositoryError: volume is unavailable" in entry for entry in failed["failed"])
    assert store.frontend.revisions(PACKAGE_ID) == [store.current]

    monkeypatch.undo()
    rerun = _run(store, postgres_session_factory)

    assert (rerun["status"], rerun["failed"]) == ("completed", [])
    assert _export_revisions(store) == sorted((store.current, store.candidate))


def test_published_zero_is_retained_and_its_deployment_cache_is_reclaimed(
    store: _Store, postgres_session_factory: sessionmaker[Session], tmp_path: Path,
) -> None:
    _seed_database(postgres_session_factory, store)
    store.repository.retain_revision(0, store.finished)
    published = store.exports.materialize(package_id=0, commit_oid=store.finished)
    source = tmp_path / "zero-static"
    source.mkdir()
    (source / "index.html").write_text("published zero")
    store.frontend.materialize(
        package_id=0, source_root=tmp_path,
        registration=FrontendRegistrationIdentity("shared", "zero-static"),
        package_revision=store.finished,
    )
    with postgres_session_factory.begin() as db:
        package = db.get(SiteAiPackage, 0)
        package.current_commit_oid = store.finished
        package.frontend_registered_name = "shared"
    assert _run(store, postgres_session_factory)["status"] == "completed"
    assert published.source.is_dir()
    assert store.frontend.revisions(0) == [store.finished]
    assert store.frontend.resolve(0, store.finished, "").path.read_text() == "published zero"
