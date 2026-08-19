from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
    Path,
    SimpleNamespace,
    _request,
    _stage_test_broker,
    bind_execution_scope,
    broker_module,
    contextmanager,
    current_thread,
    forward_request_from_env,
    pytest,
)


def test_socket_allocation_failure_removes_private_directory_and_allows_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    real_socket = broker_module.socket.socket
    real_mkdtemp = broker_module.tempfile.mkdtemp
    created_directories: list[Path] = []

    def tracked_mkdtemp(*args: object, **kwargs: object) -> str:
        created = real_mkdtemp(*args, **kwargs)  # type: ignore[arg-type]
        created_directories.append(Path(created))
        return created

    def fail_socket(*_args: object, **_kwargs: object) -> object:
        raise OSError("synthetic socket allocation failure")

    monkeypatch.setattr(broker_module.tempfile, "mkdtemp", tracked_mkdtemp)
    monkeypatch.setattr(broker_module.socket, "socket", fail_socket)
    with pytest.raises(AuthoringToolBrokerError, match="listener"):
        with broker.serve():
            pass
    assert len(created_directories) == 1
    assert not created_directories[0].exists()

    monkeypatch.setattr(broker_module.socket, "socket", real_socket)
    with broker.serve():
        pass


def test_broker_charges_a_call_when_response_delivery_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        with bind_execution_scope(scope):
            yield SimpleNamespace()

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    real_send = broker_module._send_json_line

    def fail_result_delivery(connection: object, value: object) -> None:
        if (
            current_thread().name == "site-ai-authoring-tool-broker"
            and isinstance(value, dict)
            and set(value) == {"response"}
        ):
            raise BrokenPipeError("synthetic disconnected client")
        real_send(connection, value)  # type: ignore[arg-type]

    monkeypatch.setattr(broker_module, "_send_json_line", fail_result_delivery)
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
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {"files": [{"path": "value.txt", "content": "written"}]},
                    1,
                )
            )
        live = broker.usage_snapshot()
        assert live["accepted_tool_calls"] == 1
        assert live["completed_tool_calls"] == 1
        assert live["failed_tool_calls"] == 0
        assert live["response_delivery_failures"] == 1

    assert (package / "value.txt").read_text(encoding="utf-8") == "written"
    assert broker.usage_snapshot()["state"] == "sealed"


def test_broker_closes_transport_before_request_257_reservation_or_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        tool_call_limit=256,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 257):
            response = forward_request_from_env(
                _request("removed_hidden_tool", {}, request_id)
            )
            assert response is not None
        closed = forward_request_from_env(_request("removed_hidden_tool", {}, 257))
        assert closed == {
            "jsonrpc": "2.0",
            "id": 257,
            "error": {
                "code": -32000,
                "message": "authoring_tool_audit_transport_closed",
            },
        }
        with pytest.raises(AuthoringToolBrokerError, match="request failed"):
            forward_request_from_env(_request("removed_hidden_tool", {}, 258))
        live_usage = broker.usage_snapshot()
        assert live_usage["attempted_tool_calls"] == 256
        assert live_usage["completed_tool_calls"] == 256
        assert live_usage["in_flight_tool_calls"] == 0
        socket_path = capability.socket_path

    sealed_usage = broker.usage_snapshot()
    sealed_audit = broker.audit_snapshot()
    assert sealed_usage["state"] == "sealed"
    assert sealed_usage["attempted_tool_calls"] == 256
    assert len(sealed_audit["events"]) == 256
    assert database_scopes == []
    assert not socket_path.exists()


def test_broker_client_requires_only_socket_and_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(BROKER_SOCKET_ENV, raising=False)
    monkeypatch.delenv(BROKER_TOKEN_ENV, raising=False)
    monkeypatch.setenv(
        "AICHIVER_DATABASE_URL",
        "postgresql://must:not-be-used@database.invalid/archive",
    )

    with pytest.raises(AuthoringToolBrokerError, match="capability is unavailable"):
        forward_request_from_env(
            {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
        )
