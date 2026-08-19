"""Canonical candidate ownership, claim, review, and seal records."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
from typing import Callable

from .files import (
    _path_exists,
    _read_stable_plain_file,
    _replace_file,
    _sync_directory,
    _sync_file,
)
from .models import (
    CandidateReview,
    CandidateScope,
    CandidateSeal,
    CandidateStoreError,
    _job_id,
    _package_id,
    _positive_int,
)


MANIFEST_NAME = "seal.json"
TREE_NAME = "tree"
REVIEWED_NAME = "reviewed.json"
CLAIM_NAME = "claim.json"

_MANIFEST_VERSION = 1
_REVIEW_VERSION = 1
_OWNER_VERSION = 1


def manifest_bytes(seal: CandidateSeal) -> bytes:
    return _canonical_json(
        {
            "creator_epoch": seal.creator_epoch,
            "digest": seal.digest,
            "job_id": seal.job_id,
            "version": _MANIFEST_VERSION,
        }
    )


def review_bytes(review: CandidateReview) -> bytes:
    return _canonical_json(
        {
            "digest": review.digest,
            "job_id": review.job_id,
            "reviewed_epoch": review.reviewed_epoch,
            "version": _REVIEW_VERSION,
        }
    )


def claim_bytes(scope: CandidateScope) -> bytes:
    return _canonical_json(
        {
            "claim_epoch": scope.claim_epoch,
            "job_id": scope.job_id,
            "version": _MANIFEST_VERSION,
        }
    )


def owner_bytes(*, job_id: int, package_id: int) -> bytes:
    return _canonical_json(
        {
            "job_id": _job_id(job_id),
            "package_id": _package_id(package_id),
            "version": _OWNER_VERSION,
        }
    )


def bind_owner(
    path: Path,
    *,
    job_id: int,
    package_id: int,
    write_file: Callable[..., None],
) -> None:
    expected = _package_id(package_id)
    if _path_exists(path):
        observed = read_owner(path, expected_job_id=job_id)
        if observed != expected:
            raise CandidateStoreError(
                "candidate job is already bound to another package"
            )
        _sync_file(path)
        _sync_directory(path.parent)
        return
    temporary = path.with_name(f".{path.name}.pending")
    if _path_exists(temporary):
        try:
            metadata = temporary.lstat()
        except OSError as exc:
            raise CandidateStoreError(
                "candidate owner pending file cannot be inspected"
            ) from exc
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
        ):
            raise CandidateStoreError(
                "candidate owner pending path is not a private plain file"
            )
        temporary.unlink()
        _sync_directory(path.parent)
    try:
        write_file(
            temporary,
            owner_bytes(job_id=job_id, package_id=expected),
            mode=0o600,
        )
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def require_owner(
    path: Path,
    *,
    job_id: int,
    expected_package_id: int,
) -> None:
    expected = _package_id(expected_package_id, label="expected_package_id")
    if read_owner(path, expected_job_id=job_id) != expected:
        raise CandidateStoreError("candidate job belongs to another package")


def read_owner(path: Path, *, expected_job_id: int) -> int:
    if not _path_exists(path):
        raise CandidateStoreError("candidate package owner marker is missing")
    try:
        raw = _read_stable_plain_file(path, max_bytes=1024)
        value = json.loads(raw)
    except CandidateStoreError:
        raise
    except (ValueError, TypeError) as exc:
        raise CandidateStoreError(
            "candidate package owner marker is unreadable"
        ) from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"job_id", "package_id", "version"}
        or value.get("version") != _OWNER_VERSION
        or isinstance(value.get("job_id"), bool)
        or not isinstance(value.get("job_id"), int)
        or isinstance(value.get("package_id"), bool)
        or not isinstance(value.get("package_id"), int)
        or value.get("job_id") != expected_job_id
    ):
        raise CandidateStoreError("candidate package owner marker is malformed")
    package = _package_id(value["package_id"])
    if raw != owner_bytes(job_id=expected_job_id, package_id=package):
        raise CandidateStoreError("candidate package owner marker is not canonical")
    return package


def read_claim_epoch(path: Path, *, expected_job_id: int) -> int | None:
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise CandidateStoreError("candidate claim marker is not a plain file")
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, ValueError, TypeError) as exc:
        raise CandidateStoreError("candidate claim marker is unreadable") from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"claim_epoch", "job_id", "version"}
        or value.get("version") != _MANIFEST_VERSION
        or isinstance(value.get("claim_epoch"), bool)
        or not isinstance(value.get("claim_epoch"), int)
        or isinstance(value.get("job_id"), bool)
        or not isinstance(value.get("job_id"), int)
    ):
        raise CandidateStoreError("candidate claim marker is malformed")
    if value["job_id"] != expected_job_id:
        raise CandidateStoreError("candidate claim marker belongs to another job")
    return _positive_int(value["claim_epoch"], label="claim_epoch")


def read_reviewed_pointer(
    path: Path,
    *,
    allow_missing: bool = False,
) -> CandidateReview | None:
    if not path.exists() and not path.is_symlink():
        if allow_missing:
            return None
        raise CandidateStoreError("reviewed candidate pointer is missing")
    if path.is_symlink() or not path.is_file():
        raise CandidateStoreError("reviewed candidate pointer is not a plain file")
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError, TypeError) as exc:
        raise CandidateStoreError("reviewed candidate pointer is unreadable") from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"digest", "job_id", "reviewed_epoch", "version"}
        or value.get("version") != _REVIEW_VERSION
        or isinstance(value.get("job_id"), bool)
        or not isinstance(value.get("job_id"), int)
        or isinstance(value.get("reviewed_epoch"), bool)
        or not isinstance(value.get("reviewed_epoch"), int)
        or not isinstance(value.get("digest"), str)
    ):
        raise CandidateStoreError("reviewed candidate pointer is malformed")
    try:
        seal = CandidateSeal(
            job_id=value["job_id"],
            digest=value["digest"],
            creator_epoch=value["reviewed_epoch"],
        )
    except (ValueError, TypeError) as exc:
        raise CandidateStoreError("reviewed candidate pointer is malformed") from exc
    return CandidateReview(seal=seal)


def unlink_pointer(path: Path) -> bool:
    if not path.exists() and not path.is_symlink():
        return False
    try:
        if path.is_symlink() or not path.is_file():
            raise CandidateStoreError("candidate pointer to remove is not a plain file")
        path.unlink()
    except FileNotFoundError:
        return False
    _sync_directory(path.parent)
    return True


def read_manifest(path: Path) -> dict[str, object]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, ValueError, TypeError) as exc:
        raise CandidateStoreError("candidate seal manifest is unreadable") from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"creator_epoch", "digest", "job_id", "version"}
        or value.get("version") != _MANIFEST_VERSION
        or isinstance(value.get("job_id"), bool)
        or not isinstance(value.get("job_id"), int)
        or isinstance(value.get("creator_epoch"), bool)
        or not isinstance(value.get("creator_epoch"), int)
        or not isinstance(value.get("digest"), str)
    ):
        raise CandidateStoreError("candidate seal manifest is malformed")
    return value


def replace_record(
    path: Path,
    data: bytes,
    *,
    write_file: Callable[..., None],
) -> None:
    _replace_file(path, data, write_file=write_file)


def _canonical_json(value: dict[str, object]) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
        + b"\n"
    )
