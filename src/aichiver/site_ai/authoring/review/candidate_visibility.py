from __future__ import annotations

from collections.abc import Iterable, Mapping
import re

from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_model_authored_source_value,
)
from aichiver.site_ai.authoring.visibility.aggregate import (
    MODEL_VISIBILITY_AUDIT_PROFILE,
    merge_model_visibility_audits,
)
from aichiver.site_ai.package.tree import PackageTree


CANDIDATE_VISIBILITY_ATTESTATION_PROFILE = (
    "aichiver-site-ai-candidate-visibility-attestation-v1"
)
CANDIDATE_VISIBILITY_ATTESTATION_KEY = "visibility_attestation"
_MODEL_AUTHORED_SOURCE_CLASS = "model_authored_source"
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_ATTESTATION_KEYS = frozenset(
    {
        "profile",
        "candidate_digest",
        "file_count",
        "bytes",
        "audit",
    }
)
_AUDIT_KEYS = frozenset(
    {
        "profile",
        "passed",
        "violation_count",
        "category_counts",
        "detector_counts",
        "source_class_counts",
        "checked_sources",
        "checked_chars",
    }
)


class CandidateVisibilityAttestationError(ValueError):
    """A candidate visibility receipt is absent, malformed, or unbound."""


def attest_candidate_visibility(
    tree: PackageTree,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Return a passing attestation for the exact immutable candidate tree."""

    receipt = audit_candidate_visibility(
        tree,
        forbidden_values=forbidden_values,
        allowed_literals=allowed_literals,
    )
    return require_candidate_visibility_attestation(
        receipt,
        candidate_digest=tree.digest,
        file_count=len(tree.entries),
        total_bytes=sum(len(entry.data) for entry in tree.entries),
    )


def audit_candidate_visibility(
    tree: PackageTree,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Audit the exact immutable tree and return its bounded host receipt.

    Each entry is scanned from the bytes already captured by ``PackageTree``.
    The audit therefore cannot describe a different filesystem generation from
    the digest, file count, or byte count in this receipt.  Forbidden literals
    remain host-only; only the bounded aggregate audit is returned.  Callers
    must pass the result through ``require_candidate_visibility_attestation``
    before persisting or granting authority.  Keeping the raw failing summary
    available lets the generation boundary retain its existing safe audit
    telemetry without rescanning a mutable filesystem path.
    """

    if type(tree) is not PackageTree:
        raise CandidateVisibilityAttestationError(
            "candidate visibility attestation requires an immutable package tree"
        )
    reusable_allowed_literals = tuple(allowed_literals)
    reusable_forbidden_values = (
        None
        if forbidden_values is None
        else {
            str(category): tuple(values)
            for category, values in forbidden_values.items()
        }
    )
    audits = tuple(
        audit_model_visible_model_authored_source_value(
            entry.data,
            forbidden_values=reusable_forbidden_values,
            allowed_literals=reusable_allowed_literals,
        )
        for entry in tree.entries
    )
    audit = merge_model_visibility_audits(*audits)
    total_bytes = sum(len(entry.data) for entry in tree.entries)
    return {
        "profile": CANDIDATE_VISIBILITY_ATTESTATION_PROFILE,
        "candidate_digest": tree.digest,
        "file_count": len(tree.entries),
        "bytes": total_bytes,
        "audit": audit,
    }


def require_candidate_visibility_attestation(
    value: object,
    *,
    candidate_digest: str,
    file_count: int,
    total_bytes: int,
) -> dict[str, object]:
    """Return a normalized, exact, passing attestation or fail closed."""

    if (
        type(value) is not dict
        or set(value) != _ATTESTATION_KEYS
        or value.get("profile") != CANDIDATE_VISIBILITY_ATTESTATION_PROFILE
        or value.get("candidate_digest") != candidate_digest
        or not isinstance(candidate_digest, str)
        or _SHA256_RE.fullmatch(candidate_digest) is None
        or type(value.get("file_count")) is not int
        or value.get("file_count") != file_count
        or type(value.get("bytes")) is not int
        or value.get("bytes") != total_bytes
        or type(file_count) is not int
        or file_count <= 0
        or type(total_bytes) is not int
        or total_bytes <= 0
    ):
        raise CandidateVisibilityAttestationError(
            "candidate visibility attestation is invalid"
        )
    audit = value.get("audit")
    checked_chars = audit.get("checked_chars") if type(audit) is dict else None
    expected_source_classes = {_MODEL_AUTHORED_SOURCE_CLASS: file_count}
    if (
        type(audit) is not dict
        or set(audit) != _AUDIT_KEYS
        or audit.get("profile") != MODEL_VISIBILITY_AUDIT_PROFILE
        or audit.get("passed") is not True
        or type(audit.get("violation_count")) is not int
        or audit.get("violation_count") != 0
        or audit.get("category_counts") != {}
        or audit.get("detector_counts") != {}
        or audit.get("source_class_counts") != expected_source_classes
        or type(audit.get("checked_sources")) is not int
        or audit.get("checked_sources") != file_count
        or type(checked_chars) is not int
        or checked_chars < 0
        or checked_chars > total_bytes
    ):
        raise CandidateVisibilityAttestationError(
            "candidate visibility attestation is invalid"
        )
    return {
        "profile": CANDIDATE_VISIBILITY_ATTESTATION_PROFILE,
        "candidate_digest": candidate_digest,
        "file_count": file_count,
        "bytes": total_bytes,
        "audit": {
            "profile": MODEL_VISIBILITY_AUDIT_PROFILE,
            "passed": True,
            "violation_count": 0,
            "category_counts": {},
            "detector_counts": {},
            "source_class_counts": dict(expected_source_classes),
            "checked_sources": file_count,
            "checked_chars": checked_chars,
        },
    }


__all__ = [
    "CANDIDATE_VISIBILITY_ATTESTATION_KEY",
    "CANDIDATE_VISIBILITY_ATTESTATION_PROFILE",
    "CandidateVisibilityAttestationError",
    "audit_candidate_visibility",
    "attest_candidate_visibility",
    "require_candidate_visibility_attestation",
]
