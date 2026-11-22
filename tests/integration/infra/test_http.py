from __future__ import annotations

import time

import httpx
from sqlalchemy import select

from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.capture.request_cost import request_cost_for_url
from aichiver.db.models import ApexDomain, ApexRateLimitWindow
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.cell import RunCancellation
from aichiver.url_identity import extract_apex_domain


def test_http_waits_for_postgres_window_without_charging_denied_attempts(
    postgres_database_engine,
) -> None:
    throttle = PostgresApexThrottle(engine=postgres_database_engine, windows=((1, 10), (60, 100)))
    cancellation = RunCancellation()
    cancellation.deadline = time.monotonic() + 10
    delays = []
    sent = []

    def reserve(url):
        delay = throttle.reserve(
            extract_apex_domain(url), cost=request_cost_for_url(url), deadline_monotonic=cancellation.deadline,
        )
        delays.append(delay)
        return delay

    def respond(request):
        sent.append(request.content)
        return httpx.Response(200, stream=httpx.ByteStream(b""), request=request)

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        with DirectHttpClient(raw).operation(cancellation, reserve_request=reserve) as direct:
            direct.post("https://example.com/submit", body=b"first")
            direct.post("https://example.com/submit", body=b"second")

    assert sent == [b"first", b"second"]
    assert delays.count(None) == 2
    assert all(0 < delay <= 2 for delay in delays if delay is not None)
    with postgres_database_engine.connect() as connection:
        costs = dict(connection.execute(select(
            ApexRateLimitWindow.duration_seconds, ApexRateLimitWindow.used_cost,
        ).join(ApexDomain, ApexDomain.id == ApexRateLimitWindow.apex_domain_id)
          .where(ApexDomain.apex_hostname == "example.com")).all())
    assert costs == {1: 10, 60: 20}
