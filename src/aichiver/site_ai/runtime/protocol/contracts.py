"""Protocol vocabulary and strict scalar validation primitives."""

from __future__ import annotations

from enum import Enum
import json
import re
from uuid import UUID

from site_package_sdk import JsonValue

from aichiver.site_ai.package.layout import normalize_job_id
from aichiver.url_identity import canonical_wire_url


class OperationKind(str, Enum):
    PROCESS_URL = "process_url"
    RENDER = "render"
    VALIDATION = "validation"
    ACTIVATION_PREPARE = "activation_prepare"
    PERIODIC = "periodic"
    FRONTEND_ACTION = "frontend_action"


class OperationCodecError(ValueError):
    pass


_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
_OBJECT_ID_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_STABLE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}\Z")
_PROJECT_SECOND_MAX = 2**31 - 1


def _exact_dict(value: object, keys: set[str], label: str) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != keys:
        raise OperationCodecError(
            f"{label} must contain exactly {', '.join(sorted(keys))}"
        )
    if not all(type(key) is str for key in value):
        raise OperationCodecError(f"{label} keys must be strings")
    return value


def _normalize_json(value: object, label: str) -> JsonValue:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        )
        return json.loads(encoded)  # type: ignore[no-any-return]
    except (TypeError, ValueError, RecursionError) as exc:
        raise OperationCodecError(f"{label} is not strict JSON") from exc


def _integer(value: object, label: str, *, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        raise OperationCodecError(f"{label} must be an integer")
    if value < minimum or value > maximum:
        raise OperationCodecError(f"{label} is outside its supported range")
    return value


def _signed_int32(value: object, label: str) -> int:
    return _integer(value, label, minimum=-(2**31), maximum=2**31 - 1)


def _optional_signed_int32(value: object, label: str) -> int | None:
    return None if value is None else _signed_int32(value, label)


def _nonnegative_signed_int32(value: object, label: str) -> int:
    return _integer(value, label, minimum=0, maximum=2**31 - 1)


def _positive_signed_int32(value: object, label: str) -> int:
    return _integer(value, label, minimum=1, maximum=2**31 - 1)


def _positive_int(value: object, label: str, *, maximum: int) -> int:
    return _integer(value, label, minimum=1, maximum=maximum)


def _project_second(value: object, label: str) -> int:
    return _integer(value, label, minimum=0, maximum=_PROJECT_SECOND_MAX)


def _optional_project_second(value: object, label: str) -> int | None:
    return None if value is None else _project_second(value, label)


def _boolean(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise OperationCodecError(f"{label} must be a boolean")
    return value


def _text(
    value: object,
    label: str,
    *,
    minimum_bytes: int,
    maximum_bytes: int | None,
) -> str:
    if type(value) is not str:
        raise OperationCodecError(f"{label} must be text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise OperationCodecError(f"{label} must be valid UTF-8") from exc
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise OperationCodecError(f"{label} must not contain control characters")
    if size < minimum_bytes or (maximum_bytes is not None and size > maximum_bytes):
        raise OperationCodecError(f"{label} has an invalid encoded length")
    return value


def _optional_text(value: object, label: str, *, maximum_bytes: int) -> str | None:
    if value is None:
        return None
    return _text(value, label, minimum_bytes=1, maximum_bytes=maximum_bytes)


def _nullable_text(value: object, label: str, *, maximum_bytes: int) -> str | None:
    if value is None:
        return None
    return _text(value, label, minimum_bytes=0, maximum_bytes=maximum_bytes)


def _digest(value: object, label: str) -> str:
    text = _text(value, label, minimum_bytes=64, maximum_bytes=64)
    if _DIGEST_RE.fullmatch(text) is None:
        raise ValueError(f"{label} must be lowercase SHA-256")
    return text


def _object_id(value: object, label: str) -> str:
    text = _text(value, label, minimum_bytes=40, maximum_bytes=64)
    if _OBJECT_ID_RE.fullmatch(text) is None:
        raise ValueError(f"{label} must be a full lowercase Git object ID")
    return text


def _stable_name(value: object, label: str, *, maximum_bytes: int) -> str:
    text = _text(value, label, minimum_bytes=1, maximum_bytes=maximum_bytes)
    if _STABLE_NAME_RE.fullmatch(text) is None:
        raise ValueError(f"{label} must be a stable identifier")
    return text


def _job_id(value: object) -> str:
    if type(value) is not str:
        raise OperationCodecError("job_id must be text")
    try:
        return normalize_job_id(value)
    except (TypeError, ValueError) as exc:
        raise OperationCodecError("job_id is not a safe canonical identity") from exc


def _uuid(value: object, label: str) -> UUID:
    text = _text(value, label, minimum_bytes=36, maximum_bytes=36)
    try:
        parsed = UUID(text)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"{label} must be a UUID") from exc
    if str(parsed) != text:
        raise ValueError(f"{label} must be a canonical lowercase UUID")
    return parsed


def _optional_uuid(value: object, label: str) -> UUID | None:
    return None if value is None else _uuid(value, label)


def _canonical_url(value: object, label: str) -> str:
    text = _text(value, label, minimum_bytes=1, maximum_bytes=16_384)
    try:
        canonical = canonical_wire_url(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be an absolute HTTP URL") from exc
    if canonical != text:
        raise ValueError(f"{label} must already be canonical")
    return text


__all__ = ["OperationCodecError", "OperationKind"]
