"""The live CLI's connection to the single serving application."""

from __future__ import annotations

import math
from typing import Self

import httpx

from aichiver.url_identity import canonical_origin
from aichiver.config import ClientSettings

CLEANUP_GRACE_SECONDS = 30.0


class OperatorHttpError(RuntimeError):
    def __init__(self, payload: dict[str, object], *, exit_code: int = 1) -> None:
        self.payload = payload
        self.exit_code = exit_code
        super().__init__(str(payload.get("error_kind", "operator_request_failed")))


class OperatorHttpClient:
    def __init__(
        self,
        origin: str,
        *,
        authorization: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.origin = canonical_origin(origin)
        headers = {"Accept": "application/json"}
        if authorization:
            headers["Authorization"] = authorization
        self._http = httpx.Client(
            base_url=self.origin,
            headers=headers,
            transport=transport,
            follow_redirects=False,
        )

    @classmethod
    def from_environment(cls) -> Self:
        settings = ClientSettings()
        authorization = settings.operator_authorization
        return cls(
            settings.app_origin,
            authorization=(
                None if authorization is None else authorization.get_secret_value()
            ),
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._http.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, object] | None = None,
        operation_seconds: float = 30.0,
    ) -> object:
        if not math.isfinite(operation_seconds) or operation_seconds <= 0:
            raise ValueError("operation_seconds must be positive and finite")
        try:
            response = self._http.request(
                method,
                path,
                json=payload,
                headers={} if method == "GET" else {"Origin": self.origin},
                timeout=httpx.Timeout(
                    connect=5.0,
                    read=operation_seconds + CLEANUP_GRACE_SECONDS,
                    write=30.0,
                    pool=5.0,
                ),
            )
        except httpx.RequestError as exc:
            # A write may have committed before its response was lost. HTTPX's
            # default transport does not retry, and neither does this client.
            raise OperatorHttpError(
                {
                    "error_kind": "operator_transport_error",
                    "reason": type(exc).__name__,
                    "next_action": (
                        "inspect_server_state_before_resubmitting"
                        if method != "GET"
                        else "check_application_connection"
                    ),
                }
            ) from exc
        try:
            value = response.json()
        except ValueError as exc:
            raise OperatorHttpError(
                {
                    "error_kind": "operator_invalid_response",
                    "http_status": response.status_code,
                    "reason": "expected_json",
                }
            ) from exc
        if not 200 <= response.status_code < 300:
            raise OperatorHttpError(
                {
                    "error_kind": "operator_http_error",
                    "http_status": response.status_code,
                    "detail": value,
                },
                exit_code=2 if response.status_code in {400, 422} else 1,
            )
        return value


__all__ = ["CLEANUP_GRACE_SECONDS", "OperatorHttpClient", "OperatorHttpError"]
