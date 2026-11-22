"""Exercise authoring observations without exposing platform storage encodings."""
from unittest.mock import patch

import httpx
import pytest

from aichiver.authoring.testing import sandbox
from site_package_sdk import ProcessUrlRequest, RateLimitDeferred
from tests.helpers.preview_candidate import candidate


@pytest.mark.parametrize('override_policy', [False, True])
def test_quota_reentry_restoration_and_decoded_payload_lengths(tmp_path, override_policy):
    root = candidate(tmp_path / 'candidate')
    if override_policy:
        lifecycle = root / 'lifecycle.py'
        lifecycle.write_text(lifecycle.read_text().replace(
            'from site_package_sdk import db', 'from site_package_sdk import db, http').replace(
            'def prepare():', 'def prepare():\n    http.set_rate_limit("example.com", [(60, 180), (3600, 7200)])'))
    calls = []
    first_child = True

    def transport(client, request):
        nonlocal first_child
        calls.append(str(request.url))
        if request.url.path == '/child' and first_child:
            first_child = False
            raise RateLimitDeferred('example.com', 1, 1)
        return httpx.Response(200, headers={'Content-Type': 'text/plain'},
            stream=httpx.ByteStream(b'payload'), request=request)

    request = ProcessUrlRequest(url='https://example.com/item/1', url_id=0,
        apex_domain_id=1, apex_hostname='example.com')
    with sandbox(apexes={1: 'example.com'}, candidate=root, package_id=1) as test:
        with patch.object(httpx.HTTPTransport, 'handle_request', transport):
            assert test.process(request).outcome == 'deferred'
            artifact_id = test.sql('SELECT artifact FROM sample_state')[0]['artifact']
            artifacts = {v['artifact_id']: v['size_bytes'] for v in test.artifacts()}
            assert artifacts[artifact_id] == len(b'payload')
            assert sorted(artifacts.values()) == [0, 7]
            quota_query = 'SELECT * FROM apex_rate_limit_windows ORDER BY apex_domain_id,duration_seconds'
            previous = test.sql(quota_query)
            start = len(calls)
            with pytest.raises(ValueError, match='scenario finished'):
                with test.defer_http('example.com', seconds=60):
                    for _ in range(2):
                        test.restart()
                        deferred = test.process(request)
                        assert deferred.outcome == 'deferred'
                        assert 1 <= deferred.retry_after_seconds <= 61
                    assert calls[start:] == []
                    assert test.sql('SELECT stage FROM sample_state') == [{'stage': 1}]
                    raise ValueError('scenario finished')
            assert test.sql(quota_query) == previous
            test.restart()
            assert test.process(request).outcome == 'completed'
            assert calls[start:] == ['https://example.com/child']
            assert {v['artifact_id']: v['size_bytes'] for v in test.artifacts()} == artifacts
            assert test.sql('SELECT stage FROM sample_state') == [{'stage': 2}]
