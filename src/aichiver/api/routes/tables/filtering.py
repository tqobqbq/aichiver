from __future__ import annotations

from fastapi import HTTPException

from aichiver.application.platform import table_browser


def _filter_expression(
    column: object,
    operation: str,
    raw_value: str,
    *,
    table_name: str,
) -> object:
    """Map application filter failures to the table HTTP contract."""

    try:
        return table_browser.filter_expression(
            column,
            operation,
            raw_value,
            table_name=table_name,
        )
    except table_browser.TableBrowserError as exc:
        raise table_http_error(exc) from exc


def table_http_error(exc: table_browser.TableBrowserError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


__all__ = ["table_http_error"]
