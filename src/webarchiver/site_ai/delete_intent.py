"""Canonical encoding for durable package-delete replacement choices."""

from __future__ import annotations

import json
from typing import Mapping, Sequence

from webarchiver.site_ai.workflow_state import (
    MAX_REVIEW_INSTRUCTION_BYTES,
    WorkflowInvariantError,
    require_package_id,
)

_MAX_DATABASE_ID = (1 << 63) - 1


def encode_replacement_intent(
    replacements: Mapping[int, int],
    target_package_id: int,
) -> str:
    normalized = _normalize_replacements(
        replacements,
        target_package_id=target_package_id,
    )
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_REVIEW_INSTRUCTION_BYTES:
        raise WorkflowInvariantError(
            "delete replacement intent exceeds the "
            f"{MAX_REVIEW_INSTRUCTION_BYTES}-byte limit"
        )
    return encoded


def decode_replacement_intent(
    encoded: object,
    target_package_id: int,
) -> dict[int, int]:
    if not isinstance(encoded, str):
        raise WorkflowInvariantError("delete job is missing its replacement intent")
    if len(encoded.encode("utf-8")) > MAX_REVIEW_INSTRUCTION_BYTES:
        raise WorkflowInvariantError("delete replacement intent exceeds its byte limit")
    try:
        raw = json.loads(encoded, object_pairs_hook=_unique_json_object)
    except (TypeError, ValueError) as exc:
        raise WorkflowInvariantError("delete replacement intent is invalid JSON") from exc
    if not isinstance(raw, dict):
        raise WorkflowInvariantError("delete replacement intent must be a JSON object")

    replacements: dict[int, int] = {}
    for raw_apex_id, replacement in raw.items():
        try:
            apex_id = int(raw_apex_id)
        except (TypeError, ValueError) as exc:
            raise WorkflowInvariantError(
                "replacement intent apex ids must be positive integers"
            ) from exc
        if str(apex_id) != raw_apex_id:
            raise WorkflowInvariantError(
                "replacement intent apex ids must use canonical decimal notation"
            )
        replacements[apex_id] = replacement

    normalized = _normalize_replacements(
        replacements,
        target_package_id=target_package_id,
    )
    if encode_replacement_intent(normalized, target_package_id) != encoded:
        raise WorkflowInvariantError("delete replacement intent is not canonical")
    return normalized


def _normalize_replacements(
    replacements: Mapping[int, int],
    *,
    target_package_id: int,
) -> dict[int, int]:
    if not isinstance(replacements, Mapping):
        raise WorkflowInvariantError("replacement intent must be a mapping")
    normalized: dict[int, int] = {}
    for raw_apex_id, raw_package_id in replacements.items():
        if (
            isinstance(raw_apex_id, bool)
            or not isinstance(raw_apex_id, int)
            or raw_apex_id <= 0
            or raw_apex_id > _MAX_DATABASE_ID
        ):
            raise WorkflowInvariantError(
                "replacement apex id must be a positive database integer"
            )
        replacement = require_package_id(raw_package_id, allow_default=True)
        if replacement > _MAX_DATABASE_ID:
            raise WorkflowInvariantError(
                "replacement package id exceeds the database integer range"
            )
        if replacement == target_package_id:
            raise WorkflowInvariantError(
                "delete replacement cannot be the target package"
            )
        normalized[raw_apex_id] = replacement
    return normalized


def _unique_json_object(pairs: Sequence[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


__all__ = ["decode_replacement_intent", "encode_replacement_intent"]
