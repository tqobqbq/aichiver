from __future__ import annotations

import logging
from pathlib import Path
import subprocess

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.db.models import Base, SiteAiPackage
from webarchiver.site_ai.git_settlement import schedule_approval_git_publication
from webarchiver.site_ai.gitops import (
    prepare_approval_package_commit,
    publish_prepared_package_commit,
)


def test_database_commit_cas_publishes_final_ref_and_deletes_prepared_ref(
    tmp_path: Path,
) -> None:
    db, engine, package, repo = _case(tmp_path)
    prepared = _prepare(package)

    package.status = "approved"
    package.approved_git_commit = prepared.commit
    schedule_approval_git_publication(db, prepared)
    assert _ref(repo, prepared.final_ref) is None

    db.commit()

    assert _ref(repo, prepared.final_ref) == prepared.commit
    assert _ref(repo, prepared.prepared_ref) is None
    db.close()
    engine.dispose()


def test_database_rollback_only_releases_prepared_ref(tmp_path: Path) -> None:
    db, engine, package, repo = _case(tmp_path)
    prepared = _prepare(package)
    package.status = "approved"
    package.approved_git_commit = prepared.commit
    schedule_approval_git_publication(db, prepared)

    db.rollback()

    assert _ref(repo, prepared.final_ref) is None
    assert _ref(repo, prepared.prepared_ref) is None
    db.close()
    engine.dispose()


def test_nested_rollback_retains_prepared_ref_without_later_root_publication(
    tmp_path: Path,
) -> None:
    db, engine, package, repo = _case(tmp_path)
    prepared = _prepare(package)
    nested = db.begin_nested()
    package.status = "approved"
    package.approved_git_commit = prepared.commit
    schedule_approval_git_publication(db, prepared)

    nested.rollback()
    db.commit()

    assert _ref(repo, prepared.final_ref) is None
    assert _ref(repo, prepared.prepared_ref) == prepared.commit
    db.refresh(package)
    assert package.status == "candidate"
    assert package.approved_git_commit is None
    db.close()
    engine.dispose()


def test_skipped_after_commit_signal_reconciles_durable_database_commit(
    tmp_path: Path,
) -> None:
    db, engine, package, repo = _case(tmp_path)
    prepared = _prepare(package)

    def fail_after_commit(_db: Session) -> None:
        raise RuntimeError("earlier listener failed")

    event.listen(db, "after_commit", fail_after_commit)
    try:
        package.status = "approved"
        package.approved_git_commit = prepared.commit
        schedule_approval_git_publication(db, prepared)

        with pytest.raises(RuntimeError, match="earlier listener failed"):
            db.commit()

        event.remove(db, "after_commit", fail_after_commit)
        db.close()
        assert _ref(repo, prepared.final_ref) == prepared.commit
        assert _ref(repo, prepared.prepared_ref) is None
        with Session(engine) as verification:
            persisted = verification.get(SiteAiPackage, package.id)
            assert persisted is not None
            assert persisted.approved_git_commit == prepared.commit
    finally:
        if event.contains(db, "after_commit", fail_after_commit):
            event.remove(db, "after_commit", fail_after_commit)
        db.close()
        engine.dispose()


def test_final_ref_cas_failure_after_database_commit_retains_prepared_ref(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, engine, package, repo = _case(tmp_path)
    prepared = _prepare(package)
    competing = prepare_approval_package_commit(
        package_path=package.package_path,
        apex_hostname=package.apex_hostname,
        package_id=package.id,
        message="competing publication",
    )
    assert competing is not None
    publish_prepared_package_commit(competing)
    caplog.set_level(logging.ERROR, logger="webarchiver.site_ai.git_settlement")

    package.status = "approved"
    package.approved_git_commit = prepared.commit
    schedule_approval_git_publication(db, prepared)
    db.commit()

    assert _ref(repo, prepared.final_ref) == competing.commit
    assert _ref(repo, prepared.prepared_ref) == prepared.commit
    assert "settlement failed" in caplog.text
    db.close()
    engine.dispose()


def _case(
    tmp_path: Path,
) -> tuple[Session, object, SiteAiPackage, Path]:
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'git-settlement.sqlite'}",
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True, expire_on_commit=False)
    db = factory()
    repo = tmp_path / "repo"
    package_dir = repo / "site_packages" / "7"
    package_dir.mkdir(parents=True)
    (package_dir / "manifest.json").write_text("candidate\n", encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    package = SiteAiPackage(
        id=7,
        apex_domain_id=1,
        script_id=1,
        apex_hostname="example.com",
        package_path=str(package_dir),
        package_version="candidate",
        status="candidate",
        staging_run_id="git-settlement",
        contract_json={},
    )
    db.add(package)
    db.commit()
    return db, engine, package, repo


def _prepare(package: SiteAiPackage):
    prepared = prepare_approval_package_commit(
        package_path=package.package_path,
        apex_hostname=package.apex_hostname,
        package_id=package.id,
    )
    assert prepared is not None
    return prepared


def _ref(repo: Path, ref: str) -> str | None:
    result = _git(repo, "rev-parse", "--verify", "--quiet", ref, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def _git(
    repo: Path,
    *args: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    repo.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=check,
        capture_output=True,
        text=True,
    )
