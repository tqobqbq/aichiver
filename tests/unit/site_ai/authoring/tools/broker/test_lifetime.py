from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    Event,
    Path,
    SimpleNamespace,
    ThreadPoolExecutor,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    _payload,
    _request,
    _stage_test_broker,
    bind_execution_scope,
    broker_module,
    budget_module,
    contextmanager,
    forward_request_from_env,
    json,
    mcp_meta_module,
    pytest,
    stage_gate_module,
    tool_context,
    tool_live_exploration,
    tool_live_fetch,
)


def test_validation_revision_rejects_second_live_fetch_before_executor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor_calls: list[tuple[str, dict[str, object]]] = []

    def build_executor(_context: object):
        def execute(
            name: str,
            arguments: dict[str, object],
        ) -> dict[str, object]:
            executor_calls.append((name, dict(arguments)))
            return {"status": "ok"}

        return execute

    monkeypatch.setattr(
        mcp_meta_module,
        "build_site_ai_tool_executor",
        build_executor,
    )
    monkeypatch.setenv(tool_live_exploration.LIVE_EXPLORE_ENV, "1")
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        first = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {"url": "https://example.test/first"},
                    1,
                )
            )
        )
        second = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {"url": "https://example.test/second"},
                    2,
                )
            )
        )

    assert first == {"status": "ok"}
    assert second == {
        "status": "error",
        "error": "validation_live_evidence_budget_exhausted",
        "tool": "fetch_live_url",
    }
    assert executor_calls == [("fetch_live_url", {"url": "https://example.test/first"})]
    assert database_scopes == ["open", "close", "open", "close"]


def test_broker_live_response_handle_spans_calls_but_not_serve_lifetimes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    events: list[str] = []
    network_calls: list[str] = []
    context_caches: list[dict[str, object]] = []
    context_reference_digests: list[str | None] = []
    context_approved_snapshots: list[object] = []
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        events.append("open")
        with bind_execution_scope(scope):
            yield SimpleNamespace()
        events.append("close")

    real_context = tool_context.SiteAiToolContext

    def make_context(**kwargs):
        context_caches.append(kwargs["live_response_cache"])
        context_reference_digests.append(kwargs["reference_sha256"])
        context_approved_snapshots.append(kwargs["approved_knowledge_snapshot"])
        return real_context(**kwargs)

    class Throttle:
        def reserve(self, *_args, **_kwargs):
            return SimpleNamespace(
                allowed=True,
                retry_after_seconds=0.0,
                cost=1,
            )

    body = "0123456789continuation"
    reference_sha256 = "a" * 64
    header_value_canary = "broker-wire-header-value-must-not-leak"

    def fetch(url: str, **_kwargs: object) -> object:
        network_calls.append(url)
        return SimpleNamespace(
            html=body,
            text_content=None,
            raw_bytes=body.encode(),
            content_type="text/html; charset=utf-8",
            status_code=200,
            final_url=url,
        )

    monkeypatch.setattr(tool_context, "SiteAiToolContext", make_context)
    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", Throttle)
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
        fetch,
    )
    monkeypatch.setenv(tool_live_exploration.LIVE_EXPLORE_ENV, "1")
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        reference_sha256=reference_sha256,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        first = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {
                        "url": "https://example.test/entry",
                        "route_id": "direct",
                        "body_chars": 5,
                        "request_headers": {"Referer": header_value_canary},
                    },
                    20,
                )
            )
        )
        continued = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {
                        "response_handle": first["response_handle"],
                        "body_offset": 5,
                        "body_chars": 7,
                    },
                    21,
                )
            )
        )

        assert continued["response_handle"] == first["response_handle"]
        assert continued["body_chunk"] == body[5:12]
        assert network_calls == ["https://example.test/entry"]
        assert context_caches[0] is context_caches[1]
        assert context_reference_digests[:2] == [
            reference_sha256,
            reference_sha256,
        ]
        assert context_approved_snapshots[0] is context_approved_snapshots[1]
        first_lifetime_cache = context_caches[0]
        assert first["response_handle"] in first_lifetime_cache

    assert first_lifetime_cache == {}
    assert events == ["open", "close", "open", "close"]
    first_usage = broker.usage_snapshot()
    assert first_usage["state"] == "sealed"
    assert first_usage["accepted_tool_calls"] == 2
    first_audit = broker.audit_snapshot()
    assert first_audit["events"][0]["request_header_names"] == ["referer"]
    assert "request_header_names" not in first_audit["events"][1]
    assert header_value_canary not in json.dumps(first_audit, sort_keys=True)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        expired = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {"response_handle": first["response_handle"]},
                    22,
                )
            )
        )

        assert expired["status"] == "error"
        assert expired["error"] == "unknown_response_handle"
        assert "8 most recently created textual response handles" in expired["recovery"]
        assert "Do not guess or retry this handle" in expired["recovery"]
        assert first["response_handle"] not in repr(expired)
        assert context_caches[2] is not first_lifetime_cache
        assert context_approved_snapshots[2] is context_approved_snapshots[0]
        second_lifetime_cache = context_caches[2]

    assert second_lifetime_cache == {}
    assert network_calls == ["https://example.test/entry"]
    second_usage = broker.usage_snapshot()
    assert second_usage["state"] == "sealed"
    assert second_usage["accepted_tool_calls"] == 1
    assert second_usage["ledger_id"] != first_usage["ledger_id"]


def test_sealed_lifetime_without_success_has_no_validated_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=False,
    )

    with broker.serve():
        pass

    assert broker.sealed_validated_candidate_digest() is None


def test_post_validation_hidden_capability_call_terminates_closure_before_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validated["status"] == "ok"
        dispatched = list(database_scopes)

        hidden = _payload(forward_request_from_env(_request("not_a_capability", {}, 2)))
        assert hidden["error"] == budget_module._STAGE_BUDGET_ERROR
        assert hidden["stage"] == "terminal_required"
        assert database_scopes == dispatched

        blocked_patch = _payload(
            forward_request_from_env(_request("patch_draft_files", {"files": []}, 3))
        )
        assert blocked_patch["stage"] == "terminal_required"
        assert database_scopes == dispatched

    audit = broker.audit_snapshot()
    assert audit["events"][1:] == [
        {
            "sequence": 2,
            "tool_name": "unknown",
            "operation": "generic",
            "failed": True,
            "reason_code": "authoring_stage_terminal_required",
        },
        {
            "sequence": 3,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "authoring_stage_terminal_required",
        },
    ]
    assert audit["closure"]["state"] == "terminal_only"
    assert [event["transition"] for event in audit["closure"]["events"]] == [
        "first_validation_succeeded"
    ]


def test_stage_terminal_reservation_aborts_an_allowed_post_validation_patch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        assert (
            _payload(forward_request_from_env(_request("validate_candidate", {}, 1)))[
                "status"
            ]
            == "ok"
        )
        dispatched = list(database_scopes)
        now[0] = 80.0
        terminal = _payload(
            forward_request_from_env(_request("patch_draft_files", {"files": []}, 2))
        )
        assert terminal["stage"] == "terminal_required"
        assert database_scopes == dispatched

    audit = broker.audit_snapshot()
    assert audit["events"][1]["reason_code"] == ("authoring_stage_terminal_required")
    assert audit["closure"]["state"] == "terminal_only"


def test_post_reservation_stage_exception_aborts_and_does_not_poison_repeat_serve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock_calls = 0

    def flaky_clock() -> float:
        nonlocal clock_calls
        clock_calls += 1
        if clock_calls == 2:
            raise RuntimeError("synthetic stage clock failure")
        return 0.0

    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=flaky_clock,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(_request("read_notes", {}, 1))
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 1
        assert usage["completed_tool_calls"] == 1
        assert usage["failed_tool_calls"] == 1
        assert usage["in_flight_tool_calls"] == 0
        assert broker.audit_snapshot()["closure"]["state"] == "terminal_only"

    assert broker.usage_snapshot()["state"] == "sealed"
    with broker.serve():
        pass


def test_closure_gate_initialization_failure_does_not_publish_or_poison_lifetime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    real_gate = stage_gate_module._AuthoringClosureGate
    gate_calls = 0

    def flaky_gate(**kwargs: object) -> object:
        nonlocal gate_calls
        gate_calls += 1
        if gate_calls == 1:
            raise RuntimeError("synthetic closure initialization failure")
        return real_gate(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(broker_module, "_AuthoringClosureGate", flaky_gate)

    with pytest.raises(RuntimeError, match="closure initialization"):
        with broker.serve():
            pass
    with pytest.raises(AuthoringToolBrokerError, match="usage is unavailable"):
        broker.usage_snapshot()

    with broker.serve():
        pass
    assert broker.usage_snapshot()["state"] == "sealed"


def test_repeat_serve_never_pairs_new_ledger_with_previous_closure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    with broker.serve():
        pass

    initialization_started = Event()
    release_initialization = Event()
    real_init = stage_gate_module._AuthoringClosureGate.__init__

    def pausing_init(
        gate: object,
        *,
        package_path: Path,
        validation_revision: bool,
    ) -> None:
        initialization_started.set()
        assert release_initialization.wait(2.0)
        real_init(  # type: ignore[arg-type]
            gate,
            package_path=package_path,
            validation_revision=validation_revision,
        )

    monkeypatch.setattr(
        stage_gate_module._AuthoringClosureGate,
        "__init__",
        pausing_init,
    )

    def repeat_serve() -> None:
        with broker.serve():
            pass

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(repeat_serve)
        assert initialization_started.wait(2.0)
        audit = broker.audit_snapshot()
        release_initialization.set()
        future.result(timeout=2.0)

    assert audit["state"] == "sealed"
    assert audit["closure"]["lifetime_state"] == "sealed"


def test_shutdown_timeout_is_bounded_aborts_and_reaps_lifetime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        broker_module,
        "_BROKER_SHUTDOWN_TIMEOUT_SECONDS",
        0.05,
    )
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    dispatch_started = Event()
    release_dispatch = Event()
    lifetime_reaped = Event()
    real_dispatch = broker._dispatch
    real_seal_lifetime = broker._seal_lifetime

    def blocking_dispatch(
        request: object,
        *,
        live_response_cache: dict[str, object],
    ) -> dict[str, object] | None:
        if stage_gate_module._direct_tool_call_name(request) == "read_notes":
            dispatch_started.set()
            assert release_dispatch.wait(2.0)
        return real_dispatch(
            request,
            live_response_cache=live_response_cache,
        )

    def tracked_seal_lifetime(lifetime: object) -> None:
        try:
            real_seal_lifetime(lifetime)  # type: ignore[arg-type]
        finally:
            lifetime_reaped.set()

    monkeypatch.setattr(broker, "_dispatch", blocking_dispatch)
    monkeypatch.setattr(broker, "_seal_lifetime", tracked_seal_lifetime)
    executor = ThreadPoolExecutor(max_workers=1)
    request_future = None
    try:
        with pytest.raises(AuthoringToolBrokerError, match="did not stop"):
            with broker.serve() as capability:
                for name, value in capability.environment().items():
                    monkeypatch.setenv(name, value)
                request_future = executor.submit(
                    forward_request_from_env,
                    _request("read_notes", {}, 1),
                )
                assert dispatch_started.wait(2.0)
        assert not lifetime_reaped.is_set()
    finally:
        release_dispatch.set()
        if request_future is not None:
            request_future.result(timeout=2.0)
        executor.shutdown(wait=True)

    assert lifetime_reaped.wait(2.0)
    assert broker.usage_snapshot()["state"] == "sealed"
    assert broker.audit_snapshot()["closure"]["state"] == "open"
    with broker.serve():
        pass
