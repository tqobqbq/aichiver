from __future__ import annotations

from tests.helpers.sdk_host import run

import time

import httpx
import pytest

from aichiver.infra.http import DirectHttpClient
from aichiver.packages.factory import apex_quota_reservation
from site_package_sdk import DefaultSiteScript, ProcessUrlRequest, ProcessUrlResult

from tests.helpers.sdk_host import capabilities, sdk_call


class _Throttle:
    def __init__(self):
        self.calls = []
        self.used = {}

    def reserve(self, apex_id, *, cost, deadline_monotonic):
        self.calls.append((apex_id, cost, deadline_monotonic))
        used = self.used.get(apex_id, 0)
        if used + cost > 11:
            return 7.0
        self.used[apex_id] = used + cost
        return None


def test_packages_share_apex_costs_and_forward_the_operation_deadline() -> None:
    deadline = time.monotonic() + 30
    throttle = _Throttle()
    reserve = apex_quota_reservation(throttle)
    assert reserve("https://news.example.co.uk/a", deadline) is None
    assert reserve("https://api.example.co.uk/data.json", deadline) is None
    assert reserve("https://news.example.co.uk/b", deadline) == 7
    assert reserve("https://other.example/a", deadline) is None

    assert throttle.calls == [
        ("example.co.uk", 10, deadline),
        ("example.co.uk", 1, deadline),
        ("example.co.uk", 10, deadline),
        ("other.example", 10, deadline),
    ]


@pytest.mark.parametrize("delay, expected", [(0.0, 1), (3.5, 4), (7.0, 7), (90_000.0, 86_400)])
def test_default_process_defers_without_staging_a_failed_fetch(delay, expected) -> None:
    failures = []
    sends = []
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: sends.append(request))
    ) as raw:
        http = DirectHttpClient(raw)
        host = {**capabilities(http=http), "urls.stage_fetch_failure": lambda *args: failures.append(args)}
        with http.operation(None, reserve_request=lambda _url: delay), sdk_call(host):
            result = run(DefaultSiteScript().process_url(
                ProcessUrlRequest("https://example.com/", url_id=1, apex_domain_id=1, apex_hostname="example.com")
            ))

    assert result == ProcessUrlResult.deferred("rate_limited", retry_after_seconds=expected)
    assert failures == []
    assert sends == []
