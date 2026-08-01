"""Host-owned durable state for codec-induction holdout certification.

The state path is supplied to the MCP broker by its host.  Generated code and
model-facing reports must not receive the path or the evidence stored here.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any


INDUCTION_STATE_ENV = "WEBARCHIVER_SITE_AI_MCP_INDUCTION_STATE_PATH"
INDUCTION_STATE_PROFILE = "webarchiver-site-ai-induction-state-v1"
INDUCTION_COMPLETION_PROFILE = "webarchiver-site-ai-induction-completion-v1"

_STATE_KEYS = frozenset({"profile", "evidence", "certifications"})
_GROUP_KEYS = frozenset(
    {"structure_group_id", "capture_ids", "instance_urls"}
)
_CERTIFICATION_KEYS = frozenset({"codec_sha256", "evidence_sha256"})
_MAX_STATE_BYTES = 4 * 1024 * 1024
_MAX_CODEC_ENTRIES = 1_024
_MAX_GROUPS_PER_CODEC = 64
_MAX_CAPTURE_IDS_PER_GROUP = 128
_MAX_INSTANCE_URLS_PER_GROUP = 128
_MAX_CODEC_PATH_CHARS = 512
_MAX_GROUP_ID_CHARS = 256
_MAX_INSTANCE_URL_CHARS = 2_048
_READ_CHUNK_BYTES = 64 * 1024
_LOWER_HEX = frozenset("0123456789abcdef")
_INVALID_STATE_MESSAGE = "site-ai induction state is invalid"
_PERSISTENCE_MESSAGE = "site-ai induction state persistence failed"
_AUDIT_INPUT_MESSAGE = "site-ai induction completion input is invalid"


class InductionStateError(RuntimeError):
    """The host-owned induction state is unavailable, unsafe, or malformed."""


def empty_induction_state() -> dict[str, object]:
    """Return a new empty state document."""

    return {
        "profile": INDUCTION_STATE_PROFILE,
        "evidence": {},
        "certifications": {},
    }


def initialize_induction_state(
    path: str | os.PathLike[str] | None,
) -> dict[str, object]:
    """Create an empty private state if absent, preserving any valid state.

    ``None`` is an in-memory compatibility mode used by focused callers and
    tests.  For a filesystem path, creation is no-replace: concurrent or later
    initializers strictly load the already-published document.
    """

    state = empty_induction_state()
    if path is None:
        return state
    target = _coerce_state_path(path)
    payload = _encode_state(state)
    try:
        _prepare_parent(target)
        created = _atomic_create_private(target, payload)
    except InductionStateError:
        raise
    except Exception:
        raise InductionStateError(_PERSISTENCE_MESSAGE) from None
    if created:
        return state
    return read_induction_state(target)


def read_induction_state(
    path_or_none: str | os.PathLike[str] | None,
) -> dict[str, object]:
    """Strictly load one complete state document without following symlinks."""

    if path_or_none is None:
        return empty_induction_state()
    path = _coerce_state_path(path_or_none)
    try:
        payload = _read_regular_file(path)
        decoded = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_object,
        )
        return _normalize_state(decoded)
    except InductionStateError:
        raise
    except Exception:
        raise InductionStateError(_INVALID_STATE_MESSAGE) from None


def write_induction_state(
    path_or_none: str | os.PathLike[str] | None,
    state: Mapping[str, object],
) -> dict[str, object]:
    """Validate and atomically persist state with mode ``0600``.

    The replacement is prepared in the destination directory, so readers see
    either the previous complete JSON document or the new complete document.
    ``None`` validates and returns the normalized document without writing.
    """

    normalized = _normalize_state(state)
    if path_or_none is None:
        return normalized
    path = _coerce_state_path(path_or_none)
    payload = _encode_state(normalized)
    try:
        _prepare_parent(path)
        _assert_regular_or_absent(path)
        _atomic_replace_private(path, payload)
    except InductionStateError:
        raise
    except Exception:
        raise InductionStateError(_PERSISTENCE_MESSAGE) from None
    return normalized


def evidence_sha256(groups: Sequence[Mapping[str, object]]) -> str:
    """Return the canonical digest binding a codec to its induction evidence."""

    normalized = _normalize_groups(groups)
    encoded = json.dumps(
        normalized,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def audit_induction_completion(
    draft_root: str | os.PathLike[str],
    codec_names: Iterable[str],
    state: Mapping[str, object],
) -> dict[str, object]:
    """Audit digest-bound holdout completion for declared induced codecs.

    Only declared codecs with persisted induction evidence require a
    certification.  The result deliberately contains only fixed categories,
    counts, and repair basenames; it never returns evidence, digests, URLs,
    capture IDs, or host paths.
    """

    normalized_state = _normalize_state(state)
    declared = _normalize_codec_names(codec_names)
    evidence = normalized_state["evidence"]
    certifications = normalized_state["certifications"]
    if not isinstance(evidence, dict) or not isinstance(certifications, dict):
        # Kept as a defensive assertion in case normalization is changed.
        raise InductionStateError(_INVALID_STATE_MESSAGE)
    required = [name for name in declared if name in evidence]

    categories: Counter[str] = Counter()
    repair_paths: list[str] = []
    certified_count = 0
    root_fd = _open_draft_root(draft_root) if required else None
    try:
        for codec_name in required:
            failed = False
            certification = certifications.get(codec_name)
            if not isinstance(certification, dict):
                categories["certification_missing"] += 1
                failed = True
            else:
                groups = evidence[codec_name]
                if certification["evidence_sha256"] != evidence_sha256(groups):
                    categories["evidence_binding_mismatch"] += 1
                    failed = True
                codec_digest = (
                    _draft_codec_sha256(root_fd, codec_name)
                    if root_fd is not None
                    else None
                )
                if codec_digest is None:
                    categories["codec_unavailable"] += 1
                    failed = True
                elif certification["codec_sha256"] != codec_digest:
                    categories["codec_binding_mismatch"] += 1
                    failed = True
            if failed:
                repair_paths.append(codec_name)
            else:
                certified_count += 1
    finally:
        if root_fd is not None:
            os.close(root_fd)

    repair_names = sorted(
        {PurePosixPath(codec_name).name for codec_name in repair_paths}
    )
    return {
        "profile": INDUCTION_COMPLETION_PROFILE,
        "declared_codec_count": len(declared),
        "required_codec_count": len(required),
        "certified_codec_count": certified_count,
        "repair_codec_count": len(repair_paths),
        "repair_codec_names": repair_names,
        "violation_count": sum(categories.values()),
        "category_counts": dict(sorted(categories.items())),
        "passed": not repair_paths,
    }


def _normalize_state(value: object) -> dict[str, object]:
    try:
        if not isinstance(value, Mapping) or set(value) != _STATE_KEYS:
            raise ValueError
        if value.get("profile") != INDUCTION_STATE_PROFILE:
            raise ValueError
        raw_evidence = value.get("evidence")
        raw_certifications = value.get("certifications")
        if not isinstance(raw_evidence, Mapping) or not isinstance(
            raw_certifications, Mapping
        ):
            raise ValueError
        if (
            len(raw_evidence) > _MAX_CODEC_ENTRIES
            or len(raw_certifications) > _MAX_CODEC_ENTRIES
        ):
            raise ValueError

        evidence: dict[str, list[dict[str, object]]] = {}
        for raw_name, raw_groups in raw_evidence.items():
            name = _normalize_codec_path(raw_name)
            if name in evidence:
                raise ValueError
            evidence[name] = _normalize_groups(raw_groups)

        certifications: dict[str, dict[str, str]] = {}
        for raw_name, raw_certification in raw_certifications.items():
            name = _normalize_codec_path(raw_name)
            if name in certifications:
                raise ValueError
            if not isinstance(raw_certification, Mapping) or set(
                raw_certification
            ) != _CERTIFICATION_KEYS:
                raise ValueError
            codec_digest = _normalize_sha256(
                raw_certification.get("codec_sha256")
            )
            evidence_digest = _normalize_sha256(
                raw_certification.get("evidence_sha256")
            )
            certifications[name] = {
                "codec_sha256": codec_digest,
                "evidence_sha256": evidence_digest,
            }
        return {
            "profile": INDUCTION_STATE_PROFILE,
            "evidence": evidence,
            "certifications": certifications,
        }
    except InductionStateError:
        raise
    except Exception:
        raise InductionStateError(_INVALID_STATE_MESSAGE) from None


def _normalize_groups(value: object) -> list[dict[str, object]]:
    try:
        if (
            not isinstance(value, Sequence)
            or isinstance(value, (str, bytes, bytearray))
            or not value
            or len(value) > _MAX_GROUPS_PER_CODEC
        ):
            raise ValueError
        groups: list[dict[str, object]] = []
        group_ids: set[str] = set()
        for raw_group in value:
            if not isinstance(raw_group, Mapping) or set(raw_group) != _GROUP_KEYS:
                raise ValueError
            group_id = raw_group.get("structure_group_id")
            if (
                not isinstance(group_id, str)
                or not group_id
                or len(group_id) > _MAX_GROUP_ID_CHARS
                or "\x00" in group_id
                or group_id in group_ids
            ):
                raise ValueError
            capture_ids = _normalize_capture_ids(raw_group.get("capture_ids"))
            instance_urls = _normalize_instance_urls(
                raw_group.get("instance_urls")
            )
            group_ids.add(group_id)
            groups.append(
                {
                    "structure_group_id": group_id,
                    "capture_ids": capture_ids,
                    "instance_urls": instance_urls,
                }
            )
        return groups
    except InductionStateError:
        raise
    except Exception:
        raise InductionStateError(_INVALID_STATE_MESSAGE) from None


def _normalize_capture_ids(value: object) -> list[int]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes, bytearray))
        or not value
        or len(value) > _MAX_CAPTURE_IDS_PER_GROUP
    ):
        raise ValueError
    capture_ids: list[int] = []
    for item in value:
        if (
            not isinstance(item, int)
            or isinstance(item, bool)
            or item <= 0
            or item in capture_ids
        ):
            raise ValueError
        capture_ids.append(item)
    return capture_ids


def _normalize_instance_urls(value: object) -> list[str]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes, bytearray))
        or not value
        or len(value) > _MAX_INSTANCE_URLS_PER_GROUP
    ):
        raise ValueError
    urls: list[str] = []
    for item in value:
        if (
            not isinstance(item, str)
            or not item
            or len(item) > _MAX_INSTANCE_URL_CHARS
            or "\x00" in item
            or item in urls
        ):
            raise ValueError
        urls.append(item)
    return urls


def _normalize_sha256(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in _LOWER_HEX for character in value)
    ):
        raise ValueError
    return value


def _normalize_codec_path(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_CODEC_PATH_CHARS
        or "\x00" in value
        or "\\" in value
    ):
        raise ValueError
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or not path.name.endswith(".codec.html")
    ):
        raise ValueError
    return value


def _normalize_codec_names(value: Iterable[str]) -> tuple[str, ...]:
    try:
        if isinstance(value, (str, bytes, bytearray)):
            raise ValueError
        names: list[str] = []
        for raw_name in value:
            name = _normalize_codec_path(raw_name)
            if name not in names:
                names.append(name)
            if len(names) > _MAX_CODEC_ENTRIES:
                raise ValueError
        return tuple(names)
    except Exception:
        raise InductionStateError(_AUDIT_INPUT_MESSAGE) from None


def _encode_state(state: Mapping[str, object]) -> bytes:
    normalized = _normalize_state(state)
    try:
        payload = (
            json.dumps(
                normalized,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
    except Exception:
        raise InductionStateError(_INVALID_STATE_MESSAGE) from None
    if len(payload) > _MAX_STATE_BYTES:
        raise InductionStateError(_INVALID_STATE_MESSAGE)
    return payload


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError
        out[key] = value
    return out


def _coerce_state_path(value: str | os.PathLike[str]) -> Path:
    try:
        path = Path(value).expanduser()
    except Exception:
        raise InductionStateError(_INVALID_STATE_MESSAGE) from None
    if not path.name or "\x00" in os.fspath(path):
        raise InductionStateError(_INVALID_STATE_MESSAGE)
    return path


def _prepare_parent(path: Path) -> None:
    parent = path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = os.lstat(parent)
    except OSError:
        raise InductionStateError(_PERSISTENCE_MESSAGE) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise InductionStateError(_PERSISTENCE_MESSAGE)


def _assert_regular_or_absent(path: Path) -> None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError:
        raise InductionStateError(_PERSISTENCE_MESSAGE) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise InductionStateError(_PERSISTENCE_MESSAGE)


def _private_temp(path: Path, payload: bytes) -> Path:
    descriptor, raw_temporary = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(raw_temporary)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _atomic_create_private(path: Path, payload: bytes) -> bool:
    _assert_regular_or_absent(path)
    temporary = _private_temp(path, payload)
    try:
        try:
            os.link(temporary, path, follow_symlinks=False)
        except FileExistsError:
            _assert_regular_or_absent(path)
            return False
        return True
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_replace_private(path: Path, payload: bytes) -> None:
    temporary = _private_temp(path, payload)
    try:
        # Recheck after preparing bytes so an observed symlink is rejected
        # rather than silently replaced.
        _assert_regular_or_absent(path)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_regular_file(path: Path) -> bytes:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise InductionStateError(_INVALID_STATE_MESSAGE) from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_STATE_BYTES:
            raise InductionStateError(_INVALID_STATE_MESSAGE)
        chunks: list[bytes] = []
        remaining = _MAX_STATE_BYTES + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(_READ_CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        if len(payload) > _MAX_STATE_BYTES:
            raise InductionStateError(_INVALID_STATE_MESSAGE)
        return payload
    except InductionStateError:
        raise
    except OSError:
        raise InductionStateError(_INVALID_STATE_MESSAGE) from None
    finally:
        os.close(descriptor)


def _open_draft_root(value: str | os.PathLike[str]) -> int | None:
    try:
        return os.open(
            value,
            os.O_RDONLY
            | os.O_DIRECTORY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
        )
    except (OSError, TypeError, ValueError):
        return None


def _draft_codec_sha256(root_fd: int, relative: str) -> str | None:
    parts = PurePosixPath(relative).parts
    current_fd = os.dup(root_fd)
    leaf_fd = -1
    try:
        directory_flags = (
            os.O_RDONLY
            | os.O_DIRECTORY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        for part in parts[:-1]:
            next_fd = os.open(part, directory_flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        leaf_fd = os.open(
            parts[-1],
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0),
            dir_fd=current_fd,
        )
        info = os.fstat(leaf_fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        digest = hashlib.sha256()
        while True:
            chunk = os.read(leaf_fd, _READ_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None
    finally:
        if leaf_fd >= 0:
            os.close(leaf_fd)
        os.close(current_fd)


__all__ = [
    "INDUCTION_COMPLETION_PROFILE",
    "INDUCTION_STATE_ENV",
    "INDUCTION_STATE_PROFILE",
    "InductionStateError",
    "audit_induction_completion",
    "empty_induction_state",
    "evidence_sha256",
    "initialize_induction_state",
    "read_induction_state",
    "write_induction_state",
]
