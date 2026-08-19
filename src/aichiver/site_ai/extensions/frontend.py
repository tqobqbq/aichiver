from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import struct

from aichiver.integer_limits import validate_signed_int32
from aichiver.site_ai.package.tree import PackageTree

FRONTEND_BASE_PLACEHOLDER = "__SITE_AI_FRONTEND_BASE__/"
RESERVED_FRONTEND_SEGMENTS = frozenset({"_rev", "_action"})
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\Z")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_REVISION_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_TEXT_SUFFIXES = frozenset(
    {
        ".css",
        ".html",
        ".js",
        ".json",
        ".map",
        ".mjs",
        ".svg",
        ".txt",
        ".webmanifest",
        ".xml",
    }
)
_UINT32 = struct.Struct("!I")
_UNREVISIONED_ASSET_RE = re.compile(
    rb"(?:\b(?:src|href|action)\s*=\s*[\"']\s*/|"
    rb"\burl\(\s*[\"']?\s*/|"
    rb"\b(?:src|href)\s*=\s*[\"']\s*(?:https?:|//))",
    re.IGNORECASE,
)


class FrontendReleaseError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class FrontendRegistrationIdentity:
    name: str
    static_root: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or _NAME_RE.fullmatch(self.name) is None:
            raise FrontendReleaseError("frontend name is not a stable URL segment")
        object.__setattr__(self, "static_root", _relative_root(self.static_root))


@dataclass(frozen=True, slots=True)
class MaterializedFrontend:
    package_revision: str
    root: Path
    materialized_digest: str

    def __post_init__(self) -> None:
        _revision(self.package_revision)
        root = Path(self.root).resolve(strict=True)
        if not root.is_dir():
            raise FrontendReleaseError("materialized frontend root is not a directory")
        _digest(self.materialized_digest, "materialized_digest")
        object.__setattr__(self, "root", root)


def frontend_revision_token(
    *,
    package_id: int,
    source_commit_oid: str | None,
    source_digest: str,
    registration: FrontendRegistrationIdentity | None,
) -> str:
    package = validate_signed_int32(package_id, label="package_id")
    digest = _digest(source_digest, "source_digest")
    if source_commit_oid is None:
        commit = b""
    elif (
        not isinstance(source_commit_oid, str)
        or _COMMIT_RE.fullmatch(source_commit_oid) is None
    ):
        raise FrontendReleaseError("source_commit_oid must be a lowercase Git OID")
    else:
        commit = source_commit_oid.encode("ascii")
    if registration is None:
        registration_frame = _frame(b"none")
    elif type(registration) is FrontendRegistrationIdentity:
        registration_frame = b"".join(
            (
                _frame(b"frontend"),
                _frame(registration.name.encode("utf-8")),
                _frame(registration.static_root.encode("utf-8")),
            )
        )
    else:
        raise TypeError("registration must be FrontendRegistrationIdentity or None")
    payload = b"".join(
        (
            _frame(b"site-ai-frontend-revision-v1"),
            _frame(str(package).encode("ascii")),
            _frame(commit),
            _frame(digest.encode("ascii")),
            _frame(registration_frame),
        )
    )
    return (
        base64.urlsafe_b64encode(hashlib.sha256(payload).digest())
        .rstrip(b"=")
        .decode("ascii")
    )


def materialize_frontend(
    *,
    source_root: str | Path,
    registration: FrontendRegistrationIdentity,
    package_revision: str,
    destination: str | Path,
) -> MaterializedFrontend:
    if type(registration) is not FrontendRegistrationIdentity:
        raise TypeError("registration must be FrontendRegistrationIdentity")
    revision = _revision(package_revision)
    source = Path(source_root).resolve(strict=True)
    if not source.is_dir():
        raise FrontendReleaseError("package source root is not a directory")
    static = _resolve_static_root(source, registration.static_root)
    files = _read_browser_tree(static, registration.name, revision)
    if not any(path == PurePosixPath("index.html") for path, _ in files):
        raise FrontendReleaseError("frontend tree must contain index.html")

    target = Path(destination)
    if target.exists() or target.is_symlink():
        raise FrontendReleaseError("materialized destination must not exist")
    target.mkdir(parents=True, exist_ok=False)
    for relative, payload in files:
        output = target.joinpath(*relative.parts)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    _fsync_directories(target)
    tree = PackageTree.capture(target)
    return MaterializedFrontend(
        package_revision=revision,
        root=target,
        materialized_digest=tree.digest,
    )


def resolve_frontend_asset(
    root: str | Path,
    relative_path: str,
    *,
    spa_fallback: bool = True,
) -> Path:
    base = Path(root).resolve(strict=True)
    if not base.is_dir():
        raise FrontendReleaseError("frontend release root is not a directory")
    relative = _request_path(relative_path)
    candidate = _contained_plain_file(base, relative)
    if candidate is not None:
        return candidate
    if spa_fallback:
        fallback = _contained_plain_file(base, PurePosixPath("index.html"))
        if fallback is not None:
            return fallback
    raise FileNotFoundError(relative_path)


def _frame(value: bytes) -> bytes:
    if len(value) > 2**32 - 1:
        raise FrontendReleaseError("frontend revision frame is too large")
    return _UINT32.pack(len(value)) + value


def _relative_root(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise FrontendReleaseError("static_root must be a relative POSIX path")
    if len(value.encode("utf-8")) > 500:
        raise FrontendReleaseError("static_root exceeds 500 UTF-8 bytes")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise FrontendReleaseError("static_root must be a canonical relative path")
    return value


def _resolve_static_root(source: Path, relative: str) -> Path:
    current = source
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            raise FrontendReleaseError("static_root must not traverse a symlink")
    try:
        resolved = current.resolve(strict=True)
    except OSError as exc:
        raise FrontendReleaseError("registered static_root is unavailable") from exc
    if not resolved.is_dir() or not resolved.is_relative_to(source):
        raise FrontendReleaseError("registered static_root escapes the source tree")
    return resolved


def _read_browser_tree(
    root: Path,
    name: str,
    revision: str,
) -> list[tuple[PurePosixPath, bytes]]:
    replacement = f"/frontend/{name}/_rev/{revision}/".encode("utf-8")
    placeholder = FRONTEND_BASE_PLACEHOLDER.encode("ascii")
    result: list[tuple[PurePosixPath, bytes]] = []
    for directory, names, filenames in os.walk(root, topdown=True, followlinks=False):
        current = Path(directory)
        names.sort()
        filenames.sort()
        for name_part in tuple(names):
            candidate = current / name_part
            if candidate.is_symlink():
                raise FrontendReleaseError("frontend tree must not contain symlinks")
        relative_directory = current.relative_to(root)
        if relative_directory == Path("."):
            reserved = RESERVED_FRONTEND_SEGMENTS.intersection(names + filenames)
            if reserved:
                raise FrontendReleaseError(
                    f"frontend tree uses reserved top-level path: {sorted(reserved)[0]}"
                )
        for filename in filenames:
            source = current / filename
            if source.is_symlink() or not source.is_file():
                raise FrontendReleaseError("frontend tree contains a non-plain file")
            relative = PurePosixPath(source.relative_to(root).as_posix())
            payload = source.read_bytes()
            if source.suffix.casefold() in _TEXT_SUFFIXES:
                try:
                    text = payload.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise FrontendReleaseError(
                        f"frontend text asset is not UTF-8: {relative}"
                    ) from exc
                if _UNREVISIONED_ASSET_RE.search(payload):
                    raise FrontendReleaseError(
                        f"frontend asset contains an unrevisioned absolute resource: {relative}"
                    )
                payload = text.replace(
                    FRONTEND_BASE_PLACEHOLDER,
                    replacement.decode("utf-8"),
                ).encode("utf-8")
            if placeholder in payload:
                raise FrontendReleaseError(
                    f"frontend asset retains the base placeholder: {relative}"
                )
            result.append((relative, payload))
    return result


def _request_path(value: object) -> PurePosixPath:
    if not isinstance(value, str) or "\\" in value or "\x00" in value:
        raise FrontendReleaseError("frontend asset path is invalid")
    normalized = value.strip("/")
    if not normalized:
        return PurePosixPath("index.html")
    path = PurePosixPath(normalized)
    if (
        path.is_absolute()
        or path.as_posix() != normalized
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise FrontendReleaseError("frontend asset path is not canonical")
    if path.parts[0] in RESERVED_FRONTEND_SEGMENTS:
        raise FrontendReleaseError("frontend asset path is reserved")
    return path


def _contained_plain_file(base: Path, relative: PurePosixPath) -> Path | None:
    current = base
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise FrontendReleaseError("frontend asset path traverses a symlink")
    try:
        resolved = current.resolve(strict=True)
    except FileNotFoundError:
        return None
    if not resolved.is_relative_to(base):
        raise FrontendReleaseError("frontend asset escapes its release")
    return resolved if resolved.is_file() else None


def _fsync_directories(root: Path) -> None:
    directories = [path for path in root.rglob("*") if path.is_dir()]
    for directory in sorted(
        directories, key=lambda path: len(path.parts), reverse=True
    ):
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _digest(value: object, label: str) -> str:
    if not isinstance(value, str) or _DIGEST_RE.fullmatch(value) is None:
        raise FrontendReleaseError(f"{label} must be lowercase SHA-256")
    return value


def _revision(value: object) -> str:
    if not isinstance(value, str) or _REVISION_RE.fullmatch(value) is None:
        raise FrontendReleaseError("package_revision must be a base64url SHA-256")
    return value


__all__ = [
    "FRONTEND_BASE_PLACEHOLDER",
    "FrontendRegistrationIdentity",
    "FrontendReleaseError",
    "MaterializedFrontend",
    "RESERVED_FRONTEND_SEGMENTS",
    "frontend_revision_token",
    "materialize_frontend",
    "resolve_frontend_asset",
]
