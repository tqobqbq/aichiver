"""Host-side ephemeral TCP relay for clean-room proxy experiments.

The generator receives only the relay endpoint.  The configured upstream proxy
stays in the experiment controller and never enters the model prompt or shell
environment.  The relay is transport-agnostic at the byte level; the current
experiment accepts an ordinary HTTP proxy URL so clients can keep using the
standard HTTP(S)_PROXY variables.
"""

from __future__ import annotations

import select
import socket
import socketserver
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator
from urllib.parse import urlsplit


class ProxyRelayError(ValueError):
    """The host-side upstream proxy cannot be relayed safely."""


class _RelayServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    upstream_address: tuple[str, int]


class _RelayHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server = self.server
        if not isinstance(server, _RelayServer):  # pragma: no cover - invariant
            return
        try:
            upstream = socket.create_connection(server.upstream_address, timeout=10.0)
        except OSError:
            return
        with upstream:
            client = self.request
            client.settimeout(None)
            upstream.settimeout(None)
            readers: list[socket.socket] = [client, upstream]
            peers = {client: upstream, upstream: client}
            while readers:
                try:
                    ready, _, _ = select.select(readers, (), (), 30.0)
                except (OSError, ValueError):
                    return
                if not ready:
                    continue
                for source in ready:
                    target = peers[source]
                    try:
                        payload = source.recv(64 * 1024)
                    except OSError:
                        return
                    if not payload:
                        readers.remove(source)
                        try:
                            target.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                        continue
                    try:
                        target.sendall(payload)
                    except OSError:
                        return


@dataclass(frozen=True, slots=True)
class ProxyRelay:
    """One temporary model-visible relay endpoint."""

    url: str


@contextmanager
def temporary_http_proxy_relay(upstream_url: str) -> Iterator[ProxyRelay]:
    """Forward an ephemeral loopback port to one host-configured HTTP proxy."""

    raw = str(upstream_url or "").strip()
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise ProxyRelayError("upstream proxy URL is invalid") from exc
    if (
        parsed.scheme != "http"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ProxyRelayError("upstream proxy must be an uncredentialed HTTP URL")
    try:
        port = parsed.port or 80
    except ValueError as exc:
        raise ProxyRelayError("upstream proxy URL is invalid") from exc

    server = _RelayServer(("127.0.0.1", 0), _RelayHandler)
    server.upstream_address = (parsed.hostname, port)
    thread = threading.Thread(
        target=server.serve_forever,
        name="site-ai-proxy-relay",
        daemon=True,
    )
    thread.start()
    relay_port = int(server.server_address[1])
    try:
        yield ProxyRelay(url=f"http://127.0.0.1:{relay_port}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


__all__ = ["ProxyRelay", "ProxyRelayError", "temporary_http_proxy_relay"]
