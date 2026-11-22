"""Real connections catch IPv6-only wildcard regressions without application data."""
import socket

from aichiver.infra.http_server import bound_http_socket


def test_wildcard_listener_accepts_ipv6_and_ipv4():
    with bound_http_socket("::", 0) as listener:
        listener.settimeout(2)
        port = listener.getsockname()[1]
        for host in ("::1", "127.0.0.1"):
            with socket.create_connection((host, port), timeout=2) as client:
                client.sendall(b"probe")
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(2)
                    assert connection.recv(5) == b"probe"


def test_explicit_host_uses_normal_uvicorn_binding():
    with bound_http_socket("127.0.0.1", 8000) as listener:
        assert listener is None
