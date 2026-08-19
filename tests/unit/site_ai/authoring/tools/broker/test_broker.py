from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    AUTHORING_TOOL_USAGE_PROFILE,
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
    Path,
    SimpleNamespace,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    _payload,
    _request,
    agent_reference,
    bind_execution_scope,
    broker_module,
    contextmanager,
    forward_request_from_env,
    json,
    mcp_meta_module,
    pytest,
    review_paths,
)


def test_validation_revision_profile_lists_only_five_tools_and_rejects_hidden_calls_before_host_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    database_scopes: list[str] = []
    stage_calls: list[object] = []
    executor_contexts: list[object] = []
    executor_calls: list[tuple[str, dict[str, object]]] = []

    @contextmanager
    def sessions():
        database_scopes.append("open")
        yield SimpleNamespace()
        database_scopes.append("close")

    real_stage_tool = broker_module._authoring_stage_tool

    def record_stage_tool(request: object) -> object:
        stage_calls.append(request)
        return real_stage_tool(request)

    def build_executor(context: object):
        if hasattr(context, "apex_domain_id"):
            executor_contexts.append(context)

        def execute(
            name: str,
            arguments: dict[str, object],
        ) -> dict[str, object]:
            executor_calls.append((name, dict(arguments)))
            return {"status": "ok"}

        return execute

    monkeypatch.setattr(broker_module, "_authoring_stage_tool", record_stage_tool)
    monkeypatch.setattr(
        mcp_meta_module,
        "build_site_ai_tool_executor",
        build_executor,
    )
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    assert broker._stage_limit == broker._tool_call_limit

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        listing = forward_request_from_env(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {},
            }
        )
        assert listing is not None
        result = listing["result"]
        assert isinstance(result, dict)
        tools = result["tools"]
        assert isinstance(tools, list)
        assert [tool["name"] for tool in tools] == [
            "list_draft_files",
            "read_draft_files",
            "patch_draft_files",
            "validate_candidate",
            "fetch_live_url",
        ]

        hidden_requests = (
            _request("read_notes", {}, 2),
            _request("list_tools", {}, 3),
            _request(
                "call_tool",
                {"name": "fetch_live_url", "arguments": {"url": "https://x"}},
                4,
            ),
        )
        payloads = [
            _payload(forward_request_from_env(request)) for request in hidden_requests
        ]

    assert payloads == [
        {
            "status": "error",
            "error": "tool_not_allowed_in_validation_revision",
            "tool": "read_notes",
        },
        {
            "status": "error",
            "error": "tool_not_allowed_in_validation_revision",
            "tool": "list_tools",
        },
        {
            "status": "error",
            "error": "tool_not_allowed_in_validation_revision",
            "tool": "call_tool",
        },
    ]
    assert stage_calls == list(hidden_requests)
    assert database_scopes == []
    assert executor_contexts == []
    assert executor_calls == []
    usage = broker.usage_snapshot()
    assert usage["accepted_tool_calls"] == 3
    assert usage["failed_tool_calls"] == 3


def test_broker_uses_one_fresh_host_scope_per_tool_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    events: list[str] = []
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        events.append("open")
        with bind_execution_scope(scope):
            yield SimpleNamespace()
        events.append("close")

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        tool_call_limit=3,
        usage_binding="job-7-generation-1",
    )
    with pytest.raises(AuthoringToolBrokerError, match="usage is unavailable"):
        broker.usage_snapshot()

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        assert set(capability.environment()) == {
            BROKER_SOCKET_ENV,
            BROKER_TOKEN_ENV,
        }
        capability_token = capability.token

        ping = forward_request_from_env(
            {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
        )
        assert ping == {"jsonrpc": "2.0", "id": 1, "result": {}}
        assert events == []
        assert broker.usage_snapshot()["accepted_tool_calls"] == 0

        written = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {"files": [{"path": "nested/value.txt", "content": "one"}]},
                    2,
                )
            )
        )
        assert written["status"] == "ok"
        assert events == ["open", "close"]

        patched = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "nested/value.txt",
                                "expected_sha256": written["items"][0]["sha256"],
                                "replacements": [{"old": "one", "new": "two"}],
                            }
                        ]
                    },
                    3,
                )
            )
        )
        assert patched["status"] == "ok"
        assert patched["items"][0]["action"] == "patched"
        assert events == ["open", "close", "open", "close"]

        read = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "nested/value.txt"}]},
                    4,
                )
            )
        )
        assert read["items"][0]["content"] == "two"
        assert events == ["open", "close", "open", "close", "open", "close"]
        socket_path = capability.socket_path
        live_usage = broker.usage_snapshot()
        assert live_usage["state"] == "active"
        assert live_usage["accepted_tool_calls"] == 3
        assert live_usage["completed_tool_calls"] == 3
        assert live_usage["in_flight_tool_calls"] == 0
        assert live_usage["exhausted"] is True

    assert not socket_path.exists()
    assert (package / "nested" / "value.txt").read_text() == "two"
    sealed_usage = broker.usage_snapshot()
    assert set(sealed_usage) == {
        "profile",
        "ledger_id",
        "usage_binding",
        "state",
        "limit",
        "attempted_tool_calls",
        "accepted_tool_calls",
        "completed_tool_calls",
        "failed_tool_calls",
        "in_flight_tool_calls",
        "rejected_tool_calls",
        "response_delivery_failures",
        "exhausted",
    }
    expected_usage = {
        "profile": AUTHORING_TOOL_USAGE_PROFILE,
        "usage_binding": "job-7-generation-1",
        "state": "sealed",
        "limit": 3,
        "attempted_tool_calls": 3,
        "accepted_tool_calls": 3,
        "completed_tool_calls": 3,
        "failed_tool_calls": 0,
        "in_flight_tool_calls": 0,
        "rejected_tool_calls": 0,
        "response_delivery_failures": 0,
        "exhausted": True,
    }
    assert {name: sealed_usage[name] for name in expected_usage} == expected_usage
    encoded_usage = json.dumps(sealed_usage, sort_keys=True)
    assert capability_token not in encoded_usage
    assert str(socket_path) not in encoded_usage


@pytest.mark.parametrize(
    "invalid_limit",
    [True, 0, -1, 1.0, "160", 257, 10**1000],
)
def test_broker_rejects_a_malformed_tool_call_limit(
    tmp_path: Path,
    invalid_limit: object,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    with pytest.raises(ValueError, match="tool_call_limit"):
        AuthoringToolBroker(
            session_scope=lambda: None,  # type: ignore[arg-type]
            apex_domain_id=7,
            apex_hostname="example.test",
            candidate_knowledge_scope_id="job-test",
            package_path=package,
            reference_root=reference,
            tool_call_limit=invalid_limit,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("apex_domain_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_broker_accepts_any_apex_database_integer(
    tmp_path: Path,
    apex_domain_id: int,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    broker = AuthoringToolBroker(
        session_scope=lambda: None,  # type: ignore[arg-type]
        apex_domain_id=apex_domain_id,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
    )

    assert broker._apex_domain_id == apex_domain_id


@pytest.mark.parametrize(
    "apex_domain_id",
    (True, "1", 1.0, -(1 << 31) - 1, 1 << 31),
)
def test_broker_rejects_non_database_apex_ids(
    tmp_path: Path,
    apex_domain_id: object,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    with pytest.raises(ValueError, match="apex_domain_id"):
        AuthoringToolBroker(
            session_scope=lambda: None,  # type: ignore[arg-type]
            apex_domain_id=apex_domain_id,  # type: ignore[arg-type]
            apex_hostname="example.test",
            candidate_knowledge_scope_id="job-test",
            package_path=package,
            reference_root=reference,
        )


def test_fresh_stage_envelope_keeps_a_lower_round_limit(tmp_path: Path) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    broker = AuthoringToolBroker(
        session_scope=lambda: None,  # type: ignore[arg-type]
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        tool_call_limit=80,
    )

    assert broker._tool_call_limit == broker._stage_limit == 80


@pytest.mark.parametrize(
    "invalid_binding",
    ["", "../generation", "generation/one", "x" * 257, 7],
)
def test_broker_rejects_a_malformed_usage_binding(
    tmp_path: Path,
    invalid_binding: object,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    with pytest.raises(ValueError, match="usage_binding"):
        AuthoringToolBroker(
            session_scope=lambda: None,  # type: ignore[arg-type]
            apex_domain_id=7,
            apex_hostname="example.test",
            candidate_knowledge_scope_id="job-test",
            package_path=package,
            reference_root=reference,
            usage_binding=invalid_binding,  # type: ignore[arg-type]
        )


def test_broker_rejects_a_malformed_reference_digest(tmp_path: Path) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    with pytest.raises(ValueError, match="reference SHA-256"):
        AuthoringToolBroker(
            session_scope=lambda: None,  # type: ignore[arg-type]
            apex_domain_id=7,
            apex_hostname="example.test",
            candidate_knowledge_scope_id="job-test",
            package_path=package,
            reference_root=reference,
            reference_sha256="A" * 64,
        )


def test_broker_binds_reference_tool_reads_to_the_configured_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    expected = "b" * 64
    observed: list[tuple[object, object]] = []
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        with bind_execution_scope(scope):
            yield SimpleNamespace()

    def list_reference(root: object, **kwargs: object) -> dict[str, object]:
        observed.append((root, kwargs.get("expected_sha256")))
        return {"status": "ok", "items": []}

    monkeypatch.setattr(agent_reference, "list_reference_files", list_reference)
    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        reference_sha256=expected,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        listing = _payload(
            forward_request_from_env(_request("list_tools", {}, 30))
        )
        description = _payload(
            forward_request_from_env(
                _request(
                    "describe_tool",
                    {"name": "list_reference_files"},
                    31,
                )
            )
        )
        payload = _payload(
            forward_request_from_env(
                _request(
                    "call_tool",
                    {"name": "list_reference_files", "arguments": {}},
                    32,
                )
            )
        )

    assert "list_reference_files" in {
        item["name"] for item in listing["tools"]
    }
    assert description["name"] == "list_reference_files"
    assert payload == {"status": "ok", "items": []}
    assert observed == [(str(reference), expected)]


def test_broker_rejects_a_forged_capability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    @contextmanager
    def sessions():
        raise AssertionError("an unauthenticated request must not open a DB scope")
        yield  # pragma: no cover

    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
    )
    with broker.serve() as capability:
        monkeypatch.setenv(BROKER_SOCKET_ENV, str(capability.socket_path))
        monkeypatch.setenv(BROKER_TOKEN_ENV, "f" * 64)
        with pytest.raises(
            AuthoringToolBrokerError,
            match="invalid response",
        ):
            forward_request_from_env(_request("read_draft_files", {}, 1))

    usage = broker.usage_snapshot()
    assert usage["state"] == "sealed"
    assert usage["attempted_tool_calls"] == 0
    assert usage["accepted_tool_calls"] == 0


def test_broker_exposes_static_candidate_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    (package / "router.py").write_text(
        "def route(ctx, url):\n    return object()\n",
        encoding="utf-8",
    )
    (package / "lifecycle.py").write_text(
        "def prepare(ctx):\n    pass\n"
        "def trial(ctx):\n    pass\n",
        encoding="utf-8",
    )
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        with bind_execution_scope(scope):
            yield SimpleNamespace()

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        result = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 4))
        )

    assert result["status"] == "ok"
    assert result["validation_scope"] == "static"
    assert result["dynamic_validation"] == "deferred_to_frozen_host_pass"


def test_broker_keeps_session_candidate_notes_visible_across_fresh_db_scopes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    monkeypatch.setattr(
        review_paths,
        "scripts_root",
        lambda _configured_root=None: tmp_path / "scripts",
    )
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        with bind_execution_scope(scope):
            yield SimpleNamespace()

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
    )
    candidate_path = "candidate/principles/checkpoints.md"

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        written = _payload(
            forward_request_from_env(
                _request(
                    "update_notes",
                    {
                        "path": candidate_path,
                        "content": "Checkpoint expensive nested work before advancing durable progress.",
                    },
                    5,
                )
            )
        )
        listed = _payload(
            forward_request_from_env(
                _request("list_knowledge", {"scope": "candidate"}, 6)
            )
        )
        read = _payload(
            forward_request_from_env(
                _request("read_knowledge", {"path": candidate_path}, 7)
            )
        )

    restarted = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
    )
    with restarted.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        read_after_restart = _payload(
            forward_request_from_env(
                _request("read_knowledge", {"path": candidate_path}, 8)
            )
        )

    assert written["status"] == "ok"
    assert [item["path"] for item in listed["items"]] == [candidate_path]
    assert read["content"].startswith("Checkpoint expensive nested work")
    assert read_after_restart["content"].startswith("Checkpoint expensive nested work")
