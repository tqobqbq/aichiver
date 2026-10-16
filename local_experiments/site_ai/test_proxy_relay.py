from __future__ import annotations

import socket
import socketserver
import threading

import pytest

from local_experiments.site_ai.proxy_relay import (
    ProxyRelayError,
    temporary_http_proxy_relay,
)


class _EchoHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        while payload := self.request.recv(64 * 1024):
            self.request.sendall(payload)


class _EchoServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def test_temporary_proxy_relay_forwards_bytes_without_exposing_upstream() -> None:
    upstream = _EchoServer(("127.0.0.1", 0), _EchoHandler)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    upstream_port = int(upstream.server_address[1])
    try:
        with temporary_http_proxy_relay(
            f"http://127.0.0.1:{upstream_port}"
        ) as relay:
            relay_port = int(relay.url.rsplit(":", 1)[1])
            assert relay_port != upstream_port
            with socket.create_connection(("127.0.0.1", relay_port), timeout=5) as client:
                client.sendall(b"site-ai-relay-probe")
                assert client.recv(64 * 1024) == b"site-ai-relay-probe"
    finally:
        upstream.shutdown()
        upstream.server_close()
        thread.join(timeout=5)


def test_temporary_proxy_relay_rejects_credentials() -> None:
    with pytest.raises(ProxyRelayError, match="uncredentialed HTTP URL"):
        with temporary_http_proxy_relay("http://user:secret@127.0.0.1:8080"):
            raise AssertionError("relay should not start")
