"""Build one package revision's browser tree and resolve request paths inside it."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re

FRONTEND_BASE_PLACEHOLDER = "__SITE_AI_FRONTEND_BASE__/"
RESERVED_FRONTEND_SEGMENTS = frozenset({"_rev", "_action", "_read"})
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\Z")
_TEXT_SUFFIXES = frozenset(
    {".css", ".html", ".js", ".json", ".map", ".mjs", ".svg", ".txt", ".webmanifest", ".xml"}
)


class FrontendReleaseError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class FrontendRegistrationIdentity:
    """The ``frontend.json`` declaration of a package source."""

    name: str
    static_root: str

    def __post_init__(self) -> None:
        if _NAME_RE.fullmatch(self.name) is None:
            raise FrontendReleaseError("frontend name is not a stable URL segment")
        _relative_path(self.static_root, "static_root")


def materialize_frontend(
    *, source_root: Path, registration: FrontendRegistrationIdentity,
    package_revision: str, destination: Path,
) -> None:
    """Copy the static tree into ``destination``, binding text assets to this revision."""

    static = source_root.joinpath(*PurePosixPath(registration.static_root).parts)
    if not static.resolve().is_relative_to(source_root.resolve()) or not static.is_dir():
        raise FrontendReleaseError("registered static_root is not a directory of the source")
    if not (static / "index.html").is_file():
        raise FrontendReleaseError("frontend tree must contain index.html")
    reserved = RESERVED_FRONTEND_SEGMENTS.intersection(path.name for path in static.iterdir())
    if reserved:
        raise FrontendReleaseError(f"frontend tree uses reserved top-level path: {min(reserved)}")
    base = f"/frontend/{registration.name}/_rev/{package_revision}/"
    for source in static.rglob("*"):
        if source.is_dir():
            continue
        relative = source.relative_to(static)
        payload = source.read_bytes()
        if source.suffix.casefold() in _TEXT_SUFFIXES:
            payload = payload.decode("utf-8").replace(FRONTEND_BASE_PLACEHOLDER, base).encode("utf-8")
        elif FRONTEND_BASE_PLACEHOLDER.encode() in payload:
            raise FrontendReleaseError(f"frontend asset retains the base placeholder: {relative}")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)


def resolve_frontend_asset(root: Path, relative_path: str) -> tuple[Path, bool]:
    """Return the requested file, or ``index.html`` as SPA fallback, and whether it fell back."""

    path = _relative_path(relative_path.strip("/") or "index.html", "frontend asset path")
    if path.parts[0] in RESERVED_FRONTEND_SEGMENTS:
        raise FrontendReleaseError("frontend asset path is reserved")
    candidate = root.joinpath(*path.parts)
    if candidate.is_file():
        return candidate, False
    fallback = root / "index.html"
    if fallback.is_file():
        return fallback, True
    raise FileNotFoundError(relative_path)


def _relative_path(value: str, label: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (
        not value or "\\" in value or "\x00" in value or path.is_absolute()
        or path.as_posix() != value or any(part in {".", ".."} for part in path.parts)
    ):
        raise FrontendReleaseError(f"{label} must be a canonical relative path")
    return path


__all__ = [
    "FRONTEND_BASE_PLACEHOLDER",
    "FrontendRegistrationIdentity",
    "FrontendReleaseError",
    "RESERVED_FRONTEND_SEGMENTS",
    "materialize_frontend",
    "resolve_frontend_asset",
]
