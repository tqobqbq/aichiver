"""Replay capture and graph validation."""

from __future__ import annotations

from typing import TypeVar
from uuid import UUID

from aichiver.artifact_identity import ARTIFACT_HASH_BYTES
from aichiver.capture_identity import (
    CAPTURE_GENERATOR_SLOT,
    capture_finished_at,
    unpack_capture_id,
)
from aichiver.db.models import Artifact
from aichiver.time import unix_seconds
from aichiver.url_identity import (
    canonical_wire_url,
    path_digest,
    reconstruct_persisted_url,
)

from .models import _ReplayGraph

_T = TypeVar("_T")


def capture_second(capture_or_id: object) -> int:
    """Decode one Capture ID to public Unix seconds."""

    capture_id = (
        capture_or_id
        if isinstance(capture_or_id, int) and not isinstance(capture_or_id, bool)
        else getattr(capture_or_id, "id", None)
    )
    if not isinstance(capture_id, int) or isinstance(capture_id, bool):
        raise TypeError("capture must expose an integer id")
    return unix_seconds(capture_finished_at(capture_id))

def _validate_graph(
    graph: _ReplayGraph,
    *,
    expected_url: str | None,
    expected_request_artifact_id: int | None,
) -> str:
    capture = graph.capture
    capture_id = _integer_id(capture.id, "Capture id")
    parts = unpack_capture_id(capture_id)
    if parts.generator_slot != CAPTURE_GENERATOR_SLOT:
        raise ValueError("Capture uses an unsupported generator slot")
    url = _required(graph.url, "URL")
    full_domain_id = _integer_id(graph.full_domain_id, "full-domain id")
    full_domain_apex_id = _integer_id(
        graph.full_domain_apex_id,
        "full-domain apex id",
    )
    apex_domain_id = _integer_id(graph.apex_domain_id, "apex id")
    if _integer_id(capture.url_id, "Capture URL id") != _integer_id(url.id, "URL id"):
        raise ValueError("Capture URL identity is inconsistent")
    if _integer_id(url.full_domain_id, "URL full-domain id") != full_domain_id:
        raise ValueError("URL full-domain identity is inconsistent")
    if full_domain_apex_id != apex_domain_id:
        raise ValueError("full-domain apex identity is inconsistent")
    if url.path_digest != path_digest(url.path):
        raise ValueError("URL path digest is inconsistent")
    reconstructed = reconstruct_persisted_url(
        apex_hostname=graph.apex_hostname,
        subdomain=graph.subdomain,
        is_https=url.is_https,
        path=url.path,
    )
    if expected_url is not None and reconstructed != canonical_wire_url(expected_url):
        raise ValueError("Capture belongs to a different URL identity")

    _validate_artifact(
        _required(graph.response_artifact, "response Artifact"),
        graph.response_file_id,
        graph.response_written_bytes,
    )
    if graph.kind == "get":
        if _integer_id(capture.artifact_id, "response Artifact id") != _integer_id(
            graph.response_artifact.id,
            "Artifact id",
        ):
            raise ValueError("response Artifact identity is inconsistent")
    else:
        if _integer_id(capture.response_artifact_id, "response Artifact id") != _integer_id(
            graph.response_artifact.id,
            "Artifact id",
        ):
            raise ValueError("response Artifact identity is inconsistent")
        request_artifact = _required(graph.request_artifact, "request Artifact")
        _validate_artifact(
            request_artifact,
            graph.request_file_id,
            graph.request_written_bytes,
        )
        request_artifact_id = _integer_id(request_artifact.id, "request Artifact id")
        if _integer_id(capture.request_artifact_id, "Capture request Artifact id") != request_artifact_id:
            raise ValueError("request Artifact identity is inconsistent")
        if (
            expected_request_artifact_id is not None
            and request_artifact_id != expected_request_artifact_id
        ):
            raise ValueError("request Artifact does not match the request body")
        request_type_id = _integer_id(
            graph.request_content_type_id,
            "request ContentTypeCode id",
        )
        request_type_name = graph.request_content_type_name
        if (
            _integer_id(url.request_content_type_code, "request Content-Type id")
            != request_type_id
            or not isinstance(request_type_name, str)
            or not request_type_name.strip()
        ):
            raise ValueError("request Content-Type identity is inconsistent")

    response_type_id = _integer_id(
        graph.response_content_type_id,
        "response ContentTypeCode id",
    )
    response_type_name = graph.response_content_type_name
    if (
        _integer_id(capture.content_type_code, "response Content-Type id")
        != response_type_id
        or not isinstance(response_type_name, str)
        or not response_type_name.strip()
    ):
        raise ValueError("response Content-Type identity is inconsistent")
    if capture.proxy_endpoint_id is not None and graph.proxy_id is None:
        raise ValueError("proxy endpoint is missing")
    if graph.proxy_id is not None and _integer_id(
        capture.proxy_endpoint_id,
        "Capture proxy endpoint id",
    ) != _integer_id(graph.proxy_id, "proxy endpoint id"):
        raise ValueError("proxy endpoint identity is inconsistent")
    status = capture.http_status
    if status is not None and (
        isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599
    ):
        raise ValueError("HTTP status is invalid")
    final_url = capture.final_url_override
    if final_url is not None:
        if (
            not isinstance(final_url, str)
            or canonical_wire_url(final_url) != final_url
            or final_url == reconstructed
        ):
            raise ValueError("final URL override is invalid or redundant")
    return reconstructed

def _validate_artifact(
    artifact: Artifact,
    artifact_file_id: int | None,
    written_bytes: int | None,
) -> None:
    _integer_id(artifact.id, "Artifact id")
    # Decoding proves the locator is within the signed 23/40-bit layout.
    file_id = artifact.file_id
    offset = artifact.offset
    if file_id != _integer_id(
        artifact_file_id,
        "ArtifactFile id",
    ):
        raise ValueError("ArtifactFile identity is inconsistent")
    if not isinstance(artifact.content_key, UUID):
        raise ValueError("Artifact content key is invalid")
    if not isinstance(artifact.content_hash, bytes) or len(artifact.content_hash) != ARTIFACT_HASH_BYTES:
        raise ValueError("Artifact content hash is invalid")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("Artifact offset is invalid")
    size = artifact.size_bytes
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise ValueError("Artifact size is invalid")
    if (
        isinstance(written_bytes, bool)
        or not isinstance(written_bytes, int)
        or written_bytes < offset + size
    ):
        raise ValueError("Artifact extends beyond its packfile")

def _required(value: _T | None, label: str) -> _T:
    if value is None:
        raise ValueError(f"{label} is missing")
    return value

def _integer_id(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    return value

def validate_capture_id(value: object) -> int:
    """Validate the current production Capture-ID layout."""

    capture_id = _integer_id(value, "Capture id")
    parts = unpack_capture_id(capture_id)
    if parts.generator_slot != CAPTURE_GENERATOR_SLOT:
        raise ValueError("Capture uses an unsupported generator slot")
    return capture_id

def _validate_target_second(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("target timestamp must be a non-negative Unix second")
    return value
