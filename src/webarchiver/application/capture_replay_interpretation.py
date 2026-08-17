from __future__ import annotations

from typing import cast
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from webarchiver.http_content_type import (
    content_type_media_type,
    normalize_persisted_content_type_identity,
)
from webarchiver.replay import capture_lookup
from webarchiver.replay.dependency_index import build_dependency_index
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.url_identity import canonical_wire_url, persisted_url_identity


MAX_DEPENDENCY_QA_ENTRIES = 4096
MAX_DEPENDENCY_QA_IDENTITIES = capture_lookup.MAX_GET_CAPTURE_IDENTITY_PROBES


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
    unique_identities: set[tuple[str, str, str]] = set()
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
            if len(dependencies) >= MAX_DEPENDENCY_QA_ENTRIES:
                raise capture_lookup.ReplayStorageError(
                    "selected Capture dependency QA exceeds "
                    f"{MAX_DEPENDENCY_QA_ENTRIES} entries"
                )
            identity = _http_url_identity(resolved_url)
            if identity is not None and identity not in unique_identities:
                if len(unique_identities) >= MAX_DEPENDENCY_QA_IDENTITIES:
                    raise capture_lookup.ReplayStorageError(
                        "selected Capture dependency QA exceeds "
                        f"{MAX_DEPENDENCY_QA_IDENTITIES} unique URL identities"
                    )
                unique_identities.add(identity)
            dependencies.append(
                {
                    "resolved_url": resolved_url,
                    "source": dependency.get("source"),
                    "artifact_id": artifact_id,
                }
            )

    archived_urls = _archived_dependency_identities(db, dependencies)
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
        "archive_lookup_scope": "exact_get_replay_identity",
        "graph_verification_scope": "batched_latest_capture_per_unique_dependency_identity",
        "dependency_entry_limit": MAX_DEPENDENCY_QA_ENTRIES,
        "dependency_identity_limit": MAX_DEPENDENCY_QA_IDENTITIES,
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


def _archived_dependency_identities(
    db: Session,
    dependencies: list[dict[str, object]],
) -> set[tuple[str, str, str]]:
    """Probe only request-local dependency identities through verified replay.

    The former implementation materialized every GET Capture in the archive
    and treated its final redirect URL as replayable.  Dependency replay is
    actually addressed by the persisted original URL, so each unique URL in
    the selected Capture's dependency index now receives one bounded latest
    probe through the central complete-graph verifier.
    """

    urls_by_identity: dict[tuple[str, str, str], str] = {}
    for dependency in dependencies:
        resolved_url = dependency.get("resolved_url")
        if not isinstance(resolved_url, str):
            continue
        identity = _http_url_identity(resolved_url)
        if identity is None or identity in urls_by_identity:
            continue
        try:
            urls_by_identity[identity] = canonical_wire_url(resolved_url)
        except ValueError:
            continue

    selections = capture_lookup.latest_get_capture_selections(
        db,
        urls_by_identity.values(),
    )
    return {
        identity
        for identity, url in urls_by_identity.items()
        if url in selections
    }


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
