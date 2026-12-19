from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import sqlalchemy as sa
from pydantic import SecretStr
from sqlalchemy.orm import sessionmaker

from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.db.models import ApexDomain, ApexRateLimitWindow
from aichiver.packages.factory import (
    build_host_resources,
    production_environment_factory,
)
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot
from site_package_sdk import ProcessUrlRequest, ProcessUrlResult

_ROUTER = """
from os import getpid
from sqlalchemy import text
from site_package_sdk import DefaultSiteScript, db, http

class Site(DefaultSiteScript):
    def fetch(self, url):
        backend = db.scalar(text('SELECT pg_backend_pid()'))
        response = http.get(url)
        return response.status_code, backend, getpid()

SITE = Site()

def select(url, function_name, kwargs):
    return getattr(SITE, function_name)(**kwargs)
"""


def test_calls_share_quota_and_http_pool_but_never_cookies(
    postgres_database_engine: sa.Engine, tmp_path: Path, monkeypatch
) -> None:
    # This test observes our local connection pool, not an environment proxy's.
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    delays = []

    def request_delay():
        delays.append(0.01)
        return delays[-1]

    monkeypatch.setattr("aichiver.packages.factory.request_delay_seconds", request_delay)
    observed = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            observed.append((self.client_address[1], self.headers.get("Cookie")))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.send_header("Set-Cookie", "sid=previous-operation; Path=/")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    source = tmp_path / "package-source"
    source.mkdir()
    (source / "router.py").write_text(_ROUTER, encoding="utf-8")
    snapshots = {
        package_id: RuntimeSnapshot(package_id, source, "http-audit")
        for package_id in (1, 2)
    }
    engine = postgres_database_engine
    with sessionmaker(engine).begin() as setup:
        setup.add(ApexDomain(id=1, apex_hostname="127.0.0.1"))
    resources = build_host_resources(
        session_factory=sessionmaker(engine, expire_on_commit=False),
        layout=PackageLayout(tmp_path / "state", source),
        settings=SimpleNamespace(
            local_artifact_root=tmp_path / "artifacts",
            local_artifact_packfile_max_bytes=4096,
            default_request_timeout_seconds=5.0,
            site_ai_authoring_proxy_pool_json=SecretStr('{"routes":[]}'),
        ),
    )
    throttle = PostgresApexThrottle(engine=engine, windows=((60, 20),))
    runtime = PackageRuntime(
        snapshots.__getitem__,
        environment_factory=production_environment_factory(resources, throttle=throttle),
        pycache=tmp_path / "pycache",
    )
    url = f"http://127.0.0.1:{server.server_port}/page"
    try:
        first = runtime.call(1, "router", "fetch", {"url": url}, url=url, timeout=15)
        second = runtime.call(1, "router", "fetch", {"url": url}, url=url, timeout=15)
        assert first[0] == second[0] == 200
        assert first[1] > 0 and second[1] > 0
        # One resident Cell serves both calls, yet each call has its own cookies.
        assert first[2] == second[2]
        assert runtime.status_snapshot()["active_count"] == 0
        assert len(observed) == 2
        assert observed[0][0] == observed[1][0]
        assert observed[0][1] is observed[1][1] is None

        request = ProcessUrlRequest(url, url_id=1, apex_domain_id=1, apex_hostname="127.0.0.1")
        deferred = runtime.call(
            2, "router", "process_url", {"request": request}, url=url, timeout=15
        )
        assert type(deferred) is ProcessUrlResult
        assert deferred.outcome == "deferred"
        assert deferred.reason_code == "rate_limited"
        # Persisted deadlines round up to the next whole ProjectSecond.
        assert 1 <= deferred.retry_after_seconds <= 61
        assert len(observed) == 2
        assert len(delays) == 3
        with engine.connect() as connection:
            assert connection.scalar(
                sa.select(ApexRateLimitWindow.used_cost).where(
                    ApexRateLimitWindow.apex_domain_id == 1
                )
            ) == 20
    finally:
        runtime.close()
        resources.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
