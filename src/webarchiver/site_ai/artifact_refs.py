from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from webarchiver.storage.local_backend import (
    PackfileLocation,
    parse_packfile_storage_key,
)


ARTIFACT_ID_REF_KEYS = frozenset({"artifact_id", "response_artifact_id"})
ARTIFACT_STORAGE_REF_KEYS = frozenset({"artifact_path", "storage_path"})
ARTIFACT_REF_KEYS = ARTIFACT_ID_REF_KEYS | ARTIFACT_STORAGE_REF_KEYS
SOURCE_CAPTURE_REF_KEY = "source_capture"
SOURCE_CAPTURE_REF_KIND = "site_ai_source_capture"
MAX_SOURCE_CAPTURE_CONTENT_TYPE_BYTES = 512
MAX_ARTIFACT_REF_OCCURRENCES = 16_384
MAX_DISTINCT_ARTIFACT_REFS = 256

ArtifactReferenceIdentity = tuple[int | None, PackfileLocation | None]


class ArtifactReferenceLimitError(ValueError):
    """An authored result exceeds bounded Artifact-reference work."""


@dataclass(frozen=True, slots=True)
class ArtifactReferenceSummary:
    occurrences: int
    identities: frozenset[ArtifactReferenceIdentity]
    invalid_count: int


@dataclass(frozen=True, slots=True)
class SourceCaptureArtifactRef:
    artifact_id: int
    capture_kind: str
    content_type: str

    def to_json(self) -> dict[str, object]:
        return {
            "artifact_id": self.artifact_id,
            "capture_kind": self.capture_kind,
            "content_type": self.content_type,
            "kind": SOURCE_CAPTURE_REF_KIND,
        }


def is_artifact_ref_mapping(value: object) -> bool:
    return isinstance(value, dict) and bool(
        ARTIFACT_REF_KEYS & {str(key) for key in value}
    )


def is_nested_artifact_ref_value(value: object) -> bool:
    """Return whether terminal-reference metadata can contain more refs."""

    return isinstance(value, (dict, list, tuple)) or (
        isinstance(value, str) and value.startswith("artifact-pack://")
    )


def iter_artifact_refs(value: object) -> Iterator[object]:
    """Yield every semantic reference in an ``artifact_refs`` value.

    A mapping containing an identity key is itself one reference. Scalar
    metadata directly beside that identity remains metadata, but nested
    containers and pack URIs are still traversed so an outer identity cannot
    hide another semantic reference. Other mappings and sequences are
    transparent grouping containers, while positive integers and pack URIs are
    scalar references.
    """

    if is_artifact_ref_mapping(value):
        yield value
        for key, item in value.items():
            if str(key) in ARTIFACT_REF_KEYS:
                continue
            if is_nested_artifact_ref_value(item):
                yield from iter_artifact_refs(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from iter_artifact_refs(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from iter_artifact_refs(item)
    elif isinstance(value, int) and not isinstance(value, bool) and value > 0:
        yield value
    elif isinstance(value, str) and value.startswith("artifact-pack://"):
        yield value


def artifact_reference_identity(
    ref: object,
) -> ArtifactReferenceIdentity | None:
    """Parse one terminal Artifact reference without querying storage."""

    if isinstance(ref, bool):
        return None
    if isinstance(ref, int):
        return (ref, None) if ref > 0 else None
    if isinstance(ref, str):
        try:
            return None, parse_packfile_storage_key(ref)
        except ValueError:
            return None
    if not isinstance(ref, dict):
        return None

    artifact_ids: set[int] = set()
    locations: set[PackfileLocation] = set()
    saw_identity = False
    for key in ARTIFACT_ID_REF_KEYS:
        if key not in ref:
            continue
        saw_identity = True
        value = ref[key]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            return None
        artifact_ids.add(value)
    for key in ARTIFACT_STORAGE_REF_KEYS:
        if key not in ref:
            continue
        saw_identity = True
        value = ref[key]
        if not isinstance(value, str):
            return None
        try:
            locations.add(parse_packfile_storage_key(value))
        except ValueError:
            return None
    if not saw_identity or len(artifact_ids) > 1 or len(locations) > 1:
        return None
    return next(iter(artifact_ids), None), next(iter(locations), None)


def summarize_artifact_refs(
    values: Iterable[object],
    *,
    max_occurrences: int = MAX_ARTIFACT_REF_OCCURRENCES,
    max_distinct: int = MAX_DISTINCT_ARTIFACT_REFS,
) -> ArtifactReferenceSummary:
    """Parse and bound reference roots without performing database or file I/O."""

    for name, limit in (
        ("max_occurrences", max_occurrences),
        ("max_distinct", max_distinct),
    ):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError(f"{name} must be a positive integer")
    occurrences = 0
    invalid_count = 0
    identities: set[ArtifactReferenceIdentity] = set()
    for value in values:
        for ref in iter_artifact_refs(value):
            occurrences += 1
            if occurrences > max_occurrences:
                raise ArtifactReferenceLimitError(
                    "artifact reference occurrences exceed the bounded limit: "
                    f"max_occurrences={max_occurrences}"
                )
            identity = artifact_reference_identity(ref)
            if identity is None:
                invalid_count += 1
                continue
            identities.add(identity)
            if len(identities) > max_distinct:
                raise ArtifactReferenceLimitError(
                    "distinct artifact references exceed the bounded limit: "
                    f"max_distinct={max_distinct}"
                )
    return ArtifactReferenceSummary(
        occurrences=occurrences,
        identities=frozenset(identities),
        invalid_count=invalid_count,
    )


def source_capture_artifact_ref(
    *,
    artifact_id: int,
    capture_kind: str,
    content_type: str | None,
) -> SourceCaptureArtifactRef:
    if (
        isinstance(artifact_id, bool)
        or not isinstance(artifact_id, int)
        or artifact_id <= 0
    ):
        raise ValueError("source capture artifact_id must be a positive integer")
    normalized_kind = str(capture_kind or "").strip().casefold()
    if normalized_kind not in {"get", "post"}:
        raise ValueError("source capture kind must be get or post")
    normalized_content_type = str(content_type or "text/html").strip().casefold()
    if not normalized_content_type:
        normalized_content_type = "text/html"
    if not _content_type_within_limit(normalized_content_type):
        raise ValueError("source capture content_type exceeds its byte limit")
    return SourceCaptureArtifactRef(
        artifact_id=artifact_id,
        capture_kind=normalized_kind,
        content_type=normalized_content_type,
    )


def source_capture_artifact_ref_from_record(
    record: object,
) -> SourceCaptureArtifactRef | None:
    if not isinstance(record, dict):
        return None
    refs = record.get("artifact_refs")
    if not isinstance(refs, dict) or SOURCE_CAPTURE_REF_KEY not in refs:
        return None
    value = refs[SOURCE_CAPTURE_REF_KEY]
    if not isinstance(value, dict):
        raise ValueError("artifact_refs.source_capture must be an object")
    expected_keys = {"artifact_id", "capture_kind", "content_type", "kind"}
    if set(value) != expected_keys:
        raise ValueError("artifact_refs.source_capture has an invalid shape")
    if value.get("kind") != SOURCE_CAPTURE_REF_KIND:
        raise ValueError("artifact_refs.source_capture has an invalid kind")
    artifact_id = value.get("artifact_id")
    capture_kind = value.get("capture_kind")
    content_type = value.get("content_type")
    if (
        isinstance(artifact_id, bool)
        or not isinstance(artifact_id, int)
        or artifact_id <= 0
    ):
        raise ValueError("artifact_refs.source_capture has an invalid artifact_id")
    if not isinstance(capture_kind, str) or capture_kind not in {"get", "post"}:
        raise ValueError("artifact_refs.source_capture has an invalid capture_kind")
    if (
        not isinstance(content_type, str)
        or not content_type
        or content_type != content_type.strip().casefold()
        or not _content_type_within_limit(content_type)
    ):
        raise ValueError("artifact_refs.source_capture has an invalid content_type")
    return SourceCaptureArtifactRef(
        artifact_id=artifact_id,
        capture_kind=capture_kind,
        content_type=content_type,
    )


def _content_type_within_limit(value: str) -> bool:
    if len(value) > MAX_SOURCE_CAPTURE_CONTENT_TYPE_BYTES:
        return False
    try:
        return len(value.encode("utf-8")) <= MAX_SOURCE_CAPTURE_CONTENT_TYPE_BYTES
    except UnicodeEncodeError:
        return False


__all__ = [
    "ARTIFACT_ID_REF_KEYS",
    "ARTIFACT_REF_KEYS",
    "ARTIFACT_STORAGE_REF_KEYS",
    "ArtifactReferenceIdentity",
    "ArtifactReferenceLimitError",
    "ArtifactReferenceSummary",
    "MAX_ARTIFACT_REF_OCCURRENCES",
    "MAX_DISTINCT_ARTIFACT_REFS",
    "MAX_SOURCE_CAPTURE_CONTENT_TYPE_BYTES",
    "SOURCE_CAPTURE_REF_KEY",
    "SOURCE_CAPTURE_REF_KIND",
    "SourceCaptureArtifactRef",
    "artifact_reference_identity",
    "is_artifact_ref_mapping",
    "is_nested_artifact_ref_value",
    "iter_artifact_refs",
    "source_capture_artifact_ref",
    "source_capture_artifact_ref_from_record",
    "summarize_artifact_refs",
]
