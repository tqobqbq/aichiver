"""HTTP listener shared by application and experiment launchers."""
from contextlib import contextmanager
from collections.abc import Iterator
import socket

# A 4096-character archive filter and its exact cursor can exceed 64 KiB.
HTTP_OPTIONS = {"http": "h11", "h11_max_incomplete_event_size": 96 * 1024}
HTTP_CLI_OPTIONS = ["--http", HTTP_OPTIONS["http"], "--h11-max-incomplete-event-size",
                    str(HTTP_OPTIONS["h11_max_incomplete_event_size"])]


@contextmanager
def bound_http_socket(host: str, port: int) -> Iterator[socket.socket | None]:
    """Keep the IPv6 wildcard dual-stack instead of asyncio's IPv6-only default.

    Other host values retain Uvicorn's normal binding behavior.
    """
    if host != "::":
        yield None
        return
    with socket.create_server((host, port), family=socket.AF_INET6, dualstack_ipv6=True) as listener:
        yield listener
