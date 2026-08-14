from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPO_ROOT / "src"
for _root in (str(SOURCE_ROOT), str(REPO_ROOT)):
    while _root in sys.path:
        sys.path.remove(_root)
sys.path[:0] = [str(SOURCE_ROOT), str(REPO_ROOT)]

from webarchiver.site_ai.knowledge_review import (  # noqa: E402
    inspect_candidate_review_snapshot,
    promote_candidate_review_snapshot,
)
from webarchiver.site_ai.review_assets import (  # noqa: E402
    CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES,
    approved_knowledge_sha256,
)


_RECEIPT_DIRECTORY = "promotion-receipts"
_RECEIPT_PROFILE = "webarchiver-site-ai-knowledge-promotion-receipt-v1"
_PENDING_PROFILE = "webarchiver-site-ai-knowledge-promotion-intent-v1"
_MAX_RECEIPT_BYTES = 64 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_IDENTITY_KEYS = (
    "snapshot_sha256",
    "candidate_path",
    "candidate_sha256",
    "approved_path",
    "previous_approved_sha256",
    "approved_sha256",
    "approved_bytes",
    "reviewed_generic_attestation",
)


def _json(value: object, *, pretty: bool = True) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
    )


def _absolute_lexical_path(path: Path, *, label: str) -> Path:
    expanded = Path(path).expanduser()
    if ".." in expanded.parts:
        raise ValueError(f"{label} path must not contain parent traversal")
    return Path(os.path.abspath(os.fspath(expanded)))


def _directory_open_flags() -> int:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise RuntimeError("safe promotion receipts require no-follow directory opens")
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def _open_plain_directory(path: Path) -> int:
    """Open an absolute directory while refusing every symlink component."""

    absolute = _absolute_lexical_path(path, label="directory")
    flags = _directory_open_flags()
    descriptor = os.open(absolute.anchor, flags)
    try:
        for part in absolute.parts[1:]:
            next_descriptor = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _read_fd_bounded(descriptor: int, *, max_bytes: int, label: str) -> bytes:
    metadata = os.fstat(descriptor)
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > max_bytes:
        raise ValueError(f"{label} must be a bounded plain file")
    chunks: list[bytes] = []
    remaining = max_bytes + 1
    while remaining:
        chunk = os.read(descriptor, min(64 * 1024, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    payload = b"".join(chunks)
    if len(payload) > max_bytes:
        raise ValueError(f"{label} must be a bounded plain file")
    return payload


def _read_reviewed_file(path: Path) -> str:
    absolute = _absolute_lexical_path(path, label="reviewed content")
    parent_descriptor = _open_plain_directory(absolute.parent)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(absolute.name, flags, dir_fd=parent_descriptor)
        try:
            payload = _read_fd_bounded(
                descriptor,
                max_bytes=CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES,
                label="reviewed content",
            )
        finally:
            os.close(descriptor)
    except OSError as exc:
        raise ValueError("reviewed content file is unavailable") from exc
    finally:
        os.close(parent_descriptor)
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("reviewed content must be a bounded plain UTF-8 file") from exc


def _canonical_markdown_path(value: object, *, label: str) -> str:
    raw = str(value or "")
    if (
        not raw
        or raw != raw.strip()
        or raw.startswith("/")
        or "\\" in raw
        or any(ord(character) < 32 or ord(character) == 127 for character in raw)
    ):
        raise ValueError(f"{label} path is unsafe")
    path = Path(raw)
    if (
        path.is_absolute()
        or path.suffix.lower() != ".md"
        or any(part in {"", ".", ".."} for part in path.parts)
        or path.as_posix() != raw
    ):
        raise ValueError(f"{label} path is unsafe")
    return raw


def _require_sha256(value: object, *, label: str) -> str:
    normalized = str(value or "")
    if _SHA256_RE.fullmatch(normalized) is None:
        raise ValueError(f"{label} SHA-256 is invalid")
    return normalized


def _require_approved_state(value: object) -> str:
    normalized = str(value or "").strip().lower()
    if normalized != "absent" and _SHA256_RE.fullmatch(normalized) is None:
        raise ValueError("expected approved state must be absent or lowercase SHA-256")
    return normalized


def _promotion_identity(
    *,
    snapshot_sha256: object,
    candidate_path: object,
    candidate_sha256: object,
    approved_path: object,
    previous_approved_sha256: object,
    reviewed_content: str,
) -> dict[str, object]:
    payload = reviewed_content.encode("utf-8")
    return {
        "snapshot_sha256": _require_sha256(
            snapshot_sha256,
            label="expected candidate review snapshot",
        ),
        "candidate_path": _canonical_markdown_path(
            candidate_path,
            label="candidate",
        ),
        "candidate_sha256": _require_sha256(
            candidate_sha256,
            label="expected candidate topic",
        ),
        "approved_path": _canonical_markdown_path(
            approved_path,
            label="approved",
        ),
        "previous_approved_sha256": _require_approved_state(
            previous_approved_sha256
        ),
        "approved_sha256": hashlib.sha256(payload).hexdigest(),
        "approved_bytes": len(payload),
        "reviewed_generic_attestation": True,
    }


def _receipt_id(identity: dict[str, object]) -> str:
    canonical = _json(
        {"profile": _PENDING_PROFILE, **identity},
        pretty=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _pending_payload(identity: dict[str, object]) -> dict[str, object]:
    return {"status": "pending", "profile": _PENDING_PROFILE, **identity}


def _validate_pending(value: object, identity: dict[str, object]) -> dict[str, object]:
    expected = _pending_payload(identity)
    if value != expected:
        raise ValueError("promotion receipt pending intent conflicts with this request")
    return expected


def _validate_receipt(value: object, identity: dict[str, object]) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != {
        "status",
        "profile",
        "promoted_at",
        *_IDENTITY_KEYS,
        "receipt_recovered",
    }:
        raise ValueError("promotion receipt is malformed")
    if (
        value.get("status") != "promoted"
        or value.get("profile") != _RECEIPT_PROFILE
        or not isinstance(value.get("promoted_at"), str)
        or not str(value["promoted_at"]).strip()
        or not isinstance(value.get("receipt_recovered"), bool)
        or any(value.get(key) != identity[key] for key in _IDENTITY_KEYS)
    ):
        raise ValueError("promotion receipt conflicts with this request")
    return dict(value)


def _write_all(descriptor: int, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("promotion receipt write made no progress")
        view = view[written:]


@dataclass(frozen=True, slots=True)
class _ReceiptReservation:
    created: bool
    final_receipt: dict[str, object] | None


class _ReceiptStore:
    """A receipt directory pinned by descriptor for the whole promotion."""

    def __init__(self, manifest_path: Path) -> None:
        self.manifest_path = _absolute_lexical_path(manifest_path, label="manifest")
        self.parent_descriptor = -1
        self.directory_descriptor = -1
        self.directory_path = self.manifest_path.parent / _RECEIPT_DIRECTORY

    def __enter__(self) -> "_ReceiptStore":
        self.parent_descriptor = _open_plain_directory(self.manifest_path.parent)
        try:
            metadata = os.stat(
                self.manifest_path.name,
                dir_fd=self.parent_descriptor,
                follow_symlinks=False,
            )
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError("candidate review manifest must be a plain file")
            created = False
            try:
                os.mkdir(
                    _RECEIPT_DIRECTORY,
                    mode=0o700,
                    dir_fd=self.parent_descriptor,
                )
                created = True
            except FileExistsError:
                pass
            self.directory_descriptor = os.open(
                _RECEIPT_DIRECTORY,
                _directory_open_flags(),
                dir_fd=self.parent_descriptor,
            )
            # Sync even when the directory was left by an earlier failed
            # mkdir/fsync attempt.  Promotion must never begin until the
            # receipt namespace itself is durable.
            os.fsync(self.parent_descriptor)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        if self.directory_descriptor >= 0:
            os.close(self.directory_descriptor)
            self.directory_descriptor = -1
        if self.parent_descriptor >= 0:
            os.close(self.parent_descriptor)
            self.parent_descriptor = -1

    @property
    def review_manifest_path(self) -> Path:
        proc_root = Path("/proc/self/fd")
        if not proc_root.is_dir():
            raise RuntimeError("safe candidate review requires descriptor paths")
        return proc_root / str(self.parent_descriptor) / self.manifest_path.name

    def final_path(self, receipt_id: str) -> Path:
        return self.directory_path / f"{receipt_id}.json"

    def pending_path(self, receipt_id: str) -> Path:
        return self.directory_path / f"{receipt_id}.pending.json"

    def _read_json(self, name: str) -> dict[str, object] | None:
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(name, flags, dir_fd=self.directory_descriptor)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ValueError("promotion receipt file is unavailable") from exc
        try:
            payload = _read_fd_bounded(
                descriptor,
                max_bytes=_MAX_RECEIPT_BYTES,
                label="promotion receipt",
            )
        finally:
            os.close(descriptor)
        try:
            value = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("promotion receipt is malformed") from exc
        if not isinstance(value, dict):
            raise ValueError("promotion receipt is malformed")
        return value

    def _publish_new(self, name: str, value: dict[str, object]) -> None:
        payload = (_json(value) + "\n").encode("utf-8")
        temporary = f".{name}.{secrets.token_hex(16)}.tmp"
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
        descriptor = os.open(
            temporary,
            flags,
            0o600,
            dir_fd=self.directory_descriptor,
        )
        linked = False
        try:
            _write_all(descriptor, payload)
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            os.link(
                temporary,
                name,
                src_dir_fd=self.directory_descriptor,
                dst_dir_fd=self.directory_descriptor,
                follow_symlinks=False,
            )
            linked = True
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                os.unlink(temporary, dir_fd=self.directory_descriptor)
            except FileNotFoundError:
                pass
        if linked:
            os.fsync(self.directory_descriptor)

    def _remove_pending(self, name: str) -> None:
        try:
            os.unlink(name, dir_fd=self.directory_descriptor)
        except FileNotFoundError:
            return
        os.fsync(self.directory_descriptor)

    def reserve(
        self,
        receipt_id: str,
        identity: dict[str, object],
    ) -> _ReceiptReservation:
        final_name = f"{receipt_id}.json"
        pending_name = f"{receipt_id}.pending.json"
        final = self._read_json(final_name)
        pending = self._read_json(pending_name)
        if final is not None:
            validated = _validate_receipt(final, identity)
            if pending is not None:
                _validate_pending(pending, identity)
                self._remove_pending(pending_name)
            os.fsync(self.directory_descriptor)
            return _ReceiptReservation(created=False, final_receipt=validated)
        if pending is not None:
            _validate_pending(pending, identity)
            os.fsync(self.directory_descriptor)
            return _ReceiptReservation(created=False, final_receipt=None)
        try:
            self._publish_new(pending_name, _pending_payload(identity))
            return _ReceiptReservation(created=True, final_receipt=None)
        except FileExistsError:
            pending = self._read_json(pending_name)
            if pending is None:
                raise ValueError("promotion receipt reservation raced with another writer")
            _validate_pending(pending, identity)
            os.fsync(self.directory_descriptor)
            return _ReceiptReservation(created=False, final_receipt=None)

    def discard_pending(self, receipt_id: str, identity: dict[str, object]) -> None:
        name = f"{receipt_id}.pending.json"
        pending = self._read_json(name)
        if pending is None:
            return
        _validate_pending(pending, identity)
        self._remove_pending(name)

    def finalize(
        self,
        receipt_id: str,
        identity: dict[str, object],
        receipt: dict[str, object],
    ) -> dict[str, object]:
        validated = _validate_receipt(receipt, identity)
        final_name = f"{receipt_id}.json"
        pending_name = f"{receipt_id}.pending.json"
        try:
            self._publish_new(final_name, validated)
            final = validated
        except FileExistsError:
            observed = self._read_json(final_name)
            if observed is None:
                raise ValueError("promotion receipt publication raced with another writer")
            final = _validate_receipt(observed, identity)
            os.fsync(self.directory_descriptor)
        pending = self._read_json(pending_name)
        if pending is not None:
            _validate_pending(pending, identity)
            self._remove_pending(pending_name)
        return final


class _ReceiptPendingError(RuntimeError):
    def __init__(
        self,
        *,
        status: str,
        receipt_id: str,
        pending_path: Path,
        identity: dict[str, object],
        cause: BaseException,
        retry_safe: bool,
    ) -> None:
        super().__init__(str(cause))
        self.payload: dict[str, object] = {
            "status": status,
            "profile": _RECEIPT_PROFILE,
            **identity,
            "receipt_id": receipt_id,
            "receipt_pending": str(pending_path),
            "error_kind": type(cause).__name__,
            "message": str(cause),
            "retry_safe": retry_safe,
        }


def _receipt_from_result(
    result: dict[str, object],
    identity: dict[str, object],
    *,
    recovered: bool,
) -> dict[str, object]:
    if result and (
        result.get("status") != "promoted"
        or result.get("profile") != _RECEIPT_PROFILE
        or any(result.get(key) != identity[key] for key in _IDENTITY_KEYS)
    ):
        raise ValueError("promotion result conflicts with its pending receipt intent")
    receipt = {
        "status": "promoted",
        "profile": _RECEIPT_PROFILE,
        "promoted_at": str(result.get("promoted_at") or datetime.now(UTC).isoformat()),
        **identity,
        "receipt_recovered": recovered,
    }
    return _validate_receipt(receipt, identity)


def _recover_receipt(identity: dict[str, object]) -> dict[str, object]:
    return _receipt_from_result({}, identity, recovered=True)


def _promote_with_receipt(args: argparse.Namespace) -> dict[str, object]:
    reviewed_content = _read_reviewed_file(args.reviewed_file)
    identity = _promotion_identity(
        snapshot_sha256=args.expected_snapshot_sha256,
        candidate_path=args.candidate_path,
        candidate_sha256=args.expected_candidate_sha256,
        approved_path=args.approved_path,
        previous_approved_sha256=args.expected_approved_sha256,
        reviewed_content=reviewed_content,
    )
    receipt_id = _receipt_id(identity)
    with _ReceiptStore(args.manifest) as store:
        reservation = store.reserve(receipt_id, identity)
        pending_path = store.pending_path(receipt_id)
        approved_path = str(identity["approved_path"])
        try:
            current_approved = approved_knowledge_sha256(approved_path)
        except (OSError, RuntimeError, ValueError):
            if reservation.created:
                store.discard_pending(receipt_id, identity)
            raise
        if reservation.final_receipt is not None:
            if current_approved != identity["approved_sha256"]:
                raise ValueError("promotion receipt does not match current approved state")
            return {
                **reservation.final_receipt,
                "receipt": str(store.final_path(receipt_id)),
            }
        if current_approved == identity["approved_sha256"]:
            if reservation.created:
                store.discard_pending(receipt_id, identity)
                raise ValueError("approved knowledge topic changed during review")
            recovered = _recover_receipt(identity)
            try:
                final = store.finalize(receipt_id, identity, recovered)
            except (OSError, RuntimeError, ValueError) as exc:
                raise _ReceiptPendingError(
                    status="committed_receipt_pending",
                    receipt_id=receipt_id,
                    pending_path=pending_path,
                    identity=identity,
                    cause=exc,
                    retry_safe=True,
                ) from exc
            return {**final, "receipt": str(store.final_path(receipt_id))}
        if current_approved != identity["previous_approved_sha256"]:
            if reservation.created:
                store.discard_pending(receipt_id, identity)
                raise ValueError("approved knowledge topic changed during review")
            raise _ReceiptPendingError(
                status="receipt_pending_state_conflict",
                receipt_id=receipt_id,
                pending_path=pending_path,
                identity=identity,
                cause=ValueError("approved knowledge state no longer matches the pending intent"),
                retry_safe=False,
            )
        try:
            result = promote_candidate_review_snapshot(
                store.review_manifest_path,
                expected_snapshot_sha256=str(identity["snapshot_sha256"]),
                candidate_path=str(identity["candidate_path"]),
                expected_candidate_sha256=str(identity["candidate_sha256"]),
                approved_path=approved_path,
                reviewed_content=reviewed_content,
                expected_approved_sha256=str(identity["previous_approved_sha256"]),
                reviewed_generic_attestation=True,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            try:
                observed = approved_knowledge_sha256(approved_path)
            except (OSError, RuntimeError, ValueError) as state_exc:
                raise _ReceiptPendingError(
                    status="receipt_pending_state_unknown",
                    receipt_id=receipt_id,
                    pending_path=pending_path,
                    identity=identity,
                    cause=state_exc,
                    retry_safe=False,
                ) from exc
            if observed == identity["approved_sha256"]:
                recovered = _recover_receipt(identity)
                try:
                    final = store.finalize(receipt_id, identity, recovered)
                except (OSError, RuntimeError, ValueError) as finalize_exc:
                    raise _ReceiptPendingError(
                        status="committed_receipt_pending",
                        receipt_id=receipt_id,
                        pending_path=pending_path,
                        identity=identity,
                        cause=finalize_exc,
                        retry_safe=True,
                    ) from finalize_exc
                return {**final, "receipt": str(store.final_path(receipt_id))}
            if observed == identity["previous_approved_sha256"]:
                store.discard_pending(receipt_id, identity)
                raise
            raise _ReceiptPendingError(
                status="receipt_pending_state_conflict",
                receipt_id=receipt_id,
                pending_path=pending_path,
                identity=identity,
                cause=exc,
                retry_safe=False,
            ) from exc
        try:
            receipt = _receipt_from_result(result, identity, recovered=False)
            final = store.finalize(receipt_id, identity, receipt)
        except (OSError, RuntimeError, ValueError) as exc:
            raise _ReceiptPendingError(
                status="committed_receipt_pending",
                receipt_id=receipt_id,
                pending_path=pending_path,
                identity=identity,
                cause=exc,
                retry_safe=True,
            ) from exc
        return {**final, "receipt": str(store.final_path(receipt_id))}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Inspect or explicitly promote host-reviewed generic Site-AI note proposals."
        )
    )
    parser.add_argument("--compact", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    inspect = commands.add_parser("inspect")
    inspect.add_argument("--manifest", type=Path, required=True)
    inspect.add_argument("--expected-snapshot-sha256", required=True)

    promote = commands.add_parser("promote")
    promote.add_argument("--manifest", type=Path, required=True)
    promote.add_argument("--expected-snapshot-sha256", required=True)
    promote.add_argument("--candidate-path", required=True)
    promote.add_argument("--expected-candidate-sha256", required=True)
    promote.add_argument("--approved-path", required=True)
    promote.add_argument("--reviewed-file", type=Path, required=True)
    promote.add_argument(
        "--expected-approved-sha256",
        required=True,
        help="exact current approved SHA-256, or the literal 'absent'",
    )
    promote.add_argument(
        "--confirm-reviewed-generic",
        action="store_true",
        help=(
            "attest that the reviewed text is reusable and has no site, subject, "
            "selector, identifier, timestamp, or transient-run detail"
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "inspect":
            result = inspect_candidate_review_snapshot(
                args.manifest,
                expected_snapshot_sha256=args.expected_snapshot_sha256,
            )
        else:
            if args.confirm_reviewed_generic is not True:
                raise ValueError("generic knowledge review attestation is required")
            result = _promote_with_receipt(args)
    except _ReceiptPendingError as exc:
        print(_json(exc.payload, pretty=not args.compact))
        return 3
    except (OSError, RuntimeError, ValueError) as exc:
        result = {
            "status": "error",
            "error_kind": type(exc).__name__,
            "message": str(exc),
        }
        print(_json(result, pretty=not args.compact))
        return 2
    print(_json(result, pretty=not args.compact))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
