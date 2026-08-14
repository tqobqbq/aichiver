from __future__ import annotations

from typing import cast
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from webarchiver.db.models import GetCapture, GetUrl
from webarchiver.http_content_type import (
    content_type_media_type,
    normalize_persisted_content_type_identity,
)
from webarchiver.replay.dependency_index import build_dependency_index
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.shared import persisted_url_identity


def build_capture_replay_interpretation(db: Session, manifest: dict[str, object]) -> dict[str, object]:
    dependency_indexes: list[dict[str, object]] = []
    failures: list[dict[str, object]] = []
    storage = None
    capture = cast(dict[str, object], manifest["capture"])
    base_url = capture.get("final_url") or capture.get("original_url")
    for artifact in cast(list[dict[str, object]], manifest["artifacts"]):
        if artifact.get("role") != "response":
            continue
        content_type = resolve_artifact_content_type(
            artifact=artifact,
            capture=capture,
        )
        if content_type is None:
            continue
        if storage is None:
            storage = build_artifact_storage()
        try:
            payload = storage.get_bytes(str(artifact["storage_path"]))
        except Exception as exc:  # pragma: no cover - exact storage backend exceptions vary.
            failures.append(
                {
                    "artifact_role": artifact["role"],
                    "artifact_table": artifact["table"],
                    "artifact_id": artifact["id"],
                    "storage_path": artifact["storage_path"],
                    "reason": "artifact_read_failed",
                    "error": type(exc).__name__,
                }
            )
            continue
        dependency_indexes.append(
            {
                "artifact_role": artifact["role"],
                "artifact_table": artifact["table"],
                "artifact_id": artifact["id"],
                "storage_path": artifact["storage_path"],
                "index": build_dependency_index(
                    payload.decode("utf-8", errors="ignore"),
                    content_type=content_type,
                    base_url=str(base_url) if base_url else None,
                ),
            }
        )
    return {
        "dependency_indexes": dependency_indexes,
        "dependency_index_failures": failures,
        "dependency_qa": _dependency_qa(db, dependency_indexes),
    }


def resolve_artifact_content_type(*, artifact: dict[str, object], capture: dict[str, object]) -> str | None:
    content_type = normalize_content_type_name(
        artifact.get("content_type")
        or capture.get("request_content_type" if artifact.get("role") == "request" else "content_type")
    )
    if content_type is not None:
        return content_type
    return _content_type_from_storage_path(str(artifact.get("storage_path", "")))


def normalize_content_type_name(value: object) -> str | None:
    try:
        return normalize_persisted_content_type_identity(value)
    except ValueError:
        # Keep best-effort support for non-codebook metadata while ensuring
        # trusted persisted boundary markers reach the dependency decision.
        return content_type_media_type(value)


def _dependency_qa(db: Session, dependency_indexes: list[dict[str, object]]) -> dict[str, object]:
    dependencies: list[dict[str, object]] = []
    for entry in dependency_indexes:
        index = entry.get("index")
        if not isinstance(index, dict):
            continue
        artifact_id = entry.get("artifact_id")
        for dependency in index.get("dependencies", []):
            if not isinstance(dependency, dict):
                continue
            resolved_url = dependency.get("resolved_url")
            if not isinstance(resolved_url, str) or not resolved_url:
                continue
            dependencies.append(
                {
                    "resolved_url": resolved_url,
                    "source": dependency.get("source"),
                    "artifact_id": artifact_id,
                }
            )

    archived_urls = _archived_final_urls(db) if dependencies else set()
    missing_dependencies = [
        dependency
        for dependency in dependencies
        if _http_url_identity(dependency["resolved_url"]) not in archived_urls
    ]
    archived_dependency_count = len(dependencies) - len(missing_dependencies)
    return {
        "status": "passed" if not missing_dependencies else "failed",
        "checked_dependency_count": len(dependencies),
        "archived_dependency_count": archived_dependency_count,
        "missing_dependency_count": len(missing_dependencies),
        "missing_dependencies": missing_dependencies,
        "missing_by_host": _missing_dependencies_by_host(missing_dependencies),
        "missing_by_source": _missing_dependencies_by_source(missing_dependencies),
    }


def _missing_dependencies_by_host(missing_dependencies: list[dict[str, object]]) -> list[dict[str, object]]:
    counts: dict[str, int] = {}
    for dependency in missing_dependencies:
        resolved_url = dependency.get("resolved_url")
        if not isinstance(resolved_url, str):
            continue
        host = urlsplit(resolved_url).netloc
        if not host:
            continue
        counts[host] = counts.get(host, 0) + 1
    return [
        {"host": host, "count": count}
        for host, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _missing_dependencies_by_source(missing_dependencies: list[dict[str, object]]) -> list[dict[str, object]]:
    counts: dict[str, int] = {}
    for dependency in missing_dependencies:
        source = dependency.get("source")
        if not isinstance(source, str) or not source:
            source = "unknown"
        counts[source] = counts.get(source, 0) + 1
    return [
        {"source": source, "count": count}
        for source, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _archived_final_urls(db: Session) -> set[tuple[str, str, str]]:
    identities: set[tuple[str, str, str]] = set()
    rows = (
        db.query(GetCapture.final_url_override, GetUrl.original_url)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .filter(
            GetCapture.is_deleted.is_(False),
            GetUrl.is_deleted.is_(False),
        )
        .all()
    )
    for final_url_override, original_url in rows:
        identity = _http_url_identity(final_url_override or original_url)
        if identity is not None:
            identities.add(identity)
    return identities


def _http_url_identity(value: object) -> tuple[str, str, str] | None:
    if not isinstance(value, str):
        return None
    try:
        return persisted_url_identity(value)
    except ValueError:
        return None


def _content_type_from_storage_path(storage_path: str) -> str | None:
    normalized = storage_path.split("?", 1)[0].split("#", 1)[0].lower()
    if normalized.endswith((".html", ".htm")):
        return "text/html"
    if normalized.endswith(".css"):
        return "text/css"
    return None
