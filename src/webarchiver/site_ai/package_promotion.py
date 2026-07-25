from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging
import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.exc import UnmappedInstanceError

from webarchiver.db.models import CrawlerScript, SiteAiPackage
from webarchiver.site_ai.contracts import CrawlerArtifactManifest, SiteAiPackageManifest
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_durability import (
    publish_directory_durably,
    sync_directory_durably,
    sync_directory_tree_durably,
)
from webarchiver.site_ai.package_io import (
    ensure_global_assets,
    path_is_under,
    read_json,
    remove_retired_shared_artifacts,
)
from webarchiver.site_ai.package_lineage import validate_package_manifest_identity
from webarchiver.site_ai.package_paths import site_package_dir, site_packages_root
from webarchiver.site_ai.path_safety import PathSafetyError, assert_no_symlinks, resolve_under
from webarchiver.site_ai.path_safety import copytree_no_symlinks


_LOGGER = logging.getLogger(__name__)
_PENDING_REVIEW_DISCARDS_KEY = "webarchiver_pending_review_package_discards"
_REVIEW_DISCARD_LISTENERS_KEY = "webarchiver_review_package_discard_listeners"
MAX_PENDING_REVIEW_DISCARDS = 16
_RECOVERY_PROFILE = "site-ai-package-promotion-recovery-v1"
_RECOVERY_DIRNAME = "site-package-promotion"
_PENDING_PROMOTIONS_KEY = "webarchiver_pending_package_promotions"
_MAX_PENDING_PROMOTION_TRANSACTIONS = 4
_MAX_PROMOTIONS_PER_TRANSACTION = 16


class SitePackagePromotionSettlementError(SitePackageError):
    """A package publication could not be reconciled without risking wrong code."""


@dataclass(frozen=True, slots=True)
class _DirectoryIdentity:
    path: Path
    device: int
    inode: int


def promote_site_package_files(db: Session, *, package: Any) -> Path:
    """Promote one package atomically for callers with no later approval work."""
    with atomic_site_package_promotion(db, package=package) as target_dir:
        return target_dir


@contextmanager
def atomic_site_package_promotion(db: Session, *, package: Any) -> Iterator[Path]:
    """Publish package bytes while keeping a durable, fail-closed rollback point."""
    source_dir = _absolute_path(package.package_path)
    if package.script_id is None:
        raise SitePackageError("site package has no target script_id")
    if package.apex_domain_id is None:
        raise SitePackageError("site package has no apex_domain_id")
    target_script_id = int(package.script_id)
    target_dir = _absolute_path(site_package_dir(target_script_id))
    if not source_dir.is_dir():
        raise SitePackageError(f"site package source does not exist: {source_dir}")
    try:
        assert_no_symlinks(source_dir, label="site package")
        assert_no_symlinks(target_dir, label="production site package")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    source_manifest = validate_package_manifest_identity(
        source_dir,
        expected_script_id=target_script_id,
        expected_apex_domain_id=int(package.apex_domain_id),
        target_dir=target_dir,
    )
    rollback: _PromotionRollback | None = None
    publication_token: str | None = None
    try:
        from webarchiver.application.plan_process import (
            begin_package_publication,
            register_package_publication_owner,
        )

        publication_token = begin_package_publication(target_dir, target_script_id)
        register_package_publication_owner(db, target_script_id, publication_token)
        rollback = _PromotionRollback.capture(
            db,
            package=package,
            source_dir=source_dir,
            target_dir=target_dir,
        )
        rollback.record_publication(publication_token)
        if source_dir != target_dir:
            _apply_promotion(
                db,
                rollback=rollback,
                package=package,
                source_dir=source_dir,
                target_dir=target_dir,
                source_manifest=source_manifest,
            )
        yield target_dir
        _finalize_promotion_after_root_transaction(
            db,
            rollback=rollback,
            target_dir=target_dir,
            target_script_id=target_script_id,
            publication_token=publication_token,
        )
    except BaseException as exc:
        if publication_token is None:
            raise
        if rollback is None:
            try:
                _release_unmodified_publication(
                    db,
                    target_dir=target_dir,
                    target_script_id=target_script_id,
                    publication_token=publication_token,
                )
            except BaseException as settlement_exc:
                raise BaseExceptionGroup(
                    "site package preparation and publication barrier release both failed",
                    [exc, settlement_exc],
                ) from None
            raise
        _restore_failed_promotion(
            db,
            rollback=rollback,
            target_dir=target_dir,
            target_script_id=target_script_id,
            publication_token=publication_token,
            cause=exc,
        )
        raise


def _release_unmodified_publication(
    db: object,
    *,
    target_dir: Path,
    target_script_id: int,
    publication_token: str,
) -> None:
    """Open a gate whose owner failed before changing target package bytes."""

    from webarchiver.application.plan_process import (
        clear_package_publication_owner,
        finish_package_publication,
    )

    try:
        opened = finish_package_publication(
            target_dir,
            target_script_id,
            publication_token,
        )
    finally:
        clear_package_publication_owner(db, target_script_id, publication_token)
    if not opened:
        raise SitePackagePromotionSettlementError(
            "site package preparation failed and its publication barrier token changed; "
            "publication remains fail-closed"
        )


def _finalize_promotion_after_root_transaction(
    db: object,
    *,
    rollback: "_PromotionRollback",
    target_dir: Path,
    target_script_id: int,
    publication_token: str,
) -> None:
    """Retain rollback bytes and the plan gate through the root DB outcome."""

    if not isinstance(db, Session) or not db.in_transaction():
        _release_committed_promotion(
            db,
            rollback=rollback,
            target_dir=target_dir,
            target_script_id=target_script_id,
            publication_token=publication_token,
        )
        return
    rollback.capture_expected_database_state()
    _register_promotion_settlement(
        db,
        rollback=rollback,
        target_dir=target_dir,
        target_script_id=target_script_id,
        publication_token=publication_token,
    )


@dataclass(slots=True)
class _PendingPromotion:
    rollback: "_PromotionRollback"
    target_dir: Path
    target_script_id: int
    publication_token: str
    outcome: str | None = None


@dataclass(slots=True)
class _PromotionBatch:
    transaction: object
    promotions: list[_PendingPromotion]


def _register_promotion_settlement(
    db: Session,
    *,
    rollback: "_PromotionRollback",
    target_dir: Path,
    target_script_id: int,
    publication_token: str,
) -> None:
    transaction = db.get_transaction()
    if transaction is None:
        raise SitePackagePromotionSettlementError(
            "site package promotion lost its root transaction before settlement"
        )
    registry = db.info.setdefault(_PENDING_PROMOTIONS_KEY, {})
    if not isinstance(registry, dict):
        raise SitePackagePromotionSettlementError(
            "site package promotion settlement registry is invalid"
        )
    key = id(transaction)
    batch = registry.get(key)
    if batch is None:
        if len(registry) >= _MAX_PENDING_PROMOTION_TRANSACTIONS:
            raise SitePackagePromotionSettlementError(
                "site package promotion settlement registry is full"
            )
        batch = _PromotionBatch(transaction=transaction, promotions=[])
        registry[key] = batch
    if not isinstance(batch, _PromotionBatch) or batch.transaction is not transaction:
        raise SitePackagePromotionSettlementError(
            "site package promotion transaction identity collided"
        )
    if len(batch.promotions) >= _MAX_PROMOTIONS_PER_TRANSACTION:
        raise SitePackagePromotionSettlementError(
            "too many site package promotions in one root transaction"
        )
    batch.promotions.append(
        _PendingPromotion(
            rollback=rollback,
            target_dir=target_dir,
            target_script_id=target_script_id,
            publication_token=publication_token,
        )
    )


def _promotion_batch_for_current_transaction(db: Session) -> _PromotionBatch | None:
    transaction = db.get_transaction()
    registry = db.info.get(_PENDING_PROMOTIONS_KEY)
    if transaction is None or not isinstance(registry, dict):
        return None
    batch = registry.get(id(transaction))
    return (
        batch
        if isinstance(batch, _PromotionBatch) and batch.transaction is transaction
        else None
    )


@event.listens_for(Session, "after_commit")
def _mark_committed_promotions(db: Session) -> None:
    if db.in_nested_transaction():
        return
    batch = _promotion_batch_for_current_transaction(db)
    if batch is not None:
        for promotion in batch.promotions:
            if promotion.outcome != "cancelled":
                promotion.outcome = "committed"


@event.listens_for(Session, "after_rollback")
def _mark_rolled_back_promotions(db: Session) -> None:
    batch = _promotion_batch_for_current_transaction(db)
    if batch is not None:
        for promotion in batch.promotions:
            promotion.outcome = (
                "cancelled" if db.in_nested_transaction() else "rolled_back"
            )


@event.listens_for(Session, "after_transaction_end")
def _settle_promotions_after_root_transaction(
    db: Session,
    transaction: object,
) -> None:
    if getattr(transaction, "parent", None) is not None:
        return
    registry = db.info.get(_PENDING_PROMOTIONS_KEY)
    if not isinstance(registry, dict):
        return
    batch = registry.get(id(transaction))
    if not isinstance(batch, _PromotionBatch) or batch.transaction is not transaction:
        return
    registry.pop(id(transaction), None)
    if not registry:
        db.info.pop(_PENDING_PROMOTIONS_KEY, None)
    for promotion in batch.promotions:
        try:
            _settle_promotion(db, promotion)
        except Exception:
            # The database outcome is already final. Recovery metadata and the
            # closed barrier are the fail-closed signal; raising here would
            # falsely report a completed commit as failed and skip later
            # transaction-end settlements.
            _LOGGER.exception(
                "site package promotion settlement requires recovery: "
                "package_id=%s recovery=%s",
                promotion.rollback.package_id,
                promotion.rollback.backup_root,
            )


def _settle_promotion(db: Session, promotion: _PendingPromotion) -> None:
    rollback = promotion.rollback
    if promotion.outcome == "cancelled":
        from webarchiver.application.plan_process import clear_package_publication_owner

        rollback.record_failure(
            "nested_transaction_rollback",
            "promotion membership became ambiguous after a nested rollback",
        )
        clear_package_publication_owner(
            db,
            promotion.target_script_id,
            promotion.publication_token,
        )
        _LOGGER.critical(
            "Site package promotion remains gated after a nested rollback: "
            "package_id=%s recovery=%s",
            rollback.package_id,
            rollback.backup_root,
        )
        return
    settled = (
        "committed"
        if promotion.outcome == "committed"
        else rollback.reconcile_database_outcome(
            db,
            rollback_signal=promotion.outcome == "rolled_back",
        )
    )
    if settled == "committed":
        _release_committed_promotion(
            db,
            rollback=rollback,
            target_dir=promotion.target_dir,
            target_script_id=promotion.target_script_id,
            publication_token=promotion.publication_token,
        )
        return
    if settled == "rolled_back":
        _restore_failed_promotion(
            db,
            rollback=rollback,
            target_dir=promotion.target_dir,
            target_script_id=promotion.target_script_id,
            publication_token=promotion.publication_token,
        )
        return
    from webarchiver.application.plan_process import clear_package_publication_owner

    rollback.record_failure(
        "database_outcome_unknown",
        "root transaction ended without a provable commit or rollback",
    )
    clear_package_publication_owner(
        db,
        promotion.target_script_id,
        promotion.publication_token,
    )
    _LOGGER.critical(
        "Site package promotion remains gated because the database outcome is unknown: "
        "package_id=%s recovery=%s",
        rollback.package_id,
        rollback.backup_root,
    )
    raise SitePackagePromotionSettlementError(
        "site package promotion database outcome is unknown; "
        f"publication remains gated and recovery is retained at {rollback.backup_root}"
    )


def _release_committed_promotion(
    db: object,
    *,
    rollback: "_PromotionRollback",
    target_dir: Path,
    target_script_id: int,
    publication_token: str,
) -> None:
    from webarchiver.application.plan_process import (
        clear_package_publication_owner,
        finish_package_publication,
    )

    rollback.record_settled("committed")
    try:
        opened = finish_package_publication(
            target_dir,
            target_script_id,
            publication_token,
        )
    except BaseException as exc:
        rollback.record_failure("publication_barrier_finish_failed", repr(exc))
        raise
    finally:
        clear_package_publication_owner(db, target_script_id, publication_token)
    if not opened:
        rollback.record_failure(
            "publication_barrier_token_lost",
            f"expected publication token {publication_token}",
        )
        raise SitePackagePromotionSettlementError(
            "site package promotion committed but its publication barrier token changed; "
            f"recovery is retained at {rollback.backup_root}"
        )
    rollback.cleanup()


def _restore_failed_promotion(
    db: object,
    *,
    rollback: "_PromotionRollback",
    target_dir: Path,
    target_script_id: int,
    publication_token: str,
    cause: BaseException | None = None,
) -> None:
    from webarchiver.application.plan_process import (
        clear_package_publication_owner,
        finish_package_publication,
    )

    try:
        rollback.restore()
    except BaseException as restore_exc:
        rollback.record_failure("package_restore_failed", repr(restore_exc))
        clear_package_publication_owner(db, target_script_id, publication_token)
        settlement = SitePackagePromotionSettlementError(
            "site package promotion rollback could not restore durable package bytes; "
            f"publication remains gated and recovery is retained at {rollback.backup_root}"
        )
        settlement.__cause__ = restore_exc
        if cause is not None:
            raise BaseExceptionGroup(
                "site package promotion and rollback restoration both failed",
                [cause, settlement],
            ) from None
        raise settlement

    rollback.record_settled("rolled_back")
    try:
        opened = finish_package_publication(
            target_dir,
            target_script_id,
            publication_token,
        )
    except BaseException as finish_exc:
        rollback.record_failure("publication_barrier_finish_failed", repr(finish_exc))
        clear_package_publication_owner(db, target_script_id, publication_token)
        settlement = SitePackagePromotionSettlementError(
            "site package bytes were restored but the publication barrier could not open; "
            f"recovery is retained at {rollback.backup_root}"
        )
        settlement.__cause__ = finish_exc
        if cause is not None:
            raise BaseExceptionGroup(
                "site package promotion and rollback barrier settlement both failed",
                [cause, settlement],
            ) from None
        raise settlement
    finally:
        clear_package_publication_owner(db, target_script_id, publication_token)
    if not opened:
        rollback.record_failure(
            "publication_barrier_token_lost",
            f"expected publication token {publication_token}",
        )
        settlement = SitePackagePromotionSettlementError(
            "site package bytes were restored but the publication barrier token changed; "
            f"recovery is retained at {rollback.backup_root}"
        )
        if cause is not None:
            raise BaseExceptionGroup(
                "site package promotion and rollback barrier settlement both failed",
                [cause, settlement],
            ) from None
        raise settlement
    rollback.cleanup()


def _apply_promotion(
    db: Session,
    *,
    rollback: "_PromotionRollback",
    package: Any,
    source_dir: Path,
    target_dir: Path,
    source_manifest: SiteAiPackageManifest,
) -> None:
    package_dir = target_dir
    if not rollback.target_existed:
        package_dir = rollback.new_tree_dir
        package_dir.mkdir(parents=True, exist_ok=False)
    else:
        target_dir.mkdir(parents=True, exist_ok=True)
    merged_manifest = _merged_manifest(source_manifest, package_dir)
    for src in sorted(p for p in source_dir.rglob("*") if p.is_file()):
        _promote_file(src, source_dir=source_dir, target_dir=package_dir, merged_manifest=merged_manifest)
    remove_retired_shared_artifacts(package_dir)
    if rollback.target_existed:
        assert_no_symlinks(target_dir, label="production site package")
        sync_directory_tree_durably(target_dir)
    else:
        publish_directory_durably(package_dir, target_dir)
    _rewrite_script_paths_under(db, source_dir=source_dir, target_dir=target_dir)
    package.package_path = str(target_dir)
    ensure_global_assets(site_packages_root())
    rollback.record_promoted()


def _plain_int(value: object) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def _absolute_path(value: str | os.PathLike[str]) -> Path:
    return Path(os.path.abspath(os.fspath(Path(value).expanduser())))


def _ensure_plain_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise SitePackageError(
            f"site package recovery directory is unavailable: {path}"
        ) from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise SitePackageError(
            f"site package recovery path is not a plain directory: {path}"
        )


def _timestamp_key(value: object) -> str | None:
    if not isinstance(value, datetime):
        return None
    normalized = (
        value.astimezone(UTC).replace(tzinfo=None)
        if value.tzinfo is not None
        else value
    )
    return normalized.isoformat(timespec="microseconds")


def _set_committed_or_plain(instance: object, key: str, value: object) -> None:
    try:
        set_committed_value(instance, key, value)
    except (AttributeError, KeyError, UnmappedInstanceError):
        setattr(instance, key, value)


@dataclass(frozen=True, slots=True)
class _PackageDatabaseState:
    package_id: int
    apex_domain_id: int
    script_id: int
    staging_run_id: str
    package_path: str
    status: str
    approved_at: str | None
    approved_git_commit: str | None

    @classmethod
    def capture(cls, package: Any) -> "_PackageDatabaseState | None":
        package_id = _plain_int(getattr(package, "id", None))
        apex_domain_id = _plain_int(getattr(package, "apex_domain_id", None))
        script_id = _plain_int(getattr(package, "script_id", None))
        package_path = getattr(package, "package_path", None)
        status = getattr(package, "status", None)
        if (
            package_id is None
            or apex_domain_id is None
            or script_id is None
            or not isinstance(package_path, str)
            or not isinstance(status, str)
        ):
            return None
        git_commit = getattr(package, "approved_git_commit", None)
        return cls(
            package_id=package_id,
            apex_domain_id=apex_domain_id,
            script_id=script_id,
            staging_run_id=str(getattr(package, "staging_run_id", None) or ""),
            package_path=package_path,
            status=status,
            approved_at=_timestamp_key(getattr(package, "approved_at", None)),
            approved_git_commit=(
                str(git_commit) if isinstance(git_commit, str) and git_commit else None
            ),
        )

    def same_identity(self, other: "_PackageDatabaseState") -> bool:
        return (
            self.package_id,
            self.apex_domain_id,
            self.script_id,
            self.staging_run_id,
        ) == (
            other.package_id,
            other.apex_domain_id,
            other.script_id,
            other.staging_run_id,
        )

    def exact_state(self, other: "_PackageDatabaseState") -> bool:
        return self == other

    def proves_committed_approval(self, other: "_PackageDatabaseState") -> bool:
        if not self.same_identity(other) or self.package_path != other.package_path:
            return False
        if self.approved_at is None:
            return self.exact_state(other)
        return (
            self.approved_at == other.approved_at
            and self.approved_git_commit == other.approved_git_commit
        )

    def as_json(self) -> dict[str, object]:
        return {
            "package_id": self.package_id,
            "apex_domain_id": self.apex_domain_id,
            "script_id": self.script_id,
            "staging_run_id": self.staging_run_id,
            "package_path": self.package_path,
            "status": self.status,
            "approved_at": self.approved_at,
            "approved_git_commit": self.approved_git_commit,
        }


class _PromotionRollback:
    def __init__(
        self,
        *,
        package: Any,
        target_dir: Path,
        target_existed: bool,
        backup_root: Path,
        script_paths: list[tuple[Any, str]],
        database_before: _PackageDatabaseState | None,
    ) -> None:
        self.package = package
        self.target_dir = target_dir
        self.target_existed = target_existed
        self.backup_root = backup_root
        self.script_paths = script_paths
        self.original_package_path = str(package.package_path)
        self.database_before = database_before
        self.database_after: _PackageDatabaseState | None = None
        self._metadata_extras: dict[str, object] = {}

    @property
    def package_id(self) -> int | None:
        return self.database_before.package_id if self.database_before is not None else None

    @property
    def metadata_path(self) -> Path:
        return self.backup_root / "recovery.json"

    @property
    def backup_package_dir(self) -> Path:
        return self.backup_root / "package"

    @property
    def new_tree_dir(self) -> Path:
        return self.backup_root / "new-tree"

    @classmethod
    def capture(
        cls,
        db: Session,
        *,
        package: Any,
        source_dir: Path,
        target_dir: Path,
    ) -> "_PromotionRollback":
        runtime_root = target_dir.parent / ".runtime"
        recovery_parent = runtime_root / _RECOVERY_DIRNAME
        _ensure_plain_directory(runtime_root)
        _ensure_plain_directory(recovery_parent)
        backup_root = Path(
            tempfile.mkdtemp(
                prefix=f"{int(package.script_id)}-",
                dir=str(recovery_parent),
            )
        )
        target_existed = target_dir.exists()
        try:
            if target_existed:
                if not target_dir.is_dir():
                    raise SitePackageError(f"site package target is not a directory: {target_dir}")
                assert_no_symlinks(target_dir, label="production site package")
                copytree_no_symlinks(target_dir, backup_root / "package")
            source_prefix = str(source_dir).rstrip("/") + "/"
            rows = list(
                db.query(CrawlerScript)
                .filter(CrawlerScript.script_path.startswith(source_prefix))
                .all()
            )
            script_paths = [(row, str(row.script_path)) for row in rows]
            rollback = cls(
                package=package,
                target_dir=target_dir,
                target_existed=target_existed,
                backup_root=backup_root,
                script_paths=script_paths,
                database_before=_PackageDatabaseState.capture(package),
            )
            rollback._write_metadata(phase="captured")
            sync_directory_tree_durably(backup_root)
            for directory in (
                recovery_parent,
                recovery_parent.parent,
                target_dir.parent,
                target_dir.parent.parent,
            ):
                sync_directory_durably(directory)
            return rollback
        except BaseException:
            shutil.rmtree(backup_root, ignore_errors=True)
            raise

    def restore(self) -> None:
        self._write_metadata(phase="restoring")
        displaced = self.backup_root / "uncommitted-tree"
        if displaced.exists():
            raise SitePackagePromotionSettlementError(
                f"promotion recovery destination already exists: {displaced}"
            )
        if self.target_dir.exists() or self.target_dir.is_symlink():
            os.rename(self.target_dir, displaced)
            sync_directory_durably(self.target_dir.parent)
            sync_directory_durably(self.backup_root)
        if self.target_existed:
            restore_tree = self.backup_root / "restore-tree"
            copytree_no_symlinks(self.backup_package_dir, restore_tree)
            publish_directory_durably(restore_tree, self.target_dir)
        else:
            sync_directory_durably(self.target_dir.parent)
        self._restore_object_state()
        self._write_metadata(phase="restored")

    def _restore_object_state(self) -> None:
        _set_committed_or_plain(self.package, "package_path", self.original_package_path)
        for row, script_path in self.script_paths:
            _set_committed_or_plain(row, "script_path", script_path)

    def record_publication(self, publication_token: str) -> None:
        self._write_metadata(
            phase="barrier_closed",
            extras={"publication_token": publication_token},
        )

    def record_promoted(self) -> None:
        self._write_metadata(phase="promoted")

    def capture_expected_database_state(self) -> None:
        self.database_after = _PackageDatabaseState.capture(self.package)
        self._write_metadata(
            phase="awaiting_database_settlement",
            extras={
                "database_after": (
                    self.database_after.as_json()
                    if self.database_after is not None
                    else None
                )
            },
        )

    def reconcile_database_outcome(
        self,
        db: Session,
        *,
        rollback_signal: bool,
    ) -> str | None:
        before = self.database_before
        after = self.database_after
        if before is None or after is None:
            return "rolled_back" if rollback_signal else None
        try:
            bind = db.get_bind()
            independent_bind = getattr(bind, "engine", bind)
            with Session(
                bind=independent_bind,
                autoflush=False,
                expire_on_commit=False,
            ) as verification:
                row = verification.get(SiteAiPackage, before.package_id)
                observed = _PackageDatabaseState.capture(row) if row is not None else None
        except Exception as exc:
            self.record_failure("database_reconciliation_failed", repr(exc))
            return None
        if observed is not None and after.proves_committed_approval(observed):
            self._write_metadata(
                phase="database_commit_confirmed",
                extras={"database_observed": observed.as_json()},
            )
            return "committed"
        if observed is not None and before.exact_state(observed):
            self._write_metadata(
                phase="database_rollback_confirmed",
                extras={"database_observed": observed.as_json()},
            )
            return "rolled_back"
        self._write_metadata(
            phase="database_outcome_unknown",
            extras={
                "database_observed": observed.as_json() if observed is not None else None
            },
        )
        return None

    def record_settled(self, outcome: str) -> None:
        self._write_metadata(phase=f"settled_{outcome}")

    def record_failure(self, reason: str, detail: str) -> None:
        try:
            self._write_metadata(
                phase="recovery_required",
                extras={"failure_reason": reason, "failure_detail": detail[:1000]},
            )
        except BaseException:
            _LOGGER.exception(
                "Failed to update site package promotion recovery metadata: recovery=%s",
                self.backup_root,
            )

    def _write_metadata(
        self,
        *,
        phase: str,
        extras: dict[str, object] | None = None,
    ) -> None:
        self._metadata_extras.update(extras or {})
        payload: dict[str, object] = {
            "profile": _RECOVERY_PROFILE,
            "phase": phase,
            "recorded_at": datetime.now(UTC).isoformat(),
            "target_dir": str(self.target_dir),
            "target_existed": self.target_existed,
            "original_package_path": self.original_package_path,
            "database_before": (
                self.database_before.as_json()
                if self.database_before is not None
                else None
            ),
        }
        payload.update(self._metadata_extras)
        descriptor, temporary = tempfile.mkstemp(
            prefix=".recovery.",
            dir=str(self.backup_root),
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.metadata_path)
            sync_directory_durably(self.backup_root)
        except BaseException:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            raise

    def cleanup(self) -> bool:
        try:
            shutil.rmtree(self.backup_root)
            sync_directory_durably(self.backup_root.parent)
        except FileNotFoundError:
            return True
        except Exception:
            _LOGGER.exception(
                "Committed site package left an unreferenced promotion recovery orphan: %s",
                self.backup_root,
            )
            return False
        return True


def discard_review_package_files(*, package: Any) -> bool:
    identity = _discardable_review_package_identity(package)
    if identity is None or not _same_plain_directory(identity):
        return False
    shutil.rmtree(identity.path)
    return True


def schedule_review_package_files_discard(
    db: Session,
    *,
    package: Any,
) -> bool:
    """Delete a rejected draft only after its owning root DB commit."""

    identity = _discardable_review_package_identity(package)
    if identity is None:
        return False
    pending = db.info.setdefault(_PENDING_REVIEW_DISCARDS_KEY, set())
    if identity not in pending and len(pending) >= MAX_PENDING_REVIEW_DISCARDS:
        raise SitePackageError(
            "too many review package discards in one root transaction"
        )
    pending.add(identity)
    if not db.info.get(_REVIEW_DISCARD_LISTENERS_KEY):
        event.listen(db, "after_commit", _discard_committed_review_packages)
        event.listen(db, "after_rollback", _cancel_review_package_discards)
        event.listen(
            db,
            "after_transaction_end",
            _discard_unsettled_review_package_discards,
        )
        db.info[_REVIEW_DISCARD_LISTENERS_KEY] = True
    return True


def _discardable_review_package_identity(package: Any) -> _DirectoryIdentity | None:
    lexical = _absolute_path(package.package_path)
    path = lexical.resolve(strict=False)
    if path != lexical:
        return None
    production_root = site_packages_root().resolve(strict=False)
    if path_is_under(path, production_root):
        return None
    try:
        metadata = path.lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(metadata.st_mode):
        return None
    return _DirectoryIdentity(path, metadata.st_dev, metadata.st_ino)


def _same_plain_directory(identity: _DirectoryIdentity) -> bool:
    try:
        metadata = identity.path.lstat()
    except OSError:
        return False
    return (
        stat.S_ISDIR(metadata.st_mode)
        and metadata.st_dev == identity.device
        and metadata.st_ino == identity.inode
        and not path_is_under(
            identity.path,
            site_packages_root().resolve(strict=False),
        )
    )


def _discard_committed_review_packages(db: Session) -> None:
    if db.in_nested_transaction():
        return
    identities = tuple(
        sorted(
            db.info.pop(_PENDING_REVIEW_DISCARDS_KEY, set()),
            key=lambda item: str(item.path),
        )
    )
    for identity in identities:
        try:
            if _same_plain_directory(identity):
                shutil.rmtree(identity.path)
        except Exception:
            _LOGGER.exception(
                "Failed to remove committed review package %s",
                identity.path,
            )


def _cancel_review_package_discards(db: Session) -> None:
    # A SAVEPOINT rollback makes membership in the surviving root transaction
    # ambiguous. Losing a cleanup is safe; replaying it could delete a live draft.
    db.info.pop(_PENDING_REVIEW_DISCARDS_KEY, None)


def _discard_unsettled_review_package_discards(
    db: Session,
    transaction: object,
) -> None:
    if getattr(transaction, "parent", None) is None:
        db.info.pop(_PENDING_REVIEW_DISCARDS_KEY, None)


def _promote_file(
    src: Path,
    *,
    source_dir: Path,
    target_dir: Path,
    merged_manifest: SiteAiPackageManifest | None,
) -> None:
    relative = src.relative_to(source_dir)
    try:
        dest = resolve_under(target_dir, str(relative), label="promoted package file")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = src.read_bytes()
    if _is_numbered_crawler_artifact(relative) and dest.exists():
        if dest.read_bytes() != payload:
            raise SitePackageError(f"refusing to overwrite immutable crawler artifact: {relative}")
        return
    if relative == Path("manifest.json") and merged_manifest is not None:
        payload = json.dumps(
            merged_manifest.model_dump(mode="json", exclude_none=True),
            indent=2,
            sort_keys=True,
        ).encode("utf-8") + b"\n"
    fd, temporary = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(temporary, dest)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _is_numbered_crawler_artifact(relative: Path) -> bool:
    name = relative.name
    if relative.suffix == ".py" and relative.stem.isdigit():
        return True
    if name.endswith(".codec.html") and name[:-len(".codec.html")].isdigit():
        return True
    return False


def _merged_manifest(source: SiteAiPackageManifest, target_dir: Path) -> SiteAiPackageManifest:
    target_path = target_dir / "manifest.json"
    if not target_path.is_file():
        return source
    target = SiteAiPackageManifest.model_validate(read_json(target_path))
    rows: dict[int, CrawlerArtifactManifest] = {}
    for row in target.crawlers:
        rows[row.script_id] = row.model_copy(update={"active": False})
    for row in source.crawlers:
        rows[row.script_id] = row.model_copy(update={"active": True})
    source.crawlers = sorted(rows.values(), key=lambda item: item.script_id)
    return source


def _rewrite_script_paths_under(db: Session, *, source_dir: Path, target_dir: Path) -> None:
    source_prefix = str(source_dir).rstrip("/") + "/"
    rows = (
        db.query(CrawlerScript)
        .filter(CrawlerScript.script_path.startswith(source_prefix))
        .all()
    )
    for row in rows:
        old_path = Path(row.script_path).expanduser().resolve(strict=False)
        if not path_is_under(old_path, source_dir):
            continue
        relative = old_path.relative_to(source_dir)
        row.script_path = str(target_dir / relative)


__all__ = [
    "MAX_PENDING_REVIEW_DISCARDS",
    "atomic_site_package_promotion",
    "discard_review_package_files",
    "promote_site_package_files",
    "schedule_review_package_files_discard",
]
