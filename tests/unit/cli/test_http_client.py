from __future__ import annotations

import json
import subprocess
import sys

import httpx
import pytest

from aichiver.cli.http_client import OperatorHttpClient, OperatorHttpError
from aichiver.main import main

_READY = {"execution_readiness": {"status": "ready"}}


def test_live_cli_imports_without_the_http_server_stack() -> None:
    subprocess.run(
        [sys.executable, "-c", (
            "import sys; import aichiver.main; "
            "assert 'fastapi' not in sys.modules; "
            "assert 'starlette' not in sys.modules; "
            "assert 'aichiver.app' not in sys.modules"
        )],
        check=True, capture_output=True, text=True,
    )


def test_operator_write_uses_the_configured_origin_authentication_and_deadline() -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ran": 1})

    with OperatorHttpClient(
        "http://operator.example:8080/",
        authorization="Bearer external-auth",
        transport=httpx.MockTransport(respond),
    ) as client:
        assert client.request(
            "POST", "/api/operator/periodic/run",
            payload={"max_tasks": 1, "max_seconds": 12.0}, operation_seconds=12.0,
        ) == {"ran": 1}

    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "http://operator.example:8080/api/operator/periodic/run"
    assert request.headers["Authorization"] == "Bearer external-auth"
    assert request.headers["Origin"] == "http://operator.example:8080"
    assert request.headers["Content-Type"] == "application/json"
    assert request.extensions["timeout"]["read"] == 42.0
    assert json.loads(request.content) == {"max_tasks": 1, "max_seconds": 12.0}


def test_operator_write_is_never_retried_after_losing_the_response() -> None:
    requests = []

    def lose_response(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ReadTimeout("response lost", request=request)

    with OperatorHttpClient(
        "http://operator.example", transport=httpx.MockTransport(lose_response)
    ) as client:
        with pytest.raises(OperatorHttpError) as raised:
            client.request("POST", "/api/operator/topic/seed", payload={})

    assert len(requests) == 1
    assert raised.value.exit_code == 1
    assert raised.value.payload["next_action"] == "inspect_server_state_before_resubmitting"


@pytest.mark.parametrize("status, exit_code", [(400, 2), (422, 2), (401, 1), (503, 1)])
def test_http_failures_keep_server_json_and_map_exit_codes(status: int, exit_code: int) -> None:
    with OperatorHttpClient(
        "http://operator.example",
        transport=httpx.MockTransport(lambda _request: httpx.Response(
            status, json={"detail": "operator failure"}
        )),
    ) as client:
        with pytest.raises(OperatorHttpError) as raised:
            client.request("GET", "/api/readiness")
    assert raised.value.exit_code == exit_code
    assert raised.value.payload["http_status"] == status
    assert raised.value.payload["detail"] == {"detail": "operator failure"}


def test_non_json_response_is_a_structured_cli_failure() -> None:
    with OperatorHttpClient(
        "http://operator.example",
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, text="not JSON")),
    ) as client:
        with pytest.raises(OperatorHttpError, match="operator_invalid_response"):
            client.request("GET", "/api/readiness")


def test_redirects_do_not_reissue_writes_or_send_credentials_to_another_origin() -> None:
    requests = []

    def redirect(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            307, json={"detail": "moved"}, headers={"Location": "https://other.example/api"}
        )

    with OperatorHttpClient(
        "http://operator.example", authorization="Bearer external-auth",
        transport=httpx.MockTransport(redirect),
    ) as client:
        with pytest.raises(OperatorHttpError):
            client.request("POST", "/api/operator/topic/seed", payload={})
    assert len(requests) == 1


@pytest.mark.parametrize(
    "argv,path,payload",
    [
        (["readiness-snapshot"], "/api/readiness", None),
        (["topic-summary"], "/api/frontier/summary", None),
        (["seed-topic", "--reset", "--max-seconds", "15"], "/api/operator/topic/seed",
         {"reset": True, "max_seconds": 15.0}),
        (["periodic-run", "--max-tasks", "3", "--max-seconds", "15"],
         "/api/operator/periodic/run", {"max_tasks": 3, "max_seconds": 15.0}),
        (["run-topic", "--no-seed", "--max-iterations", "3", "--max-seconds", "15"],
         "/api/operator/topic/run",
         {"seed": False, "reset": False, "max_iterations": 3, "max_seconds": 15.0}),
        (["archive-url", "https://example.com/", "--max-seconds", "15"],
         "/api/archive/captures",
         {"url": "https://example.com/", "method": "get", "body": "",
          "content_type": None, "proxy_url": None, "max_seconds": 15.0}),
    ],
)
def test_live_cli_only_calls_the_matching_http_endpoint(
    monkeypatch: pytest.MonkeyPatch, capsys, argv: list[str], path: str,
    payload: dict[str, object] | None,
) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_READY)

    def no_application_configuration():
        pytest.fail("live CLI must not load deployment/database configuration")

    monkeypatch.setattr(sys, "argv", ["aichiver", *argv])
    monkeypatch.setattr("aichiver.config.get_settings", no_application_configuration)
    monkeypatch.setattr(
        OperatorHttpClient, "from_environment", lambda: OperatorHttpClient(
            "http://operator.example", transport=httpx.MockTransport(respond)
        ),
    )

    main()

    assert len(requests) == 1
    request = requests[0]
    assert request.url.path == path
    assert request.method == ("GET" if payload is None else "POST")
    if payload is not None:
        assert json.loads(request.content) == payload
        assert request.extensions["timeout"]["read"] == 45.0
    assert json.loads(capsys.readouterr().out) == _READY


@pytest.mark.parametrize(
    "snapshot",
    [
        {"execution_readiness": {"status": "not_ready"}},
        {"status": "ready"},
        {"execution_readiness": "ready"},
    ],
)
def test_readiness_snapshot_exits_nonzero_unless_execution_is_ready(
    monkeypatch: pytest.MonkeyPatch, capsys, snapshot: dict[str, object]
) -> None:
    monkeypatch.setattr(sys, "argv", ["aichiver", "readiness-snapshot"])
    monkeypatch.setattr(
        OperatorHttpClient, "from_environment", lambda: OperatorHttpClient(
            "http://operator.example",
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(200, json=snapshot)
            ),
        ),
    )

    with pytest.raises(SystemExit) as raised:
        main()

    assert raised.value.code == 1
    assert json.loads(capsys.readouterr().out) == snapshot


def test_client_reads_the_configured_origin_and_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AICHIVER_APP_ORIGIN", "http://configured.example:8080")
    monkeypatch.setenv("AICHIVER_OPERATOR_AUTHORIZATION", "Bearer test-secret")
    with OperatorHttpClient.from_environment() as client:
        assert client.origin == "http://configured.example:8080"
        assert client._http.headers["Authorization"] == "Bearer test-secret"
