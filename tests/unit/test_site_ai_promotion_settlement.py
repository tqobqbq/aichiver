from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.application.plan_process import package_publication_state
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage
from webarchiver.db.session import Base
from webarchiver.site_ai.contracts import SiteAiPackageManifest
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_promotion import (
    MAX_PENDING_REVIEW_DISCARDS,
    _PromotionRollback,
    atomic_site_package_promotion,
    schedule_review_package_files_discard,
)


def test_earlier_after_commit_failure_reconciles_committed_database_without_restoring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine, package, source, target = _promotion_case(tmp_path, monkeypatch)
    original = (target / "router.py").read_bytes()

    def fail_before_promotion_listener(_db: Session) -> None:
        raise RuntimeError("earlier after_commit listener failed")

    event.listen(db, "after_commit", fail_before_promotion_listener)
    try:
        with atomic_site_package_promotion(db, package=package):
            _approve(package)
            db.flush()
        assert (target / "router.py").read_bytes() != original

        with pytest.raises(RuntimeError, match="earlier after_commit"):
            db.commit()
        assert package_publication_state(target, int(package.script_id)).publishing

        event.remove(db, "after_commit", fail_before_promotion_listener)
        db.close()

        assert (target / "router.py").read_text(encoding="utf-8") == "# candidate router\n"
        assert not package_publication_state(target, int(package.script_id)).publishing
        with Session(engine) as verify:
            persisted = verify.get(SiteAiPackage, package.id)
            assert persisted is not None
            assert persisted.status == "approved"
            assert persisted.package_path == str(target)
    finally:
        if event.contains(db, "after_commit", fail_before_promotion_listener):
            event.remove(db, "after_commit", fail_before_promotion_listener)
        db.close()
        engine.dispose()


def test_unknown_database_outcome_retains_new_tree_backup_and_closed_barrier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine, package, _source, target = _promotion_case(tmp_path, monkeypatch)
    original = (target / "router.py").read_bytes()
    monkeypatch.setattr(
        _PromotionRollback,
        "reconcile_database_outcome",
        lambda *_args, **_kwargs: None,
    )
    try:
        with atomic_site_package_promotion(db, package=package):
            _approve(package)
            db.flush()

        db.rollback()

        assert (target / "router.py").read_bytes() != original
        assert package_publication_state(target, int(package.script_id)).publishing
        recoveries = _recovery_dirs(target)
        assert len(recoveries) == 1
        assert (recoveries[0] / "package" / "router.py").read_bytes() == original
        metadata = json.loads((recoveries[0] / "recovery.json").read_text(encoding="utf-8"))
        assert metadata["phase"] == "recovery_required"
        assert metadata["failure_reason"] == "database_outcome_unknown"
    finally:
        db.close()
        engine.dispose()


def test_restore_failure_never_cleans_backup_or_opens_barrier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine, package, _source, target = _promotion_case(tmp_path, monkeypatch)

    def fail_restore(_rollback: _PromotionRollback) -> None:
        raise OSError("restore storage failed")

    monkeypatch.setattr(_PromotionRollback, "restore", fail_restore)
    try:
        with atomic_site_package_promotion(db, package=package):
            _approve(package)
            db.flush()

        db.rollback()

        assert package_publication_state(target, int(package.script_id)).publishing
        recoveries = _recovery_dirs(target)
        assert len(recoveries) == 1
        assert (recoveries[0] / "package" / "router.py").is_file()
        metadata = json.loads((recoveries[0] / "recovery.json").read_text(encoding="utf-8"))
        assert metadata["phase"] == "recovery_required"
        assert metadata["failure_reason"] == "package_restore_failed"
    finally:
        db.close()
        engine.dispose()


def test_nested_rollback_then_root_commit_never_opens_promoted_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine, package, _source, target = _promotion_case(tmp_path, monkeypatch)
    original = (target / "router.py").read_bytes()
    try:
        nested = db.begin_nested()
        with atomic_site_package_promotion(db, package=package):
            _approve(package)
            db.flush()
        assert (target / "router.py").read_bytes() != original

        nested.rollback()
        db.commit()

        assert package_publication_state(target, int(package.script_id)).publishing
        recoveries = _recovery_dirs(target)
        assert len(recoveries) == 1
        metadata = json.loads(
            (recoveries[0] / "recovery.json").read_text(encoding="utf-8")
        )
        assert metadata["failure_reason"] == "nested_transaction_rollback"
        with Session(engine) as verification:
            persisted = verification.get(SiteAiPackage, package.id)
            assert persisted is not None
            assert persisted.status == "candidate"
    finally:
        db.close()
        engine.dispose()


def test_existing_target_symlink_is_rejected_before_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine, package, _source, target = _promotion_case(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.write_text("do not follow", encoding="utf-8")
    (target / "unsafe").symlink_to(outside)
    try:
        with pytest.raises(SitePackageError, match="symlink"):
            with atomic_site_package_promotion(db, package=package):
                pass
        assert not package_publication_state(target, int(package.script_id)).publishing
        assert (target / "unsafe").is_symlink()
        assert _recovery_dirs(target) == []
    finally:
        db.close()
        engine.dispose()


def test_symlinked_promotion_recovery_root_is_rejected_before_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine, package, _source, target = _promotion_case(tmp_path, monkeypatch)
    outside = tmp_path / "outside-runtime"
    outside.mkdir()
    runtime_root = target.parent / ".runtime"
    runtime_root.symlink_to(outside, target_is_directory=True)
    try:
        with pytest.raises(RuntimeError, match="not a plain directory"):
            with atomic_site_package_promotion(db, package=package):
                pass
        assert runtime_root.is_symlink()
        assert list(outside.iterdir()) == []
        assert not package_publication_state(target, int(package.script_id)).publishing
    finally:
        db.close()
        engine.dispose()


def test_symlinked_promotion_recovery_directory_reopens_unmodified_barrier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine, package, _source, target = _promotion_case(tmp_path, monkeypatch)
    outside = tmp_path / "outside-recovery"
    outside.mkdir()
    recovery = target.parent / ".runtime" / "site-package-promotion"
    recovery.parent.mkdir(parents=True)
    recovery.symlink_to(outside, target_is_directory=True)
    try:
        with pytest.raises(SitePackageError, match="not a plain directory"):
            with atomic_site_package_promotion(db, package=package):
                pass
        assert recovery.is_symlink()
        assert list(outside.iterdir()) == []
        assert not package_publication_state(target, int(package.script_id)).publishing
    finally:
        db.close()
        engine.dispose()


def test_second_publisher_cannot_capture_backup_before_first_owns_barrier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine, package, _source, target = _promotion_case(tmp_path, monkeypatch)
    captured = threading.Event()
    resume = threading.Event()
    finished = threading.Event()
    failures: list[BaseException] = []
    original_capture = _PromotionRollback.capture.__func__

    def pause_after_capture(cls, worker_db, **kwargs):
        rollback = original_capture(cls, worker_db, **kwargs)
        if threading.current_thread().name == "publisher-b":
            captured.set()
            if not resume.wait(timeout=10):
                raise TimeoutError("publisher test did not resume")
        return rollback

    class AbortPublisher(RuntimeError):
        pass

    monkeypatch.setattr(
        _PromotionRollback,
        "capture",
        classmethod(pause_after_capture),
    )

    def publish_b() -> None:
        try:
            with Session(engine, expire_on_commit=False) as worker_db:
                worker_package = worker_db.get(SiteAiPackage, package.id)
                assert worker_package is not None
                with pytest.raises(AbortPublisher):
                    with atomic_site_package_promotion(
                        worker_db,
                        package=worker_package,
                    ):
                        raise AbortPublisher("roll back B")
        except BaseException as exc:
            failures.append(exc)
        finally:
            finished.set()

    worker = threading.Thread(target=publish_b, name="publisher-b")
    worker.start()
    try:
        assert captured.wait(timeout=10)
        assert package_publication_state(target, int(package.script_id)).publishing
        with pytest.raises(RuntimeError, match="publication already in progress"):
            with atomic_site_package_promotion(db, package=package):
                pass
    finally:
        resume.set()
        assert finished.wait(timeout=10)
        worker.join(timeout=10)

    assert failures == []
    with atomic_site_package_promotion(db, package=package):
        _approve(package)
        db.flush()
    db.commit()
    assert (target / "router.py").read_text(encoding="utf-8") == "# candidate router\n"
    db.close()
    engine.dispose()


def test_nested_rollback_cancels_review_discard_before_root_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine = _empty_session(tmp_path)
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: scripts_root,
    )
    draft = tmp_path / "review" / "draft"
    draft.mkdir(parents=True)
    try:
        nested = db.begin_nested()
        assert schedule_review_package_files_discard(
            db,
            package=SimpleNamespace(package_path=str(draft)),
        )
        nested.rollback()
        db.commit()
        assert draft.is_dir()
    finally:
        db.close()
        engine.dispose()


def test_review_discard_registry_has_a_hard_root_transaction_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine = _empty_session(tmp_path)
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: tmp_path / "scripts",
    )
    drafts = [tmp_path / "review" / str(index) for index in range(17)]
    for draft in drafts:
        draft.mkdir(parents=True)
    try:
        db.execute(text("SELECT 1"))
        for draft in drafts[:MAX_PENDING_REVIEW_DISCARDS]:
            assert schedule_review_package_files_discard(
                db,
                package=SimpleNamespace(package_path=str(draft)),
            )
        # Scheduling the same inode is idempotent and does not consume budget.
        assert schedule_review_package_files_discard(
            db,
            package=SimpleNamespace(package_path=str(drafts[0])),
        )
        with pytest.raises(SitePackageError, match="too many review package"):
            schedule_review_package_files_discard(
                db,
                package=SimpleNamespace(
                    package_path=str(drafts[MAX_PENDING_REVIEW_DISCARDS])
                ),
            )
        db.rollback()
        assert all(draft.is_dir() for draft in drafts)
    finally:
        db.close()
        engine.dispose()


def test_committed_discard_preserves_replacement_at_same_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine = _empty_session(tmp_path)
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: scripts_root,
    )
    draft = tmp_path / "review" / "draft"
    draft.mkdir(parents=True)
    displaced = tmp_path / "review" / "displaced"
    try:
        db.execute(text("SELECT 1"))
        assert schedule_review_package_files_discard(
            db,
            package=SimpleNamespace(package_path=str(draft)),
        )
        draft.rename(displaced)
        draft.mkdir()
        (draft / "new-owner").write_text("preserve", encoding="utf-8")

        db.commit()

        assert (draft / "new-owner").read_text(encoding="utf-8") == "preserve"
        assert displaced.is_dir()
    finally:
        db.close()
        engine.dispose()


def test_review_discard_refuses_symlinked_draft_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine = _empty_session(tmp_path)
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: tmp_path / "scripts",
    )
    draft = tmp_path / "review" / "draft"
    draft.mkdir(parents=True)
    linked = tmp_path / "linked-draft"
    linked.symlink_to(draft, target_is_directory=True)
    try:
        db.execute(text("SELECT 1"))
        assert not schedule_review_package_files_discard(
            db,
            package=SimpleNamespace(package_path=str(linked)),
        )
        db.commit()
        assert linked.is_symlink()
        assert draft.is_dir()
    finally:
        db.close()
        engine.dispose()


def test_skipped_discard_listener_does_not_replay_in_reused_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine = _empty_session(tmp_path)
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: scripts_root,
    )
    draft = tmp_path / "review" / "draft"
    draft.mkdir(parents=True)

    def fail_before_discard(_db: Session) -> None:
        raise RuntimeError("earlier after_commit listener failed")

    event.listen(db, "after_commit", fail_before_discard)
    try:
        db.execute(text("SELECT 1"))
        schedule_review_package_files_discard(
            db,
            package=SimpleNamespace(package_path=str(draft)),
        )
        with pytest.raises(RuntimeError, match="earlier after_commit"):
            db.commit()
        event.remove(db, "after_commit", fail_before_discard)

        # Closing resets the Session and fires the root transaction-end cleanup.
        db.close()
        db.execute(text("SELECT 1"))
        db.commit()
        assert draft.is_dir()
    finally:
        if event.contains(db, "after_commit", fail_before_discard):
            event.remove(db, "after_commit", fail_before_discard)
        db.close()
        engine.dispose()


def test_reused_session_keeps_promotion_listener_count_and_registry_bounded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, engine, package, _source, _target = _promotion_case(tmp_path, monkeypatch)
    listener_counts = (
        len(list(db.dispatch.after_commit)),
        len(list(db.dispatch.after_rollback)),
        len(list(db.dispatch.after_transaction_end)),
    )
    try:
        for _ in range(3):
            with atomic_site_package_promotion(db, package=package):
                _approve(package)
                db.flush()
            db.rollback()
            assert "webarchiver_pending_package_promotions" not in db.info
            assert package.status == "candidate"
        assert (
            len(list(db.dispatch.after_commit)),
            len(list(db.dispatch.after_rollback)),
            len(list(db.dispatch.after_transaction_end)),
        ) == listener_counts
    finally:
        db.close()
        engine.dispose()


def test_publication_barrier_replace_syncs_only_its_directory_chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.application.plan_process import (
        begin_package_publication,
        finish_package_publication,
    )
    from webarchiver.site_ai import package_durability

    package_dir = tmp_path / "scripts" / "site_packages" / "7"
    synced: list[Path] = []
    real_sync = package_durability.sync_directory_durably

    def record_sync(path: Path) -> None:
        synced.append(Path(path))
        real_sync(path)

    monkeypatch.setattr(package_durability, "sync_directory_durably", record_sync)
    token = begin_package_publication(package_dir, 7)
    try:
        barrier_parent = (
            package_dir.parent / ".runtime" / "plan-execution" / "barriers"
        )
        assert barrier_parent in synced
        assert package_dir.parent in synced
        assert package_dir.parent.parent in synced
    finally:
        finish_package_publication(package_dir, 7, token)


def test_single_directory_durability_does_not_scan_children(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import package_durability

    directory = tmp_path / "many-children"
    directory.mkdir()
    (directory / "child").write_text("not scanned", encoding="utf-8")
    monkeypatch.setattr(
        package_durability.os,
        "scandir",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("single-directory sync scanned children")
        ),
    )

    package_durability.sync_directory_durably(directory)


def _promotion_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Session, object, SiteAiPackage, Path, Path]:
    db, engine = _empty_session(tmp_path)
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: scripts_root,
    )
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    source = tmp_path / "review" / "candidate"
    source.mkdir(parents=True)
    script = CrawlerScript(
        script_path=str(source / "1.py"),
        status=ScriptStatus.TRIAL,
        is_active=False,
    )
    db.add_all([apex, script])
    db.flush()
    target = scripts_root / "site_packages" / str(script.id)
    _write_package(
        source,
        apex_id=int(apex.id),
        script_id=int(script.id),
        crawler_id=int(script.id),
        stem="1",
        marker="candidate",
    )
    _write_package(
        target,
        apex_id=int(apex.id),
        script_id=int(script.id),
        crawler_id=0,
        stem="0",
        marker="old",
    )
    package = SiteAiPackage(
        apex_domain_id=int(apex.id),
        apex_hostname="example.com",
        script_id=int(script.id),
        package_path=str(source),
        package_version="candidate",
        status="candidate",
        staging_run_id="settlement-test",
        manifest_json={},
        contract_json={},
    )
    db.add(package)
    db.commit()
    return db, engine, package, source, target


def _empty_session(tmp_path: Path) -> tuple[Session, object]:
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'promotion-settlement.sqlite'}",
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True, expire_on_commit=False)
    return factory(), engine


def _write_package(
    root: Path,
    *,
    apex_id: int,
    script_id: int,
    crawler_id: int,
    stem: str,
    marker: str,
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{stem}.py").write_text(f"# {marker} crawler\n", encoding="utf-8")
    (root / f"{stem}.codec.html").write_text(f"<script>{marker}</script>\n", encoding="utf-8")
    (root / "router.py").write_text(f"# {marker} router\n", encoding="utf-8")
    manifest = SiteAiPackageManifest(
        apex_hostname="example.com",
        apex_domain_id=apex_id,
        script_id=script_id,
        status="candidate",
        crawlers=[
            {
                "script_id": crawler_id,
                "script": f"{stem}.py",
                "codec": f"{stem}.codec.html",
            }
        ],
    )
    (root / "manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json"), sort_keys=True),
        encoding="utf-8",
    )


def _approve(package: SiteAiPackage) -> None:
    package.status = "approved"
    package.approved_at = datetime.now(UTC)
    package.reviewed_at = package.approved_at
    package.approved_git_commit = "a" * 40


def _recovery_dirs(target: Path) -> list[Path]:
    root = target.parent / ".runtime" / "site-package-promotion"
    return sorted(path for path in root.iterdir() if path.is_dir()) if root.is_dir() else []
