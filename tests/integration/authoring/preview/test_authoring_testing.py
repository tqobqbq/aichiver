"""Real small PostgreSQL/Runtime/browser checks for the reusable authoring tool."""
from unittest.mock import patch

import httpx
import pytest
from playwright.sync_api import sync_playwright, expect

from tests.helpers.preview_candidate import candidate
from aichiver.authoring.sdk_reference import sdk_reference
from aichiver.authoring.testing import sandbox
from site_package_sdk import ProcessUrlRequest, RateLimitDeferred


def test_committed_reentry_measurement_and_real_frontend(tmp_path):
    root=candidate(tmp_path/'candidate')
    calls=[]
    defer=[True]
    def transport(client,request):
        calls.append(str(request.url))
        if request.url.path=='/child' and defer[0]:
            defer[0]=False
            raise RateLimitDeferred('example.com',1,1)
        return httpx.Response(200,headers={'Content-Type':'text/plain'},
                              stream=httpx.ByteStream(b'payload'),request=request)
    with sandbox(apexes={1:'example.com'},candidate=root,package_id=1) as test:
        temporary=test.layout.state_root.parent
        request=ProcessUrlRequest(url='https://example.com/item/1',url_id=0,apex_domain_id=1,apex_hostname='example.com')
        with patch.object(httpx.HTTPTransport,'handle_request',transport):
            assert test.process(request).outcome=='deferred'
            before=test.storage_stats()
            assert before=={'artifact_count':2,'artifact_bytes':7,'packfile_bytes':8,'resource_bytes':0}
            test.restart()
            assert test.sql('SELECT stage FROM sample_state')==[{'stage':1}]
            start=len(calls)
            assert test.process(request).outcome=='completed'
            assert calls[start:]==['https://example.com/child']
            assert test.storage_stats()==before
        errors=[]
        with test.frontend() as url, sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,args=['--no-sandbox'])
            page=browser.new_page()
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(url,wait_until='networkidle')
            assert '/_rev/' in page.url
            expect(page.locator('#setting')).to_have_text('0')
            page.locator('#save').click()
            expect(page.locator('#setting')).to_have_text('7')
            assert test.sql('SELECT setting FROM sample_state')==[{'setting':7}]
            browser.close()
        assert errors==[]
        test.restart()
        assert test.sql('SELECT stage,setting FROM sample_state')==[{'stage':2,'setting':7}]
    assert not temporary.exists()


def test_context_failure_cleans_resources_and_next_database_is_fresh(tmp_path):
    root=candidate(tmp_path/'candidate')
    try:
        with sandbox(apexes={1:'example.com'},candidate=root,package_id=1) as test:
            temporary=test.layout.state_root.parent
            test.sql('INSERT INTO sample_state VALUES(1,9,9,NULL)')
            raise ValueError('deliberate scenario failure')
    except ValueError as error:
        assert str(error)=='deliberate scenario failure'
    assert not temporary.exists()
    with sandbox(apexes={1:'example.com'},candidate=root,package_id=1) as next_test:
        assert next_test.sql('SELECT * FROM sample_state')==[]


def test_lifecycle_dispatch_rolls_back_validation_and_commits_prepare(tmp_path):
    root = candidate(tmp_path / 'candidate')
    (root / 'lifecycle.py').write_text('''from site_package_sdk import db
def prepare():
    db.execute("CREATE TABLE IF NOT EXISTS lifecycle_calls(phase text NOT NULL)")
    db.execute("INSERT INTO lifecycle_calls VALUES ('prepare')")
def trial():
    db.execute("INSERT INTO lifecycle_calls VALUES ('trial')")
''')
    with sandbox(apexes={1: 'example.com'}, candidate=root, package_id=1) as test:
        assert test.sql('SELECT phase FROM lifecycle_calls') == [{'phase': 'prepare'}]
        with pytest.raises(ValueError, match='prepare then trial'):
            test.call('lifecycle', 'trial')
        assert test.sql('SELECT phase FROM lifecycle_calls') == [{'phase': 'prepare'}]
        test.call('lifecycle', 'validate')
        test.restart()
        assert test.sql('SELECT phase FROM lifecycle_calls') == [{'phase': 'prepare'}]
        test.call('lifecycle', 'prepare')
        test.restart()
        assert test.sql('SELECT phase,count(*) AS n FROM lifecycle_calls GROUP BY phase ORDER BY phase') == [
            {'phase': 'prepare', 'n': 2}]
    help_text = sdk_reference('testing.Sandbox.call')['details']['testing.Sandbox.call']
    assert "test.call('lifecycle', 'validate')" in help_text
    assert 'rollback' in help_text


def test_published_sandbox_example_defers_then_replays_retained_responses(tmp_path, monkeypatch):
    from aichiver.authoring.sdk_reference import _SANDBOX_EXAMPLE

    monkeypatch.setenv("AICHIVER_CANDIDATE_ROOT", str(candidate(tmp_path / "candidate")))
    monkeypatch.setenv("AICHIVER_TARGET_PACKAGE_ID", "1")
    namespace = {}
    exec(compile(_SANDBOX_EXAMPLE, "testing.sandbox", "exec"), namespace)
    stats = namespace["verify"]({
        f"https://example.com/{path}": (200, {"Content-Type": "text/plain"}, b"payload")
        for path in ("parent", "child")
    })
    assert stats["http_calls"] == 2
    assert stats["artifact_bytes"] == 7
