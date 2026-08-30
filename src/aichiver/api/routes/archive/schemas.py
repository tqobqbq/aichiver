from __future__ import annotations

from typing import Any

from fastapi import HTTPException


CAPTURE_GRAPH_UNAVAILABLE = "archive capture graph unavailable"
COMMIT_INDETERMINATE_MESSAGE = "reconcile original candidate; do not resubmit"
COMMIT_INDETERMINATE_OPENAPI: dict[str, Any] = {
    "description": (
        "PostgreSQL did not acknowledge COMMIT. Reconcile the returned original "
        "candidate and do not resubmit the archive request."
    ),
    "content": {
        "application/json": {
            "schema": {
                "type": "object",
                "required": [
                    "status",
                    "capture_kind",
                    "capture_id",
                    "url",
                    "next_action",
                ],
                "properties": {
                    "status": {"type": "string", "const": "commit_indeterminate"},
                    "capture_kind": {
                        "type": "string",
                        "enum": ["get", "post"],
                    },
                    "capture_id": {
                        "type": "string",
                        "pattern": "^(?:0|[1-9][0-9]*)$",
                    },
                    "url": {"type": "string", "format": "uri"},
                    "next_action": {
                        "type": "string",
                        "const": COMMIT_INDETERMINATE_MESSAGE,
                    },
                },
            }
        }
    },
}


def capture_graph_http_error(_exc: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail=CAPTURE_GRAPH_UNAVAILABLE)


__all__ = [
    "COMMIT_INDETERMINATE_MESSAGE",
    "COMMIT_INDETERMINATE_OPENAPI",
    "capture_graph_http_error",
]
