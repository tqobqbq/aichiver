"""Atomic, writable Btrfs branches of PostgreSQL, archives and package storage.

The live subvolume contains ``postgres/``, ``artifacts/`` and ``packages/``.
PostgreSQL recovers the branch like a crash-consistent disk snapshot. No dump,
file-tree copy or archive enumeration occurs when creating a review branch.
"""
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import pwd
import shlex
import subprocess
import tempfile
import time
from uuid import uuid4

from sqlalchemy.engine import make_url, URL

_POSTGRES_START_TIMEOUT_SECONDS = 300


class SnapshotStartupError(RuntimeError):
    """PostgreSQL failed before a candidate received the snapshot."""


def _run(*command: str, timeout: int = 60, check_quotas: bool = False) -> str:
    result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=timeout,
                            env={**os.environ, "LC_ALL": "C"})
    if result.returncode or (check_quotas and "qgroup data inconsistent" in result.stderr):
        raise RuntimeError(f"{Path(command[0]).name}: {(result.stderr or result.stdout).strip()[-4000:]}")
    return result.stdout


def live_root(settings) -> Path:
    if not settings.site_ai_snapshot_root:
        raise RuntimeError("Candidate previews require AICHIVER_SITE_AI_SNAPSHOT_ROOT on Btrfs; full copies are disabled")
    root = Path(settings.site_ai_snapshot_root).resolve(strict=True)
    for actual, expected in ((settings.local_artifact_root, root / "artifacts"),
                             (settings.site_ai_package_store_root, root / "packages")):
        if Path(actual).resolve() != expected:
            raise RuntimeError(f"Snapshot storage must be inside {root}: {expected.name}")
    return root


def preview_path(settings) -> Path:
    parent = live_root(settings).parent / "previews"
    parent.mkdir(mode=0o711, exist_ok=True)
    return parent / f"review-{uuid4().hex}"


def snapshot_usage(path: Path, *, sync: bool = False) -> dict:
    # Quota metadata avoids walking every archive file or loading every Artifact.
    groups = json.loads(_run("btrfs", "--format", "json", "qgroup", "show", "--raw", "-re", "-f",
                            *(("--sync",) if sync else ()), str(path), check_quotas=True))["qgroup-show"]
    if len(groups) != 1:
        raise RuntimeError("Snapshot storage requires Btrfs quotas")
    group = groups[0]
    return {"referenced_bytes": group["referenced"], "exclusive_bytes": group["exclusive"],
            "exclusive_limit_bytes": None if group["max_exclusive"] == "none" else group["max_exclusive"]}


def delete_snapshot(path: Path) -> None:
    if path.exists():
        # Deleting the subvolume releases references; never recursively unlink
        # shared files or change their modes, which would amplify COW writes.
        _run("btrfs", "subvolume", "delete", "--commit-after", str(path))


def cleanup_empty_quotas(volume: Path) -> int:
    """Reap only fully accounted, deleted subvolumes on the dedicated volume.

    The kernel frees subvolume extents asynchronously. Destroying their qgroup
    before its committed counters reach zero invalidates quota accounting on
    Linux 6.8. A later janitor pass removes these tiny records without forcing
    a full filesystem sync or quota rescan on each preview stop.
    """
    groups = json.loads(_run("btrfs", "--format", "json", "qgroup", "show", "--raw", str(volume),
                            check_quotas=True))["qgroup-show"]
    empty = [row for row in groups if row["qgroupid"].startswith("0/") and row["qgroupid"] != "0/5"
             and not row["path"] and not row["parents"] and row["referenced"] == row["exclusive"] == 0]
    for row in empty:
        _run("btrfs", "qgroup", "destroy", row["qgroupid"], str(volume))
    return len(empty)


def _postgres_prefix(data: Path) -> list[str]:
    if os.geteuid() == 0:
        return ["runuser", "-u", pwd.getpwuid(data.stat().st_uid).pw_name, "--"]
    return []


def create_snapshot(settings, destination: Path) -> dict:
    """Capture once; the review manager owns the lifetime of the branch."""
    source = live_root(settings)
    snapshot_usage(source)  # Require usable quota accounting before executing candidate code.
    data = source / "postgres"
    # A physical snapshot must include WAL and every tablespace in the same
    # atomic filesystem view. This deployment deliberately uses no tablespaces.
    if data.is_symlink() or (data / "pg_wal").is_symlink() or any((data / "pg_tblspc").iterdir()):
        raise RuntimeError("Snapshot PostgreSQL requires local PGDATA/WAL and no external tablespaces")
    if destination.exists():
        raise FileExistsError(f"Snapshot destination already exists: {destination}")
    started = time.monotonic()
    captured_at = datetime.now(UTC).isoformat()
    try:
        _run("btrfs", "subvolume", "snapshot", str(source), str(destination))
        _run("btrfs", "qgroup", "limit", "-e", str(settings.site_ai_snapshot_max_exclusive_bytes), str(destination))
        creation_seconds = round(time.monotonic() - started, 4)
        return {"backend": "btrfs", "captured_at": captured_at, "creation_seconds": creation_seconds}
    except BaseException:
        delete_snapshot(destination)
        raise


@contextmanager
def open_snapshot(settings, destination: Path):
    """Start only PostgreSQL on an existing branch; never rerun lifecycle code."""
    version = (destination / "postgres" / "PG_VERSION").read_text().strip()
    if not version.isdecimal():
        raise RuntimeError("Invalid snapshot PostgreSQL version")
    bindir = Path(f"/usr/lib/postgresql/{version}/bin")
    if not (bindir / "pg_ctl").exists():
        raise RuntimeError(f"PostgreSQL {version} server tools are required for snapshot recovery")
    branch_data = destination / "postgres"
    prefix = _postgres_prefix(branch_data)
    owner = branch_data.stat()
    with tempfile.TemporaryDirectory(prefix="aichiver-pg-") as directory:
        work = Path(directory)
        os.chown(work, owner.st_uid, owner.st_gid)
        # The private Unix socket exposes no TCP port. All settings that
        # name writable paths belong to the branch or this temporary root.
        (work / "pg_hba.conf").write_text("local all all trust\n")
        (work / "pg_ident.conf").touch()
        (work / "postgresql.conf").write_text("fsync=on\nfull_page_writes=on\n")
        for configuration in work.iterdir():
            os.chown(configuration, owner.st_uid, owner.st_gid)
        for name in ("postmaster.pid", "postmaster.opts"):
            (branch_data / name).unlink(missing_ok=True)
        options = {
            "config_file": work / "postgresql.conf", "data_directory": branch_data,
            "hba_file": work / "pg_hba.conf", "ident_file": work / "pg_ident.conf",
            "listen_addresses": "", "unix_socket_directories": work,
            "unix_socket_permissions": "0700", "port": "5432", "external_pid_file": "",
            "ssl": "off", "archive_mode": "off", "archive_command": "",
            "restore_command": "", "primary_conninfo": "", "shared_preload_libraries": "",
            "logging_collector": "off", "autovacuum": "off", "shared_buffers": "32MB",
        }
        arguments = shlex.join([part for key, value in options.items() for part in ("-c", f"{key}={value}")])
        try:
            try:
                _run(
                    *prefix, str(bindir / "pg_ctl"), "-D", str(branch_data), "-l", str(work / "postgres.log"),
                    "-o", arguments, "-w", "-t", str(_POSTGRES_START_TIMEOUT_SECONDS), "start",
                    timeout=_POSTGRES_START_TIMEOUT_SECONDS + 15,
                )
            except (RuntimeError, subprocess.TimeoutExpired) as failure:
                log = work / "postgres.log"
                detail = log.read_text(errors="replace")[-4000:] if log.exists() else failure
                raise SnapshotStartupError(f"Snapshot PostgreSQL recovery failed: {detail}") from failure
            yield URL.create("postgresql+psycopg", username="postgres", database=make_url(settings.database_url).database,
                             query={"host": str(work), "port": "5432"}).render_as_string(hide_password=False)
        finally:
            if (branch_data / "postmaster.pid").exists():
                _run(*prefix, str(bindir / "pg_ctl"), "-D", str(branch_data), "-m", "fast", "-w", "stop")


@contextmanager
def writable_snapshot(settings, *, destination: Path | None = None, retain: bool = False):
    destination = destination or preview_path(settings)
    for attempt in range(2):
        with ExitStack() as stack:
            metadata = create_snapshot(settings, destination)
            if not retain:
                stack.callback(delete_snapshot, destination)
            try:
                url = stack.enter_context(open_snapshot(settings, destination))
            except SnapshotStartupError:
                if attempt:
                    raise
                # Discard only our failed branch. Never replay a caller's prepare or trial.
                logging.getLogger(__name__).warning("Retrying PostgreSQL startup on a fresh snapshot", exc_info=True)
                if retain:
                    delete_snapshot(destination)
                continue
            if attempt:
                metadata["startup_retry"] = True
            yield destination, url, metadata
            return
