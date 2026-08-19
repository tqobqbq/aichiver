from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.failures import raise_http_failure
from aichiver.api.pagination import CursorError, decode_cursor, encode_cursor
from aichiver.api.routes.tables.filtering import table_http_error
from aichiver.api.routes.tables.serialization import cursor_value, serialize_model
from aichiver.application.platform import table_browser


router = APIRouter(prefix="/api/tables", tags=["tables"])


@router.get("")
def list_tables(db: Session = Depends(db_session)) -> dict[str, object]:
    return table_browser.list_tables(db)


@router.get("/stats")
def table_stats(db: Session = Depends(db_session)) -> dict[str, object]:
    return table_browser.table_stats(db)


@router.get("/{table_name}/schema")
def table_schema(
    table_name: str,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return table_browser.table_schema(db, table_name)
    except table_browser.TableBrowserError as exc:
        raise table_http_error(exc) from exc


@router.get("/{table_name}")
def list_table_rows(
    table_name: str,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
    sort_by: str | None = None,
    sort_dir: str = "desc",
    filter_column: str | None = None,
    filter_op: str = "contains",
    filter_value: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        query_plan = table_browser.prepare_table_query(
            table_name=table_name,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_column=filter_column,
            filter_op=filter_op,
            filter_value=filter_value,
        )
    except table_browser.TableBrowserError as exc:
        raise table_http_error(exc) from exc
    cursor_filters = {
        "sort_by": query_plan.sort_by,
        "sort_dir": sort_dir,
        "filter_column": filter_column,
        "filter_op": filter_op,
        "filter_value": filter_value,
    }
    try:
        cursor_payload = (
            decode_cursor(
                cursor,
                f"table:{table_name}",
                filters=cursor_filters,
            )
            if cursor
            else None
        )
    except CursorError as exc:
        raise HTTPException(status_code=400, detail="invalid cursor") from exc

    try:
        result = table_browser.browse_table(
            db,
            query_plan=query_plan,
            limit=limit,
            cursor_payload=cursor_payload,
        )
    except table_browser.TableBrowserError as exc:
        raise table_http_error(exc) from exc
    except table_browser.CaptureGraphUnavailable as exc:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
            exc=exc,
        )

    next_cursor = None
    if result.has_more and result.rows:
        last = result.rows[-1]
        next_cursor = encode_cursor(
            f"table:{table_name}",
            {
                "value": cursor_value(getattr(last, result.sort_by)),
                "primary_key": [
                    {
                        "name": column.key,
                        "value": cursor_value(getattr(last, column.key)),
                    }
                    for column in result.primary_key
                ],
            },
            filters=cursor_filters,
        )
    return {
        "table": table_name,
        "items": [
            serialize_model(
                row,
                result.columns,
                table_name=table_name,
            )
            for row in result.rows
        ],
        "columns": list(result.columns),
        "ordering": {
            "sort_by": result.sort_by,
            "sort_dir": result.sort_dir,
        },
        "has_more": result.has_more,
        "next_cursor": next_cursor,
    }


__all__ = ["list_table_rows", "list_tables", "router", "table_schema", "table_stats"]
