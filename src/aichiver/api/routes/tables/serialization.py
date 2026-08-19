from __future__ import annotations

from datetime import datetime
from enum import Enum
from uuid import UUID

from aichiver.api.pagination import datetime_cursor_value
from aichiver.application.platform import table_browser
from aichiver.artifact_locator import artifact_id_wire
from aichiver.capture_identity import capture_id_wire
from aichiver.db.enums import HumanSubjectKind
from aichiver.time import unix_seconds


def serialize_model(
    row: object,
    columns: dict[str, object],
    *,
    table_name: str,
) -> dict[str, object]:
    return {
        name: (
            "[REDACTED]"
            if table_browser.is_sensitive(name)
            else table_json_value(
                table_name,
                name,
                getattr(row, name),
                row=row,
            )
        )
        for name in columns
    }


def table_json_value(
    table_name: str,
    column_name: str,
    value: object,
    *,
    row: object,
) -> object:
    capture_kind = _capture_identity_kind(
        table_name,
        column_name,
        row=row,
    )
    if capture_kind is not None and value is not None:
        return {"kind": capture_kind, "id": capture_id_wire(int(value))}
    if (
        table_browser.is_artifact_identity_column(table_name, column_name)
        and value is not None
    ):
        return artifact_id_wire(int(value))
    return json_value(value)


def _capture_identity_kind(
    table_name: str,
    column_name: str,
    *,
    row: object,
) -> str | None:
    if column_name == "id" and table_name in {"get_captures", "post_captures"}:
        return "get" if table_name == "get_captures" else "post"
    if (
        table_name == "get_url_states"
        and column_name == "last_complete_get_capture_id"
    ):
        return "get"
    if table_name != "human_labels" or column_name != "subject_id":
        return None
    subject_kind = getattr(row, "subject_kind", None)
    if subject_kind is HumanSubjectKind.GET_CAPTURE:
        return "get"
    if subject_kind is HumanSubjectKind.POST_CAPTURE:
        return "post"
    return None


def json_value(value: object) -> object:
    if isinstance(value, datetime):
        return unix_seconds(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, bytes):
        return f"[BINARY {len(value)} bytes]"
    if isinstance(value, UUID):
        return str(value)
    return value


def cursor_value(value: object) -> object:
    return (
        datetime_cursor_value(value)
        if isinstance(value, datetime)
        else json_value(value)
    )


__all__ = ["cursor_value", "serialize_model", "table_json_value"]
