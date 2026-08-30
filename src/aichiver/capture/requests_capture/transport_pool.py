"""Service-owned reusable transports for HTTP capture."""

from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Literal

import httpx

from .direct_transport import _PinnedDirectTransport
from .proxy_transport import _PinnedProxyTransport


@dataclass(frozen=True, slots=True)
class _TransportKey:
    route: Literal["pinned-direct", "pinned-proxy"]
    trust_env: bool
    proxy_url: str | None


class _BorrowedTransport(httpx.BaseTransport):
    """Delegate requests without transferring transport ownership."""

    def __init__(self, transport: httpx.BaseTransport) -> None:
        self._transport = transport

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._transport.handle_request(request)

    def close(self) -> None:
        return None


class CaptureTransportPool:
    """Reuse pinned connection state while keeping each client request-local.

    Unpinned requests deliberately keep httpx's normal per-client transport.
    In particular, this preserves its environment-proxy routing behavior.
    Archive capture uses only pinned direct or pinned proxy routes.
    """

    def __init__(self) -> None:
        self._transports: dict[_TransportKey, httpx.BaseTransport] = {}
        self._closed = False
        self._lock = RLock()

    def borrow(
        self,
        *,
        proxy_url: str | None,
        pin_direct_connections: bool,
        pin_proxy_target_connections: bool,
        trust_env: bool,
    ) -> httpx.BaseTransport | None:
        key = _transport_key(
            proxy_url=proxy_url,
            pin_direct_connections=pin_direct_connections,
            pin_proxy_target_connections=pin_proxy_target_connections,
            trust_env=trust_env,
        )
        with self._lock:
            if self._closed:
                raise RuntimeError("capture transport pool is closed")
            if key is None:
                return None
            transport = self._transports.get(key)
            if transport is None:
                transport = _build_transport(key)
                self._transports[key] = transport
            return _BorrowedTransport(transport)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            transports = tuple(self._transports.values())
            self._transports.clear()

        failures: list[BaseException] = []
        for transport in transports:
            try:
                transport.close()
            except BaseException as failure:
                failures.append(failure)
        if failures:
            raise BaseExceptionGroup(
                "capture transport pool shutdown failed",
                failures,
            )


def _transport_key(
    *,
    proxy_url: str | None,
    pin_direct_connections: bool,
    pin_proxy_target_connections: bool,
    trust_env: bool,
) -> _TransportKey | None:
    if type(pin_direct_connections) is not bool:
        raise TypeError("pin_direct_connections must be a bool")
    if type(pin_proxy_target_connections) is not bool:
        raise TypeError("pin_proxy_target_connections must be a bool")
    if type(trust_env) is not bool:
        raise TypeError("trust_env must be a bool")
    if pin_direct_connections and pin_proxy_target_connections:
        raise ValueError("direct and proxy connection pinning are mutually exclusive")
    if pin_direct_connections:
        if proxy_url is not None:
            raise ValueError("direct connection pinning is unavailable through a proxy")
        return _TransportKey("pinned-direct", trust_env, None)
    if pin_proxy_target_connections:
        if proxy_url is None:
            raise ValueError("proxy target pinning requires an explicit proxy")
        return _TransportKey("pinned-proxy", trust_env, proxy_url)
    return None


def _build_transport(key: _TransportKey) -> httpx.BaseTransport:
    if key.route == "pinned-direct":
        return _PinnedDirectTransport(trust_env=key.trust_env)
    assert key.proxy_url is not None
    return _PinnedProxyTransport(
        key.proxy_url,
        trust_env=key.trust_env,
    )


__all__ = ["CaptureTransportPool"]
