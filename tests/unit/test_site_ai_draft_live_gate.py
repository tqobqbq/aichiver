from __future__ import annotations

from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, quote, unquote, urlsplit

import pytest

from webarchiver.site_ai import draft_live_gate
from webarchiver.site_ai.agent_lease import FinishArtifacts
from webarchiver.site_ai.contracts import LiveCheck
from webarchiver.site_ai.draft_live_gate import (
    DraftLiveCheckResult,
    run_draft_live_gate,
)
from webarchiver.time import unix_seconds


@pytest.fixture(autouse=True)
def _public_test_dns(monkeypatch) -> None:
    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("93.184.216.34"),),
    )


def _artifacts() -> FinishArtifacts:
    return FinishArtifacts(
        scripts=["0.py"],
        codecs=["0.codec.html"],
        router="router.py",
        active_crawl={
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
        live_checks=[
            {
                "url": "https://example.com/items/1",
                "page_type": "article-detail",
                "page_role": "detail",
                "crawler": "0.py",
                "source_capture_ids": [1],
                "record_types": ["article"],
                "required_fields": ["source_url", "title", "body"],
                "primary_content_fields": ["body"],
            },
            {
                "url": "https://example.com/list",
                "page_type": "listing",
                "page_role": "listing",
                "crawler": "0.py",
                "source_capture_ids": [2],
                "record_types": ["listing"],
                "required_fields": [
                    "source_url",
                    "title",
                    "detail_urls",
                    "is_terminal",
                ],
                "discovery_links": [
                    {
                        "field": "detail_urls",
                        "target_crawler": "0.py",
                        "target_page_type": "article-detail",
                        "min_urls": 1,
                    }
                ],
                "pagination": {"terminal_field": "is_terminal"},
            },
        ],
        knowledge={"no_candidate_reason": "test fixture produced no reusable cross-site lesson"},
    )


_TARGET_SUBJECT = "非公開の主題"
_TARGET_ENTRY = f"https://example.com/tags/{_TARGET_SUBJECT}/novels"


def _target_live_check(url: str = _TARGET_ENTRY) -> LiveCheck:
    return LiveCheck.model_validate(
        {
            "url": url,
            "page_type": "novel-listing",
            "page_role": "listing",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["novel"],
            "required_fields": [
                "source_url",
                "title",
                "inline_novels",
                "is_terminal",
            ],
            "inline_entity_fields": ["inline_novels"],
            "pagination": {"terminal_field": "is_terminal"},
        }
    )


def _structural_target_router(url: str) -> str:
    parsed = urlsplit(url)
    segments = [unquote(item) for item in parsed.path.split("/") if item]
    if (
        parsed.hostname == "example.com"
        and len(segments) == 3
        and segments[0] == "tags"
        and segments[2] == "novels"
    ):
        return "0.py"
    return ""


def _seed_target_context(db) -> None:
    from webarchiver.db.models import ApexDomain

    db.add(
        ApexDomain(
            apex_hostname="example.com",
            notes_json={
                "site_ai_entry_urls": [_TARGET_ENTRY],
                "site_ai_subject_term": _TARGET_SUBJECT,
            },
        )
    )
    db.commit()


@pytest.fixture()
def proof_db(tmp_path, monkeypatch):
    from webarchiver.db.enums import ScriptStatus
    from webarchiver.db.models import CrawlerScript
    from webarchiver.db.session import Base, build_session_factory
    from webarchiver.settings import get_settings

    monkeypatch.setenv(
        "WEBARCHIVER_LOCAL_ARTIFACT_ROOT",
        str(tmp_path / "artifacts"),
    )
    get_settings.cache_clear()
    engine, factory = build_session_factory(
        f"sqlite+pysqlite:///{tmp_path}/draft-live-proof.sqlite3"
    )
    Base.metadata.create_all(engine)
    db = factory()
    db.add(
        CrawlerScript(
            id=0,
            script_path="draft.py",
            status=ScriptStatus.ACTIVE,
            is_active=True,
        )
    )
    db.commit()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()
        get_settings.cache_clear()


def _store_platform_capture(db, url: str, *, with_flow_record: bool = False):
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.capture.base import CaptureResult
    from webarchiver.script_runtime.context import ScriptContext

    html = "<html><body><article><h1>Title</h1><p>Body</p></article></body></html>"
    class RecordCrawler(BaselineCrawlerScript):
        codec_records = True

        def site_ai_record_view(self, **_kwargs):
            return {
                "record_type": "article",
                "source_url": url,
                "title": "Title",
                "body": "Body",
                "detail_urls": ["https://example.com/items/2"],
                "inline_novels": [{"id": "novel-1", "title": "Novel"}],
                "is_terminal": True,
            }

    crawler = RecordCrawler() if with_flow_record else BaselineCrawlerScript()
    recorded = crawler.store_capture(
        ScriptContext(db=db, script_id=0),
        url,
        CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="text/html; charset=utf-8",
            html=html,
            raw_bytes=html.encode("utf-8"),
        ),
    )
    if not with_flow_record:
        recorded.result["record_view"] = {
            "record_type": "article",
            "source_url": url,
            "title": "Title",
            "body": "Body",
        }
    return recorded


def _execute_test_draft_module(
    db,
    *,
    tmp_path,
    monkeypatch,
    capture_url,
):
    router_path = tmp_path / "router.py"
    crawler_path = tmp_path / "0.py"
    router_path.write_text("# test router\n", encoding="utf-8")
    crawler_path.write_text("# test crawler\n", encoding="utf-8")
    router = SimpleNamespace(route_url=lambda _url: "0.py")
    crawler = SimpleNamespace(capture_url=capture_url, __file__=str(crawler_path))

    monkeypatch.setattr(
        "webarchiver.site_ai.agent_draft_validation.validate_generated_code_capabilities",
        lambda _path: [],
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.loader.load_script_module",
        lambda path: router if Path(path).name == "router.py" else crawler,
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.loader.get_script_root",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        draft_live_gate,
        "load_template_contract",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(
        draft_live_gate,
        "resolve_pool_proxy_url",
        lambda _db: None,
    )
    audit = MagicMock()
    monkeypatch.setattr(draft_live_gate, "_audit_capture_and_records", audit)
    check = _artifacts().live_checks[0]
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)

    draft_live_gate._execute_draft_check(
        db,
        draft_root=tmp_path,
        check=check,
        apex_hostname="example.com",
        result=result,
    )
    return result, audit


def _proof_runtime(db, tmp_path):
    from webarchiver.script_runtime.binding import ScriptRuntime

    return ScriptRuntime(
        db=db,
        script_id=0,
        script_path=str(tmp_path / "0.py"),
        scripts_root=tmp_path,
        route_resolver=object(),
        discovery_enabled=False,
        defer_commit=True,
    )


def _install_target_draft_modules(
    *,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route_url,
    capture_url,
):
    router_path = tmp_path / "router.py"
    crawler_path = tmp_path / "0.py"
    router_path.write_text("# target-routing integration router\n", encoding="utf-8")
    crawler_path.write_text("# target-routing integration crawler\n", encoding="utf-8")
    router = SimpleNamespace(route_url=route_url)
    crawler = SimpleNamespace(capture_url=capture_url, __file__=str(crawler_path))
    monkeypatch.setattr(
        "webarchiver.site_ai.agent_draft_validation.validate_generated_code_capabilities",
        lambda _path: [],
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.loader.load_script_module",
        lambda path: router if Path(path).name == "router.py" else crawler,
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.loader.get_script_root",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        draft_live_gate,
        "load_template_contract",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(
        draft_live_gate,
        "resolve_pool_proxy_url",
        lambda _db: None,
    )
    audit = MagicMock()
    monkeypatch.setattr(draft_live_gate, "_audit_capture_and_records", audit)
    return audit


def test_draft_live_gate_accepts_code_owned_subject_as_structural_segment(
    proof_db,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_target_context(proof_db)
    audit = _install_target_draft_modules(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        route_url=_structural_target_router,
        capture_url=lambda **kwargs: _store_platform_capture(
            proof_db,
            str(kwargs["url"]),
            with_flow_record=True,
        ),
    )

    report = run_draft_live_gate(
        proof_db,
        draft_root=tmp_path,
        checks=[_target_live_check()],
        apex_hostname="example.com",
    )

    assert report["passed"] is True
    assert report["checks"][0]["passed"] is True
    audit.assert_called_once()


@pytest.mark.parametrize(
    ("case", "check_url", "expected_category"),
    [
        ("literal", _TARGET_ENTRY, "subject_path_not_generalized"),
        (
            "near_miss",
            "https://example.com/tags/誤った主題/novels",
            "live_check_subject_near_miss",
        ),
    ],
)
def test_draft_live_gate_rejects_target_specific_routing_without_echoing_target(
    proof_db,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    check_url: str,
    expected_category: str,
) -> None:
    _seed_target_context(proof_db)

    def literal_router(url: str) -> str:
        parsed = urlsplit(url)
        segments = [unquote(item) for item in parsed.path.split("/") if item]
        if (
            parsed.hostname == "example.com"
            and segments == ["tags", _TARGET_SUBJECT, "novels"]
        ):
            return "0.py"
        return ""

    capture_called = False

    def forbidden_capture(**_kwargs):
        nonlocal capture_called
        capture_called = True
        raise AssertionError("target-routing failure reached the crawler")

    _install_target_draft_modules(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        route_url=(literal_router if case == "literal" else _structural_target_router),
        capture_url=forbidden_capture,
    )

    report = run_draft_live_gate(
        proof_db,
        draft_root=tmp_path,
        checks=[_target_live_check(check_url)],
        apex_hostname="example.com",
    )

    assert report["passed"] is False
    assert report["checks"][0]["url"] == "[target-redacted]"
    assert any(expected_category in issue for issue in report["issues"])
    assert capture_called is False
    serialized = repr(report)
    for secret in (
        _TARGET_SUBJECT,
        quote(_TARGET_SUBJECT, safe=""),
        "誤った主題",
        quote("誤った主題", safe=""),
        "example.com",
    ):
        assert secret not in serialized


def test_code_owned_route_rejects_query_detail_path_only_router_without_echo() -> None:
    identity_url = (
        "https://example.com/show.php?private_identity_key=987654"
        "&utm_source=private-marker"
    )
    check = _artifacts().live_checks[0].model_copy(update={"url": identity_url})
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)

    accepted = draft_live_gate._audit_code_owned_route(
        None,
        check=check,
        apex_hostname="example.com",
        result=result,
        resolver=SimpleNamespace(
            authored_route_url=lambda url: (
                "0.py" if urlsplit(url).path == "/show.php" else ""
            )
        ),
    )

    assert accepted is False
    assert result.url == "[target-redacted]"
    assert result.issues == [
        "target routing contract failed: required_query_key_not_enforced (1)"
    ]
    encoded = repr(result)
    for secret in (
        "example.com",
        "private_identity_key",
        "987654",
        "utm_source",
        "private-marker",
    ):
        assert secret not in encoded


def test_code_owned_route_accepts_generalized_query_detail_identity_key() -> None:
    identity_url = "https://example.com/show.php?id=123&utm_source=tracking"
    check = _artifacts().live_checks[0].model_copy(update={"url": identity_url})
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)

    def keyed_router(url: str) -> str:
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        return (
            "0.py"
            if parsed.path == "/show.php" and query.get("id")
            else ""
        )

    accepted = draft_live_gate._audit_code_owned_route(
        None,
        check=check,
        apex_hostname="example.com",
        result=result,
        resolver=SimpleNamespace(authored_route_url=keyed_router),
    )

    assert accepted is True
    assert result.issues == []


def test_code_owned_route_does_not_treat_listing_query_as_identity() -> None:
    listing_url = "https://example.com/items?page=2"
    check = _target_live_check(listing_url)
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)

    accepted = draft_live_gate._audit_code_owned_route(
        None,
        check=check,
        apex_hostname="example.com",
        result=result,
        resolver=SimpleNamespace(
            authored_route_url=lambda url: (
                "0.py" if urlsplit(url).path == "/items" else ""
            )
        ),
    )

    assert accepted is True
    assert result.issues == []


def test_run_draft_live_gate_aggregates_executor_issues(tmp_path) -> None:
    def executor(db, *, draft_root, check, apex_hostname, result) -> None:
        if check.page_role == "detail":
            result.record_count = 1
            result.capture_id = 10
        else:
            result.issues.append("records=0 < min_records=1")

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        execute_check=executor,
    )

    assert report["passed"] is False
    assert report["status"] == "failed"
    assert len(report["checks"]) == 2
    passed_by_url = {row["url"]: row["passed"] for row in report["checks"]}
    assert passed_by_url["https://example.com/items/1"] is True
    assert passed_by_url["https://example.com/list"] is False
    assert any("records=0" in issue for issue in report["issues"])


def test_run_draft_live_gate_passes_when_every_check_passes(tmp_path) -> None:
    def executor(db, *, draft_root, check, apex_hostname, result) -> None:
        result.record_count = 2
        result.capture_id = 11
        result.capture_finished_at = unix_seconds(datetime.now(UTC))

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        execute_check=executor,
    )

    assert report["passed"] is True
    assert report["issues"] == []


def test_run_draft_live_gate_executor_exception_is_a_structured_issue(
    tmp_path,
) -> None:
    def executor(db, **_kwargs) -> None:
        raise RuntimeError("http://user:secret@127.0.0.1:10808 failed")

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        execute_check=executor,
    )

    assert report["passed"] is False
    assert all(
        "live gate execution error: RuntimeError" in str(issue)
        for issue in report["issues"]
    )
    assert "secret" not in repr(report)
    assert "10808" not in repr(report)


def test_run_draft_live_gate_pydantic_error_exposes_location_not_input(
    tmp_path,
) -> None:
    from pydantic import BaseModel, ValidationError

    class Payload(BaseModel):
        semantic_policy: str

    def executor(db, **_kwargs) -> None:
        try:
            Payload.model_validate({"private": "http://user:secret@127.0.0.1:10808"})
        except ValidationError as exc:
            raise exc

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        execute_check=executor,
    )

    encoded = repr(report)
    assert "ValidationError: semantic_policy: Field required" in encoded
    assert "private" not in encoded
    assert "secret" not in encoded
    assert "10808" not in encoded


def test_run_draft_live_gate_assertion_error_exposes_repair_safe_structure(
    tmp_path,
) -> None:
    from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError

    def executor(db, **_kwargs) -> None:
        raise SiteAiAssertionError(
            "private response value must not be returned",
            failure_kind="record_assert_fail",
            evidence={
                "status": "extract_incomplete",
                "record_type": "listing_record",
                "missing_fields": ["detail_urls", "total_count"],
                "actual_chars": 0,
                "min_chars": 12,
                "drift_total": 1,
                "drift": [
                    {
                        "field": "items.title",
                        "kind": "json",
                        "reason": "json_path_changed",
                        "observed": "private response value",
                        "expected": "another private value",
                    }
                ],
            },
        )

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        execute_check=executor,
    )

    encoded = repr(report)
    assert "failure_kind=record_assert_fail" in encoded
    assert "status=extract_incomplete" in encoded
    assert "record_type=listing_record" in encoded
    assert "missing_fields=detail_urls,total_count" in encoded
    assert "actual_chars=0" in encoded
    assert "min_chars=12" in encoded
    assert "drift_total=1" in encoded
    assert "drift[0]=json/json_path_changed:items.title" in encoded
    assert "private response value" not in encoded
    assert "another private value" not in encoded


def test_run_draft_live_gate_assertion_error_redacts_malicious_evidence(
    tmp_path,
) -> None:
    from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError

    def executor(db, **_kwargs) -> None:
        raise SiteAiAssertionError(
            "token=message-secret",
            failure_kind="https://evil.invalid/failure?token=failure-secret",
            evidence={
                "url": "https://evil.invalid/private?token=url-secret",
                "storage_path": "/root/private/path-secret",
                "endpoint": "http://127.0.0.1:10808/private",
                "artifact_id": 987654321,
                "status": "token=status-secret",
                "record_type": "/root/type-secret",
                "missing_fields": [
                    "safe_field",
                    "https://evil.invalid/field-secret",
                    "/root/field-path-secret",
                ],
                "drift": [
                    {
                        "field": "safe.path",
                        "kind": "json",
                        "reason": "json_path_changed",
                        "observed": "token=observed-secret",
                        "expected": "https://evil.invalid/expected-secret",
                    },
                    {
                        "field": "https://evil.invalid/drift-secret",
                        "kind": "json",
                        "reason": "json_path_changed",
                    },
                ],
            },
        )

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        execute_check=executor,
    )

    encoded = repr(report)
    assert "live gate execution error: SiteAiAssertionError" in encoded
    assert "missing_fields=safe_field" in encoded
    assert "drift[0]=json/json_path_changed:safe.path" in encoded
    for secret in (
        "message-secret",
        "failure-secret",
        "url-secret",
        "path-secret",
        "10808",
        "987654321",
        "status-secret",
        "type-secret",
        "field-secret",
        "observed-secret",
        "expected-secret",
        "drift-secret",
    ):
        assert secret not in encoded


def test_run_draft_live_gate_retries_rate_limit_deferred(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from webarchiver.capture.politeness import RateLimitDeferred

    sleeps: list[float] = []
    monkeypatch.setattr(draft_live_gate.time, "sleep", sleeps.append)
    calls = {"n": 0}

    def executor(db, **_kwargs) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RateLimitDeferred(
                SimpleNamespace(apex_id=1, retry_after_seconds=0.05, cost=10),
                0,
            )
        # success on retry

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        urls=["https://example.com/items/1"],
        execute_check=executor,
    )

    assert report["passed"] is True
    assert report["issues"] == []
    assert calls["n"] == 2
    assert sleeps == [0.05]


def test_run_draft_live_gate_rate_limit_exhaustion_is_structured_issue(
    tmp_path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from webarchiver.capture.politeness import RateLimitDeferred

    monkeypatch.setattr(draft_live_gate.time, "sleep", lambda _s: None)

    def executor(db, **_kwargs) -> None:
        raise RateLimitDeferred(
            SimpleNamespace(apex_id=1, retry_after_seconds=0.01, cost=10),
            0,
        )

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        urls=["https://example.com/items/1"],
        execute_check=executor,
    )

    assert report["passed"] is False
    assert any("RateLimitDeferred" in str(issue) for issue in report["issues"])


def test_run_draft_live_gate_url_subset_and_unknown_url(tmp_path) -> None:
    calls: list[str] = []

    def executor(db, *, check, **_kwargs) -> None:
        calls.append(check.url)

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        urls=["https://example.com/list"],
        execute_check=executor,
    )
    assert calls == ["https://example.com/list"]
    assert report["passed"] is True

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        urls=["https://example.com/other"],
        execute_check=executor,
    )
    assert report["passed"] is False
    assert "not a declared live check" in report["issues"][0]


def test_run_draft_live_gate_accepts_bare_checks(tmp_path) -> None:
    check = LiveCheck.model_validate(
        {
            "url": "https://example.com/items/9",
            "page_type": "article-detail",
            "page_role": "detail",
            "crawler": "0.py",
            "source_capture_ids": [9],
            "record_types": ["article"],
            "required_fields": ["source_url", "body"],
            "primary_content_fields": ["body"],
        }
    )

    def executor(db, *, check, result, **_kwargs) -> None:
        result.record_count = 1

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        checks=[check],
        apex_hostname="example.com",
        execute_check=executor,
    )
    assert report["passed"] is True
    assert report["checks"][0]["url"] == "https://example.com/items/9"


def test_run_draft_live_gate_requires_checks(tmp_path) -> None:
    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        checks=[],
        apex_hostname="example.com",
        execute_check=lambda *a, **k: None,
    )
    assert report["passed"] is False
    assert "no declared live checks" in report["issues"][0]


def test_run_draft_live_gate_rejects_declared_checks_over_budget(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(draft_live_gate.MAX_CHECKS_ENV, "1")
    calls: list[bool] = []
    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        execute_check=lambda *_args, **_kwargs: calls.append(True),
    )

    assert report["passed"] is False
    assert calls == []
    assert "check count exceeds budget" in report["issues"][0]
    assert report["budget"]["max_checks"] == 1


def test_run_draft_live_gate_enforces_capture_fetch_slice(
    tmp_path,
    monkeypatch,
) -> None:
    from webarchiver.capture.budget import charge_active_fetch

    monkeypatch.setenv(draft_live_gate.MAX_FETCHES_PER_CHECK_ENV, "1")

    def executor(_db, **_kwargs) -> None:
        charge_active_fetch()
        charge_active_fetch()

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        urls=["https://example.com/items/1"],
        execute_check=executor,
    )

    assert report["passed"] is False
    assert "fetch budget spent (1)" in report["issues"][0]
    assert report["checks"][0]["budget"]["fetches"] == 1
    assert report["checks"][0]["budget"]["exhausted"] is True


def test_run_draft_live_gate_interrupts_non_cooperative_executor(
    tmp_path,
    monkeypatch,
) -> None:
    if not hasattr(draft_live_gate.signal, "setitimer"):
        pytest.skip("hard wall timer unavailable")
    monkeypatch.setenv(draft_live_gate.CHECK_TIMEOUT_SECONDS_ENV, "0.02")
    monkeypatch.setenv(draft_live_gate.TOTAL_TIMEOUT_SECONDS_ENV, "0.1")

    def executor(_db, **_kwargs) -> None:
        while True:
            pass

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        artifacts=_artifacts(),
        apex_hostname="example.com",
        urls=["https://example.com/items/1"],
        execute_check=executor,
    )

    assert report["passed"] is False
    assert "wall_clock_timeout" in report["issues"][0]
    assert report["checks"][0]["budget"]["hard_wall_supported"] is True
    assert report["budget"]["elapsed_seconds"] < 0.5


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://169.254.169.254/latest/meta-data/", "non_public_target"),
        ("https://user:secret@8.8.8.8/path", "invalid_url"),
    ],
)
def test_draft_live_gate_blocks_unsafe_check_before_executor_and_redacts_url(
    tmp_path,
    url,
    reason,
) -> None:
    check = LiveCheck.model_validate(
        {
            "url": url,
            "page_type": "article-detail",
            "page_role": "detail",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["article"],
            "required_fields": ["source_url", "body"],
            "primary_content_fields": ["body"],
        }
    )

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        checks=[check],
        apex_hostname="example.com",
        execute_check=lambda *_args, **_kwargs: pytest.fail(
            "unsafe check reached executor"
        ),
    )

    assert report["passed"] is False
    assert report["checks"][0]["url"] == "[blocked]"
    assert f"network target blocked: {reason}" in report["issues"][0]
    serialized = repr(report)
    assert "169.254.169.254" not in serialized
    assert "secret" not in serialized


def test_draft_live_gate_blocks_check_resolving_to_private_address(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("10.0.0.9"),),
    )
    check = LiveCheck.model_validate(
        {
            "url": "https://internal-looking.example/items/1",
            "page_type": "article-detail",
            "page_role": "detail",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["article"],
            "required_fields": ["source_url", "body"],
            "primary_content_fields": ["body"],
        }
    )

    report = run_draft_live_gate(
        None,
        draft_root=tmp_path,
        checks=[check],
        apex_hostname="example.com",
        execute_check=lambda *_args, **_kwargs: pytest.fail(
            "private DNS check reached executor"
        ),
    )

    assert report["passed"] is False
    assert report["checks"][0]["url"] == "[blocked]"
    assert "network target blocked: non_public_target" in report["issues"][0]


def test_execute_draft_check_rejects_router_capabilities_before_import(
    tmp_path,
) -> None:
    (tmp_path / "router.py").write_text(
        "import os\ndef route_url(url):\n    return '0.py'\n",
        encoding="utf-8",
    )
    check = LiveCheck.model_validate(
        {
            "url": "https://example.com/items/1",
            "page_type": "article",
            "page_role": "detail",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["article"],
            "required_fields": ["source_url", "body"],
            "primary_content_fields": ["body"],
        }
    )
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)

    draft_live_gate._execute_draft_check(
        None,
        draft_root=tmp_path,
        check=check,
        apex_hostname="example.com",
        result=result,
    )

    assert any("import os is not allowed" in issue for issue in result.issues)


def test_execute_draft_check_rejects_authored_dict_for_fresh_stored_capture(
    proof_db,
    tmp_path,
    monkeypatch,
) -> None:
    url = "https://example.com/items/1"
    stored = _store_platform_capture(proof_db, url)
    proof_db.commit()
    from webarchiver.capture.persistence import capture_is_persisted

    assert capture_is_persisted(
        proof_db,
        capture_kind=stored.kind,
        capture_id=stored.id,
        expected_url=url,
    )

    result, audit = _execute_test_draft_module(
        proof_db,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        capture_url=lambda **_kwargs: {
            "capture_kind": stored.kind,
            "capture_id": stored.id,
            "record_view": dict(stored.result["record_view"]),
        },
    )

    assert any("no runtime-recorded capture" in issue for issue in result.issues)
    audit.assert_not_called()


def test_execute_draft_check_collects_private_record_for_audit_only(
    proof_db,
    tmp_path,
    monkeypatch,
) -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.capture.base import CaptureResult
    from webarchiver.script_runtime.context import ScriptContext

    url = "https://example.com/items/1"
    expected_record = {
        "record_type": "article",
        "source_url": url,
        "title": "Title",
        "body": "Body",
    }
    recorded_results = []

    class RecordCrawler(BaselineCrawlerScript):
        codec_records = True

        def site_ai_record_view(self, **_kwargs):
            return dict(expected_record)

    def capture_url(**_kwargs):
        html = "<html><body><h1>Title</h1><p>Body</p></body></html>"
        recorded = RecordCrawler().store_capture(
            ScriptContext(db=proof_db, script_id=0),
            url,
            CaptureResult(
                request_url=url,
                final_url=url,
                status_code=200,
                content_type="text/html; charset=utf-8",
                html=html,
                raw_bytes=html.encode("utf-8"),
            ),
        )
        recorded_results.append(recorded)
        return recorded.result

    result, audit = _execute_test_draft_module(
        proof_db,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        capture_url=capture_url,
    )

    assert result.issues == []
    audit.assert_called_once()
    assert audit.call_args.kwargs["records"] == [expected_record]
    assert "record_view" not in recorded_results[0].result
    assert "saved_records" not in recorded_results[0].result


def test_runtime_capture_rejects_forged_receipt_without_uow_ledger(
    proof_db,
    tmp_path,
) -> None:
    from webarchiver.script_runtime.binding import (
        PLATFORM_STORE_RECEIPT,
        RecordedCapture,
    )

    url = "https://example.com/items/1"
    stored = _store_platform_capture(proof_db, url)
    proof_db.commit()
    runtime = _proof_runtime(proof_db, tmp_path)
    runtime.record_stored_artifact_id(int(stored.result["artifact_id"]))
    runtime.record_capture(
        RecordedCapture(
            kind=stored.kind,
            id=stored.id,
            persistence_receipt=PLATFORM_STORE_RECEIPT,
            result=dict(stored.result),
        )
    )
    result = DraftLiveCheckResult(url=url, crawler="0.py")

    outcome = draft_live_gate._verified_runtime_capture_outcome(
        proof_db,
        runtime=runtime,
        expected_url=url,
        stored_artifact_ids=runtime.stored_artifact_ids_since(0),
        result=result,
    )

    assert outcome is None
    assert result.issues == [
        "crawler runtime capture has no matching platform store ledger entry"
    ]


def test_runtime_capture_accepts_real_platform_store_proof(
    proof_db,
    tmp_path,
) -> None:
    from webarchiver.script_runtime.binding import bind_runtime

    url = "https://example.com/items/1"
    runtime = _proof_runtime(proof_db, tmp_path)
    artifact_checkpoint = runtime.stored_artifact_checkpoint()
    with bind_runtime(runtime):
        stored = _store_platform_capture(proof_db, url)
    stored_artifact_ids = runtime.stored_artifact_ids_since(artifact_checkpoint)
    result = DraftLiveCheckResult(url=url, crawler="0.py")

    outcome = draft_live_gate._verified_runtime_capture_outcome(
        proof_db,
        runtime=runtime,
        expected_url=url,
        stored_artifact_ids=stored_artifact_ids,
        result=result,
    )

    assert result.issues == []
    assert outcome == (stored.kind, stored.id, dict(stored.result))
    assert [
        receipt.capture.key
        for receipt in runtime.persistence_uow.pending_platform_stores
    ] == [(stored.kind, stored.id)]
    assert stored_artifact_ids == (int(stored.result["artifact_id"]),)


def test_runtime_capture_rejects_response_artifact_missing_from_current_trace(
    proof_db,
    tmp_path,
) -> None:
    url = "https://example.com/items/1"
    stored = _store_platform_capture(proof_db, url)
    proof_db.commit()
    runtime = _proof_runtime(proof_db, tmp_path)
    runtime.record_platform_store(stored)
    result = DraftLiveCheckResult(url=url, crawler="0.py")

    outcome = draft_live_gate._verified_runtime_capture_outcome(
        proof_db,
        runtime=runtime,
        expected_url=url,
        stored_artifact_ids=(),
        result=result,
    )

    assert outcome is None
    assert result.issues == [
        "crawler response artifact was not stored by this live check execution"
    ]


class _Record(dict):
    pass


def test_audit_media_integrity_rejects_url_only_records() -> None:
    check = LiveCheck.model_validate(
        {
            "url": "https://example.com/items/1",
            "page_type": "artwork",
            "page_role": "detail",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["artwork"],
            "required_fields": ["source_url", "image_url"],
            "primary_content_fields": ["image_url"],
            "expect_media": True,
            "media_fields": ["image_url"],
        }
    )
    media = draft_live_gate._audit_media_integrity(
        None,
        records=[
            {
                "source_url": "https://example.com/items/1",
                "image_url": "https://cdn.example.com/a.jpg",
            }
        ],
        check=check,
        stored_artifact_ids=(),
    )
    assert media["passed"] is False
    assert any(
        item["code"] == "media_artifact_ref_missing_or_ambiguous"
        for item in media["issues"]
    )


def test_audit_capture_overwrites_authored_provenance_before_validation(
    monkeypatch,
) -> None:
    from webarchiver.db.enums import CaptureStatus

    finished_at = datetime(2026, 7, 25, 4, 5, 6, 789000, tzinfo=UTC)
    capture = SimpleNamespace(
        id=17,
        is_deleted=False,
        final_url="https://example.com/items/1?canonical=1",
        finished_at=finished_at,
        started_at=finished_at,
        status=CaptureStatus.COMPLETED,
        http_status=200,
        artifact_id=71,
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = capture
    projected_records: list[dict[str, object]] = []

    def project(record, _contract):
        projected_records.append(dict(record))
        return dict(record)

    monkeypatch.setattr(
        "webarchiver.site_ai.runtime_assertions.project_record_view",
        project,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.runtime_assertions.assert_record_view",
        lambda _record, _contract: None,
    )
    check = SimpleNamespace(
        url="https://example.com/items/1",
        min_records=1,
        required_fields=("source_url", "title"),
        primary_content_fields=(),
        record_types=("article",),
        expect_media=False,
    )
    result = DraftLiveCheckResult(url=check.url, crawler="0.py")

    draft_live_gate._audit_capture_and_records(
        db,
        check=check,
        contract=object(),
        capture_kind="get",
        capture_id=17,
        payload={
            "record_view": {
                "source_url": "https://attacker.invalid/forged",
                "title": "Title",
                "crawl_time": "1900-01-01T00:00:00Z",
                "source_capture_id": 999,
            }
        },
        started_at=finished_at,
        stored_artifact_ids=(),
        result=result,
    )

    assert result.issues == []
    assert result.capture_finished_at == unix_seconds(finished_at)
    assert projected_records == [
        {
            "source_url": capture.final_url,
            "title": "Title",
            "crawl_time": result.capture_finished_at,
            "source_capture_id": 17,
        }
    ]


def test_audit_media_integrity_rejects_old_reference_not_stored_this_check() -> None:
    check = SimpleNamespace(media_fields=("image",))

    media = draft_live_gate._audit_media_integrity(
        None,
        records=[
            {
                "image": "https://cdn.example.com/old.png",
                "artifact_refs": {"image_0": {"artifact_id": 9}},
            }
        ],
        check=check,
        stored_artifact_ids=(),
    )

    assert media["passed"] is False
    assert any(
        item["code"] == "media_artifact_not_from_current_run"
        for item in media["issues"]
    )


def test_audit_media_integrity_accepts_existing_id_returned_this_check(
    monkeypatch,
) -> None:
    artifact = SimpleNamespace(
        id=9,
        is_deleted=False,
        storage_path="artifacts/09/media.bin",
        size_bytes=8,
    )
    db = MagicMock()
    db.get.return_value = artifact
    db.query.return_value.filter.return_value.one_or_none.return_value = artifact
    storage = SimpleNamespace(
        get_bytes_prefix=lambda _path, _max_bytes: b"\x89PNG\r\n\x1a\n"
    )
    monkeypatch.setattr(
        "webarchiver.storage.factory.build_artifact_storage",
        lambda: storage,
    )
    check = SimpleNamespace(media_fields=("image",))

    media = draft_live_gate._audit_media_integrity(
        db,
        records=[{"image": {"artifact_id": 9}}],
        check=check,
        stored_artifact_ids=(9,),
    )

    assert media["passed"] is True
    assert media["issues"] == []
    assert media["counts"]["checked_items"] == 1
    assert "records" not in media


def test_draft_route_resolver_rejects_undeclared_numbered_crawler(
    tmp_path,
    monkeypatch,
) -> None:
    (tmp_path / "router.py").write_text(
        "def route_url(url):\n    return '1.py'\n",
        encoding="utf-8",
    )
    (tmp_path / "0.py").write_text("# declared\n", encoding="utf-8")
    (tmp_path / "1.py").write_text("# undeclared\n", encoding="utf-8")
    monkeypatch.setattr(
        "webarchiver.site_ai.agent_draft_validation.validate_generated_code_capabilities",
        lambda _path: [],
    )
    resolver = draft_live_gate._DraftRouteResolver(
        tmp_path,
        crawlers=("0.py", "not-numbered.py"),
    )

    with pytest.raises(RuntimeError, match="undeclared crawler"):
        resolver.resolve(None, "https://example.com/items/1")


def test_submission_trace_restores_with_url_pool_savepoint() -> None:
    pool = draft_live_gate._TracingUrlOperationPool()
    first = "https://example.com/items/1"
    second = "https://example.com/items/2"
    pool.stage(first)
    checkpoint = pool.checkpoint()
    pool.stage(second)

    pool.restore(checkpoint)

    assert pool.accepted_canonical_urls == [first]


def test_submission_trace_contains_only_gateway_accepted_canonical_urls(
    proof_db,
    tmp_path,
) -> None:
    from webarchiver.script_runtime.binding import ScriptRuntime
    from webarchiver.script_runtime.contracts import UrlDecision
    from webarchiver.script_runtime.gateway import RoutedUrlGateway
    from webarchiver.script_runtime.routing import RoutedScript

    alias = "https://example.com/items/alias"
    canonical = "https://example.com/items/canonical"
    rejected = "https://example.com/items/rejected"

    def receive(url: str, **_kwargs):
        if url == rejected:
            return UrlDecision.reject(url, reason="not_selected")
        return UrlDecision.accept(canonical)

    module = SimpleNamespace(receive_url=receive)
    resolver = SimpleNamespace(
        resolve=lambda _db, _url: RoutedScript(
            route_script_id=0,
            script_id=0,
            script_path=tmp_path / "0.py",
            module=module,
        )
    )
    pool = draft_live_gate._TracingUrlOperationPool()
    runtime = ScriptRuntime(
        db=proof_db,
        script_id=0,
        script_path=str(tmp_path / "0.py"),
        scripts_root=tmp_path,
        route_resolver=resolver,
        url_pool=pool,
        discovery_enabled=False,
        defer_commit=True,
    )
    gateway = RoutedUrlGateway(runtime)

    accepted_result = gateway.submit(alias)
    rejected_result = gateway.submit(rejected)

    assert accepted_result.accepted is True
    assert rejected_result.accepted is False
    assert pool.accepted_canonical_urls == [canonical]
    assert alias not in pool.accepted_canonical_urls
    assert rejected not in pool.accepted_canonical_urls


def _flow_context(tmp_path, checks, resolver):
    return draft_live_gate._DraftBatchContext(
        root=tmp_path,
        checks=tuple(checks),
        resolver=resolver,
        apex_hostname="example.com",
    )


def _successful_follow(
    crawler: str = "0.py",
    *,
    records=(),
    accepted_canonical_urls=(),
):
    result = DraftLiveCheckResult(url="[follow]", crawler=crawler)
    return draft_live_gate._PrivateCaptureEvidence(
        [dict(record) for record in records],
        tuple(accepted_canonical_urls),
        result,
    )


def _failed_follow(*issues: str, crawler: str = "0.py"):
    result = DraftLiveCheckResult(url="[follow]", crawler=crawler)
    result.issues.extend(issues)
    return draft_live_gate._PrivateCaptureEvidence([], (), result)


def test_listing_discovery_requires_accepted_route_and_follows_detail_once(
    tmp_path,
    monkeypatch,
) -> None:
    detail, listing = _artifacts().live_checks
    discovered = "https://example.com/items/77"
    resolver = SimpleNamespace(
        resolve=lambda _db, _url: SimpleNamespace(script_path=tmp_path / "0.py")
    )
    follows: list[str] = []

    def follow(_db, *, url, **_kwargs):
        follows.append(url)
        return _successful_follow()

    monkeypatch.setattr(draft_live_gate, "_follow_capture", follow)
    result = DraftLiveCheckResult(url=listing.url, crawler=listing.crawler)
    evidence = draft_live_gate._PrivateCaptureEvidence(
        records=[
            {
                "source_url": listing.url,
                "title": "Listing",
                "detail_urls": [discovered],
                "is_terminal": True,
            }
        ],
        accepted_canonical_urls=(discovered,),
        result=result,
    )

    draft_live_gate._audit_listing_flow(
        None,
        check=listing,
        evidence=evidence,
        context=_flow_context(tmp_path, (detail, listing), resolver),
        result=result,
    )

    assert result.issues == []
    assert result.flow == {
        "discovery_url_count": 1,
        "inline_entity_count": 0,
        "detail_follow_count": 1,
        "next_follow_count": 0,
    }
    assert follows == [discovered]
    assert discovered not in repr(result.flow)


def test_listing_detail_follow_failure_reports_safe_repair_context(
    tmp_path,
    monkeypatch,
) -> None:
    detail, listing = _artifacts().live_checks
    discovered = "https://example.com/items/private-detail"
    resolver = SimpleNamespace(
        resolve=lambda _db, _url: SimpleNamespace(script_path=tmp_path / "0.py")
    )
    secret_issue = (
        "record_view validation error: RuntimeError: "
        "http://user:secret@127.0.0.1:10808/private capture_id=991337 "
        "artifact_id=881337 /root/private/crawler.py"
    )
    monkeypatch.setattr(
        draft_live_gate,
        "_follow_capture",
        lambda *_args, **_kwargs: _failed_follow(
            "required field missing on a record: body",
            "media_artifact_missing field=image_url",
            secret_issue,
        ),
    )
    result = DraftLiveCheckResult(url=listing.url, crawler=listing.crawler)

    draft_live_gate._audit_listing_flow(
        None,
        check=listing,
        evidence=draft_live_gate._PrivateCaptureEvidence(
            records=[{"detail_urls": [discovered], "is_terminal": True}],
            accepted_canonical_urls=(discovered,),
            result=result,
        ),
        context=_flow_context(tmp_path, (detail, listing), resolver),
        result=result,
    )

    assert result.issues == ["flow_detail_follow_failed field=detail_urls"]
    assert result.flow["detail_follow_count"] == 0
    assert result.flow["next_follow_count"] == 0
    assert result.flow["follow_failures"] == [
        {
            "kind": "detail",
            "target_crawler": "0.py",
            "target_page_type": "article-detail",
            "issues": [
                {"code": "required_field_missing", "field": "body"},
                {"code": "media_artifact_missing", "field": "image_url"},
                {"code": "record_view_validation_failed"},
            ],
        }
    ]
    encoded = repr(result.flow)
    for private_value in (
        discovered,
        "secret",
        "10808",
        "991337",
        "881337",
        "/root/private",
    ):
        assert private_value not in encoded


def test_listing_discovery_rejects_unsubmitted_url_without_following(
    tmp_path,
    monkeypatch,
) -> None:
    detail, listing = _artifacts().live_checks
    discovered = "https://example.com/items/private-path"
    resolver = SimpleNamespace(
        resolve=lambda _db, _url: SimpleNamespace(script_path=tmp_path / "0.py")
    )
    monkeypatch.setattr(
        draft_live_gate,
        "_follow_capture",
        lambda *_args, **_kwargs: pytest.fail("unsubmitted URL was followed"),
    )
    result = DraftLiveCheckResult(url=listing.url, crawler=listing.crawler)
    evidence = draft_live_gate._PrivateCaptureEvidence(
        records=[
            {
                "detail_urls": [discovered],
                "is_terminal": True,
            }
        ],
        accepted_canonical_urls=(),
        result=result,
    )

    draft_live_gate._audit_listing_flow(
        None,
        check=listing,
        evidence=evidence,
        context=_flow_context(tmp_path, (detail, listing), resolver),
        result=result,
    )

    assert result.issues == ["flow_discovery_url_not_submitted field=detail_urls"]
    assert discovered not in repr(result.issues)


def test_listing_inline_complete_count_uses_structured_unique_entities(
    tmp_path,
) -> None:
    check = LiveCheck.model_validate(
        {
            "url": "https://example.com/list",
            "page_type": "listing",
            "page_role": "listing",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["listing"],
            "required_fields": [
                "source_url",
                "entities",
                "collected_count",
                "total_count",
            ],
            "inline_entity_fields": ["entities"],
            "pagination": {
                "collected_count_field": "collected_count",
                "total_count_field": "total_count",
            },
        }
    )
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)
    evidence = draft_live_gate._PrivateCaptureEvidence(
        records=[
            {
                "entities": [{"id": "a"}, {"id": "b"}, {"id": "a"}],
                "collected_count": 2,
                "total_count": 2,
            }
        ],
        accepted_canonical_urls=(),
        result=result,
    )

    draft_live_gate._audit_listing_flow(
        None,
        check=check,
        evidence=evidence,
        context=_flow_context(tmp_path, (check,), SimpleNamespace()),
        result=result,
    )

    assert result.issues == []
    assert result.flow["inline_entity_count"] == 2


def test_listing_complete_count_rejects_bool_and_terminal_requires_true(
    tmp_path,
) -> None:
    complete = LiveCheck.model_validate(
        {
            "url": "https://example.com/list",
            "page_type": "listing",
            "page_role": "listing",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["listing"],
            "required_fields": ["source_url", "entities", "collected", "total"],
            "inline_entity_fields": ["entities"],
            "pagination": {
                "collected_count_field": "collected",
                "total_count_field": "total",
            },
        }
    )
    terminal = _target_live_check()
    for check, record, expected in (
        (
            complete,
            {"entities": [{"id": "a"}], "collected": True, "total": True},
            "flow_count_not_integer field=collected",
        ),
        (
            terminal,
            {"inline_novels": [{"id": "a"}], "is_terminal": 1},
            "flow_terminal_not_true field=is_terminal",
        ),
    ):
        result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)
        draft_live_gate._audit_listing_flow(
            None,
            check=check,
            evidence=draft_live_gate._PrivateCaptureEvidence(
                records=[record],
                accepted_canonical_urls=(),
                result=result,
            ),
            context=_flow_context(tmp_path, (check,), SimpleNamespace()),
            result=result,
        )
        assert expected in result.issues


def test_next_url_must_be_submitted_routed_and_is_followed_once(
    tmp_path,
    monkeypatch,
) -> None:
    next_url = "https://example.com/list?view=compact&cursor=second"
    following_url = "https://example.com/list?cursor=third&view=compact"
    check = LiveCheck.model_validate(
        {
            "url": "https://example.com/list?cursor=first&view=compact",
            "page_type": "listing",
            "page_role": "listing",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["listing"],
            "required_fields": ["source_url", "entities", "next_url"],
            "inline_entity_fields": ["entities"],
            "pagination": {"next_url_field": "next_url", "target_crawler": "0.py"},
        }
    )
    resolver = SimpleNamespace(
        resolve=lambda _db, _url: SimpleNamespace(script_path=tmp_path / "0.py")
    )
    follows: list[str] = []

    def follow(_db, *, url, **_kwargs):
        follows.append(url)
        return _successful_follow(
            records=[{"entities": [{"id": "b"}], "next_url": following_url}],
            accepted_canonical_urls=(following_url,),
        )

    monkeypatch.setattr(draft_live_gate, "_follow_capture", follow)
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)
    draft_live_gate._audit_listing_flow(
        None,
        check=check,
        evidence=draft_live_gate._PrivateCaptureEvidence(
            records=[{"entities": [{"id": "a"}], "next_url": next_url}],
            accepted_canonical_urls=(next_url,),
            result=result,
        ),
        context=_flow_context(tmp_path, (check,), resolver),
        result=result,
    )

    assert result.issues == []
    assert result.flow["next_follow_count"] == 1
    assert follows == [next_url]


@pytest.mark.parametrize(
    ("next_url", "expected_issue"),
    [
        (
            "https://EXAMPLE.com:443/list?view=compact&cursor=first#ignored",
            "flow_next_url_not_advanced field=next_url",
        ),
        (
            "https://example.com/list?cursor=first&cursor=second&view=compact",
            "flow_next_query_value_appended field=next_url",
        ),
    ],
)
def test_next_url_rejects_normalized_stasis_and_appended_query_values(
    tmp_path,
    monkeypatch,
    next_url,
    expected_issue,
) -> None:
    check = LiveCheck.model_validate(
        {
            "url": "https://example.com/list?cursor=first&view=compact",
            "page_type": "listing",
            "page_role": "listing",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["listing"],
            "required_fields": ["source_url", "entities", "next_url"],
            "inline_entity_fields": ["entities"],
            "pagination": {"next_url_field": "next_url", "target_crawler": "0.py"},
        }
    )
    resolver = SimpleNamespace(
        resolve=lambda _db, _url: SimpleNamespace(script_path=tmp_path / "0.py")
    )
    monkeypatch.setattr(
        draft_live_gate,
        "_follow_capture",
        lambda *_args, **_kwargs: pytest.fail("non-advancing URL was followed"),
    )
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)

    draft_live_gate._audit_listing_flow(
        None,
        check=check,
        evidence=draft_live_gate._PrivateCaptureEvidence(
            records=[{"entities": [{"id": "a"}], "next_url": next_url}],
            accepted_canonical_urls=(next_url,),
            result=result,
        ),
        context=_flow_context(tmp_path, (check,), resolver),
        result=result,
    )

    assert result.issues == [expected_issue]
    assert result.flow["next_follow_count"] == 0


def test_followed_listing_rejects_appending_the_current_query_value(
    tmp_path,
    monkeypatch,
) -> None:
    next_url = "https://example.com/list?mode=full&offset=20"
    following_url = "https://example.com/list?offset=20&offset=40&mode=full"
    check = LiveCheck.model_validate(
        {
            "url": "https://example.com/list?offset=0&mode=full",
            "page_type": "listing",
            "page_role": "listing",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["listing"],
            "required_fields": ["source_url", "entities", "next_url"],
            "inline_entity_fields": ["entities"],
            "pagination": {"next_url_field": "next_url", "target_crawler": "0.py"},
        }
    )
    resolver = SimpleNamespace(
        resolve=lambda _db, _url: SimpleNamespace(script_path=tmp_path / "0.py")
    )
    monkeypatch.setattr(
        draft_live_gate,
        "_follow_capture",
        lambda *_args, **_kwargs: _successful_follow(
            records=[{"entities": [{"id": "b"}], "next_url": following_url}],
            accepted_canonical_urls=(following_url,),
        ),
    )
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)

    draft_live_gate._audit_listing_flow(
        None,
        check=check,
        evidence=draft_live_gate._PrivateCaptureEvidence(
            records=[{"entities": [{"id": "a"}], "next_url": next_url}],
            accepted_canonical_urls=(next_url,),
            result=result,
        ),
        context=_flow_context(tmp_path, (check,), resolver),
        result=result,
    )

    assert result.issues == ["flow_next_query_value_appended field=next_url"]
    assert result.flow["next_follow_count"] == 1


def test_next_follow_failure_reports_safe_repair_context(
    tmp_path,
    monkeypatch,
) -> None:
    next_url = "https://example.com/list?page=private"
    check = LiveCheck.model_validate(
        {
            "url": "https://example.com/list?page=1",
            "page_type": "listing",
            "page_role": "listing",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["listing"],
            "required_fields": ["source_url", "entities", "next_url"],
            "inline_entity_fields": ["entities"],
            "pagination": {"next_url_field": "next_url", "target_crawler": "0.py"},
        }
    )
    resolver = SimpleNamespace(
        resolve=lambda _db, _url: SimpleNamespace(script_path=tmp_path / "0.py")
    )
    monkeypatch.setattr(
        draft_live_gate,
        "_follow_capture",
        lambda *_args, **_kwargs: _failed_follow(
            "capture http_status is not 2xx: 503",
            "codec contract failed to load: http://127.0.0.1:10808/private",
        ),
    )
    result = DraftLiveCheckResult(url=check.url, crawler=check.crawler)

    draft_live_gate._audit_listing_flow(
        None,
        check=check,
        evidence=draft_live_gate._PrivateCaptureEvidence(
            records=[{"entities": [{"id": "a"}], "next_url": next_url}],
            accepted_canonical_urls=(next_url,),
            result=result,
        ),
        context=_flow_context(tmp_path, (check,), resolver),
        result=result,
    )

    assert result.issues == ["flow_next_follow_failed field=next_url"]
    assert result.flow["detail_follow_count"] == 0
    assert result.flow["next_follow_count"] == 0
    assert result.flow["follow_failures"] == [
        {
            "kind": "next",
            "target_crawler": "0.py",
            "target_page_type": "listing",
            "issues": [
                {"code": "capture_http_status_not_2xx"},
                {"code": "codec_contract_load_failed"},
            ],
        }
    ]
    assert next_url not in repr(result.flow)
    assert "10808" not in repr(result.flow)


def test_follow_failure_feedback_is_bounded_and_redacts_unsafe_labels() -> None:
    failures: list[dict[str, object]] = []
    private_page_type = "http://127.0.0.1:10808/root/private"
    private_crawler = "/root/private/991337.py"
    for _index in range(draft_live_gate.MAX_FOLLOW_FAILURES + 3):
        draft_live_gate._append_follow_failure(
            failures,
            kind="detail",
            target_crawler=private_crawler,
            target_page_type=private_page_type,
            issues=[
                "unknown failure http://secret.example/private capture_id=991337",
                "required field missing on a record: /root/private/artifact_id=881337",
            ],
        )

    assert len(failures) == draft_live_gate.MAX_FOLLOW_FAILURES
    assert all(row["target_crawler"] == "[redacted]" for row in failures)
    assert all(row["target_page_type"] == "[redacted]" for row in failures)
    assert all(
        row["issues"]
        == [
            {"code": "follow_validation_failed"},
            {"code": "required_field_missing"},
        ]
        for row in failures
    )
    encoded = repr(failures)
    for private_value in ("127.0.0.1", "10808", "/root/private", "991337", "881337"):
        assert private_value not in encoded


def test_follow_capture_cache_avoids_duplicate_fetch(
    tmp_path,
    monkeypatch,
) -> None:
    detail = _artifacts().live_checks[0]
    url = "https://example.com/items/88"
    context = _flow_context(tmp_path, (detail,), SimpleNamespace())
    calls: list[str] = []

    def execute(_db, *, check, result, **_kwargs):
        calls.append(check.url)
        result.record_count = 1
        return draft_live_gate._PrivateCaptureEvidence(
            records=[{"source_url": check.url, "body": "Body"}],
            accepted_canonical_urls=(),
            result=result,
        )

    monkeypatch.setattr(draft_live_gate, "_execute_draft_capture", execute)

    first = draft_live_gate._follow_capture(
        None,
        context=context,
        template=detail,
        url=url,
    )
    second = draft_live_gate._follow_capture(
        None,
        context=context,
        template=detail,
        url=url,
    )

    assert first is second
    assert calls == [url]


def test_media_integrity_report_does_not_expose_private_identity_or_url(
    monkeypatch,
) -> None:
    secret_url = "https://cdn.example.com/private/object.png"
    monkeypatch.setattr(
        "webarchiver.site_ai.media_integrity.validate_record_media_integrity",
        lambda *_args, **_kwargs: {
            "profile": "webarchiver-record-media-integrity-v1",
            "passed": False,
            "records": [{"record_identity": secret_url}],
            "issues": [
                {
                    "code": "media_artifact_missing",
                    "field": "image_url",
                    "artifact_id": 99,
                    "url_fingerprint": "private-fingerprint",
                }
            ],
            "issue_count": 1,
            "counts": {"checked_items": 1},
            "bounds": {"prefix_bytes": 4096},
        },
    )
    monkeypatch.setattr(
        "webarchiver.storage.factory.build_artifact_storage",
        lambda: object(),
    )

    report = draft_live_gate._audit_media_integrity(
        None,
        records=[{"image_url": secret_url, "record_key": "private-key"}],
        check=SimpleNamespace(
            media_fields=("image_url",),
            expected_media_count_field="image_count",
        ),
        stored_artifact_ids=(99,),
    )

    encoded = repr(report)
    assert report["issues"] == [
        {"code": "media_artifact_missing", "field": "image_url"}
    ]
    assert "private-key" not in encoded
    assert secret_url not in encoded
    assert "private-fingerprint" not in encoded
    assert "artifact_id" not in encoded


def test_field_present_semantics() -> None:
    assert draft_live_gate._field_present("x") is True
    assert draft_live_gate._field_present("  ") is False
    assert draft_live_gate._field_present(None) is False
    assert draft_live_gate._field_present([]) is False
    assert draft_live_gate._field_present([1]) is True
    assert draft_live_gate._field_present(0) is True


def test_lookup_walks_dotted_paths() -> None:
    record = {"a": {"b": {"c": "v"}}}
    assert draft_live_gate._lookup(record, "a.b.c") == "v"
    assert draft_live_gate._lookup(record, "a.x") is None
