from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from webarchiver.script_runtime.loader import SCRIPT_ROOT
from webarchiver.script_runtime.binding import RecordedCapture
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, TrialCaptureRequest
from webarchiver.worker.runtime import _capture_payload, run_apply_schema, run_capture


TRIAL_SCRIPT_PATH = str(SCRIPT_ROOT / "site_packages" / "10" / "capture.py")
TRIAL_ROUTER_PATH = str(SCRIPT_ROOT / "site_packages" / "10" / "router.py")


def _trial_capture_request(**overrides) -> TrialCaptureRequest:
    values = {
        "url": "https://example.com/a",
        "package_script_id": 10,
        "script_id_by_path": {TRIAL_SCRIPT_PATH: 42},
        "trial_schema_name": "trial_pkg_5_run_9",
        "trial_database_url": "postgresql+psycopg://trial@localhost/db",
    }
    values.update(overrides)
    return TrialCaptureRequest(**values)


def test_trial_capture_request_accepts_default_package_script_id_zero() -> None:
    request = _trial_capture_request(package_script_id=0)
    assert request.package_script_id == 0


class QueryMock:
    def __init__(self, script: SimpleNamespace | None, one_exception: Exception | None):
        self._script = script
        self._one_exception = one_exception

    def filter(self, *args, **kwargs) -> "QueryMock":
        return self

    def one(self) -> SimpleNamespace:
        if self._one_exception:
            raise self._one_exception
        if self._script is None:
            raise ValueError("script not found")
        return self._script


class SessionMock:
    def __init__(self, script: SimpleNamespace | None = None, one_exception: Exception | None = None):
        self._script = script
        self._one_exception = one_exception

    def query(self, model):
        return QueryMock(self._script, self._one_exception)


def _make_script(path: str = "/tmp/script.py") -> SimpleNamespace:
    return SimpleNamespace(script_path=path)


def test_run_capture_success(monkeypatch) -> None:
    captured: list[dict[str, object]] = []

    def capture_url(**kwargs: object) -> dict[str, object]:
        captured.append(kwargs)
        return {"capture_kind": "get", "capture_id": 17}

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )
    session = SessionMock(script=_make_script())
    request = CaptureRequest(url="https://example.com", script_id=3, extra={"custom": "value"})
    result = run_capture(session, request)

    assert result.ok
    # Legacy dict returns still cross the process boundary as the payload.
    assert result.payload == {"capture_kind": "get", "capture_id": 17}
    assert captured[0]["custom"] == "value"


def test_run_capture_free_form_return_yields_empty_payload(monkeypatch) -> None:
    """A script that stores nothing returns free-form data; the platform
    reads outcomes from the RecordedCapture channel, so the payload is empty."""

    def capture_url(**kwargs: object) -> dict[str, object]:
        return {"capture": "ok"}

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )
    session = SessionMock(script=_make_script())
    result = run_capture(session, CaptureRequest(url="https://example.com", script_id=3))

    assert result.ok
    assert result.payload == {}


def test_capture_payload_accepts_explicit_recorded_child_return() -> None:
    runtime = SimpleNamespace(primary_capture=lambda: None)
    returned = RecordedCapture(
        kind="get",
        id=19,
        result={"content_type": "text/html"},
    )

    assert _capture_payload(runtime, returned) == {
        "content_type": "text/html",
        "capture_kind": "get",
        "capture_id": 19,
    }


def test_run_capture_reserved_keys_filtered(monkeypatch) -> None:
    called_args: list[dict[str, object]] = []

    def capture_url(**kwargs: object) -> dict[str, object]:
        called_args.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )
    session = SessionMock(script=_make_script())
    request = CaptureRequest(
        url="https://example.com",
        script_id=4,
        extra={"script_id": 77, "url": "https://override", "extra": "keep"},
    )
    result = run_capture(session, request)

    assert result.ok
    assert called_args[0]["script_id"] == 4
    assert called_args[0]["url"] == "https://example.com"
    assert called_args[0]["extra"] == "keep"


@pytest.mark.parametrize(
    "scenario, expected_message",
    [
        ("missing_script", "script not found"),
        ("load_fail", "load fail"),
        ("call_fail", "boom"),
    ],
)
def test_run_capture_returns_false_on_failure(monkeypatch, scenario: str, expected_message: str) -> None:
    request = CaptureRequest(url="https://example.com", script_id=8)
    session = SessionMock(script=_make_script())

    if scenario == "missing_script":
        session = SessionMock(script=None)
    if scenario == "load_fail":
        monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: (_ for _ in ()).throw(RuntimeError("load fail")))
    elif scenario == "call_fail":
        def capture_url(**kwargs: object) -> dict[str, object]:
            raise RuntimeError("boom")

        module = SimpleNamespace(capture_url=capture_url)
        monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: module)
    else:
        module = SimpleNamespace(capture_url=lambda **kwargs: {})
        monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: module)

    result = run_capture(session, request)

    assert not result.ok
    assert result.error is not None
    assert expected_message in result.error


def test_run_apply_schema_success(monkeypatch) -> None:
    def apply_schema(script_id: int) -> dict[str, object]:
        assert script_id == 13
        return {"schema": "applied"}

    module = SimpleNamespace(apply_schema=apply_schema)
    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: module)
    request = ApplySchemaRequest(script_id=13)
    session = SessionMock(script=_make_script())

    result = run_apply_schema(session, request)

    assert result.ok
    assert result.payload == {"schema": "applied"}


def test_run_apply_schema_failure(monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: (_ for _ in ()).throw(RuntimeError("apply fail")))
    request = ApplySchemaRequest(script_id=21)
    session = SessionMock(script=_make_script())

    result = run_apply_schema(session, request)

    assert not result.ok
    assert result.error == "apply fail"


def test_run_trial_capture_routes_and_executes_script_inside_worker(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    captured: list[dict[str, object]] = []

    def capture_url(**kwargs: object) -> dict[str, object]:
        captured.append(kwargs)
        return {"capture_kind": "get", "capture_id": 17}

    loaded_paths: list[str] = []
    router = SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == TRIAL_ROUTER_PATH:
            return router
        return SimpleNamespace(capture_url=capture_url)

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request(extra={"custom": "value"}))

    assert result.ok is True
    assert result.payload == {}
    assert loaded_paths == [TRIAL_ROUTER_PATH, TRIAL_SCRIPT_PATH]
    assert captured == [
        {
            "script_id": 42,
            "url": "https://example.com/a",
            "custom": "value",
        }
    ]


def test_run_trial_capture_resolves_relative_router_script_against_package_root(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    loaded_paths: list[str] = []

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: "capture.py")
        return SimpleNamespace(capture_url=lambda **kwargs: {"capture_kind": "get", "capture_id": 19})

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is True
    assert loaded_paths == [TRIAL_ROUTER_PATH, TRIAL_SCRIPT_PATH]


def test_run_trial_capture_uses_configured_script_root(monkeypatch, tmp_path) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    configured_root = tmp_path / "scripts"
    package_router_path = str(configured_root / "site_packages" / "10" / "router.py")
    package_script_path = str(configured_root / "site_packages" / "10" / "capture.py")
    loaded_paths: list[str] = []

    monkeypatch.setattr(
        "webarchiver.script_runtime.loader.get_settings",
        lambda: SimpleNamespace(scripts_root=str(configured_root)),
    )

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == package_router_path:
            return SimpleNamespace(route_url=lambda url: package_script_path)
        return SimpleNamespace(capture_url=lambda **kwargs: {"capture_kind": "get", "capture_id": 18})

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(
        _trial_capture_request(script_id_by_path={package_script_path: 42})
    )

    assert result.ok is True
    assert loaded_paths == [package_router_path, package_script_path]


@pytest.mark.parametrize("capture_result", [None, {}, {"capture_id": 17}, {"capture_kind": "get"}])
def test_run_trial_capture_rejects_missing_capture_identity(monkeypatch, capture_result) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(capture_url=lambda **kwargs: capture_result)

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert result.payload is None


def test_run_trial_capture_binds_and_resets_trial_schema(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    calls: list[tuple[str, object]] = []
    token = object()
    monkeypatch.setattr("webarchiver.worker.runtime.bind_trial_schema", lambda schema: calls.append(("bind", schema)) or token)
    monkeypatch.setattr("webarchiver.worker.runtime.reset_trial_schema", lambda value: calls.append(("reset", value)))

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(capture_url=lambda **kwargs: {"capture_kind": "get", "capture_id": 2})

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is True
    assert calls == [("bind", "trial_pkg_5_run_9"), ("reset", token)]


def test_run_trial_capture_filters_reserved_extra_keys(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    captured: list[dict[str, object]] = []

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(capture_url=lambda **kwargs: captured.append(kwargs) or {"capture_kind": "get", "capture_id": 5})

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request(extra={"script_id": 100, "url": "https://override", "kept": "yes"}))

    assert result.ok is True
    assert captured[0]["script_id"] == 42
    assert captured[0]["url"] == "https://example.com/a"
    assert captured[0]["kept"] == "yes"


def test_run_trial_capture_returns_failed_result_on_exception(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    def capture_url(**kwargs: object) -> dict[str, object]:
        raise RuntimeError("permission denied for table urls")

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(capture_url=capture_url)

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture failed"


def test_run_trial_capture_rejects_unsafe_schema_name_as_worker_result(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    loaded_paths: list[str] = []
    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: loaded_paths.append(path) or SimpleNamespace(capture_url=lambda **kwargs: {}),
    )

    result = run_trial_capture(_trial_capture_request(trial_schema_name="trial_pkg_1_run_1;DROP"))

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert loaded_paths == []


def test_run_trial_capture_resets_trial_schema_when_capture_raises(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    schema = "trial_pkg_5_run_9"
    calls: list[tuple[str, object]] = []
    token = object()
    monkeypatch.setattr("webarchiver.worker.runtime.bind_trial_schema", lambda value: calls.append(("bind", value)) or token)
    monkeypatch.setattr("webarchiver.worker.runtime.reset_trial_schema", lambda value: calls.append(("reset", value)))

    def capture_url(**kwargs: object) -> dict[str, object]:
        raise RuntimeError("permission denied for table urls")

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(capture_url=capture_url)

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request(trial_schema_name=schema))

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert calls == [("bind", schema), ("reset", token)]


def test_run_trial_capture_rejects_router_selected_script_outside_parent_whitelist(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    outside_script_path = str(SCRIPT_ROOT / "10" / "evil.py")
    loaded_paths: list[str] = []

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: outside_script_path)
        raise AssertionError("unregistered script must not load")

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert loaded_paths == [TRIAL_ROUTER_PATH]


def test_run_trial_capture_rejects_router_selected_script_outside_package(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    outside_script_path = str(SCRIPT_ROOT / "10" / ".." / "evil.py")
    loaded_paths: list[str] = []

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: outside_script_path)
        raise AssertionError("outside package script must not load")

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(
        _trial_capture_request(
            script_id_by_path={str((SCRIPT_ROOT / "evil.py").resolve(strict=False)): 99},
        )
    )

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert loaded_paths == [TRIAL_ROUTER_PATH]


def test_trial_subprocess_main_emits_prefixed_worker_result(monkeypatch, capsys) -> None:
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    request_payload = {
        "url": "https://example.com/a",
        "package_script_id": 10,
        "script_id_by_path": {TRIAL_SCRIPT_PATH: 42},
        "trial_schema_name": "trial_pkg_5_run_9",
        "trial_database_url": "postgresql+psycopg://trial@localhost/db",
        "extra": {},
    }
    monkeypatch.setattr("sys.stdin", SimpleNamespace(read=lambda: __import__("json").dumps(request_payload)))
    monkeypatch.setattr("webarchiver.worker.runtime.run_trial_capture", lambda request: WorkerResult(ok=True, payload={"capture_id": 7}))

    exit_code = trial_subprocess.main()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert trial_subprocess.RESULT_PREFIX in captured.out
    assert '"ok": true' in captured.out
    assert '"capture_id": 7' in captured.out


def test_trial_subprocess_main_returns_failed_result_for_invalid_request(monkeypatch, capsys) -> None:
    from webarchiver.worker import trial_subprocess

    monkeypatch.setattr("sys.stdin", SimpleNamespace(read=lambda: "{"))

    exit_code = trial_subprocess.main()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert trial_subprocess.RESULT_PREFIX in captured.out
    assert '"ok": false' in captured.out
    assert "Expecting property name" in captured.out


def test_trial_subprocess_main_writes_result_file_when_env_path_is_set(monkeypatch, capsys, tmp_path) -> None:
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    result_path = tmp_path / "trial-result.jsonl"
    request_payload = {
        "url": "https://example.com/a",
        "package_script_id": 10,
        "script_id_by_path": {TRIAL_SCRIPT_PATH: 42},
        "trial_schema_name": "trial_pkg_5_run_9",
        "trial_database_url": "postgresql+psycopg://trial@localhost/db",
        "extra": {},
    }
    monkeypatch.setenv(trial_subprocess.RESULT_PATH_ENV, str(result_path))
    monkeypatch.setattr("sys.stdin", SimpleNamespace(read=lambda: __import__("json").dumps(request_payload)))
    monkeypatch.setattr("webarchiver.worker.runtime.run_trial_capture", lambda request: WorkerResult(ok=True, payload={"capture_id": 7}))

    exit_code = trial_subprocess.main()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert trial_subprocess.RESULT_PREFIX not in captured.out
    contents = result_path.read_text()
    assert trial_subprocess.RESULT_PREFIX in contents
    assert '"ok": true' in contents
    assert '"capture_id": 7' in contents


def test_trial_subprocess_main_records_memory_budget_log(monkeypatch, capsys) -> None:
    import json
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    request_payload = {
        "url": "https://example.com/a",
        "package_script_id": 10,
        "script_id_by_path": {TRIAL_SCRIPT_PATH: 42},
        "trial_schema_name": "trial_pkg_5_run_9",
        "trial_database_url": "postgresql+psycopg://trial@localhost/db",
        "extra": {},
    }
    monkeypatch.setenv("WEBARCHIVER_WORKER_MEMORY_LIMIT_MB", "256")
    monkeypatch.setattr("sys.stdin", SimpleNamespace(read=lambda: json.dumps(request_payload)))
    monkeypatch.setattr("webarchiver.worker.runtime.run_trial_capture", lambda request: WorkerResult(ok=True, payload={}))
    monkeypatch.setattr(
        trial_subprocess,
        "worker_memory_limit_log",
        lambda stage, worker, memory_limit_mb: {
            "stage": stage,
            "event": "memory_limit_configured",
            "worker": worker,
            "memory_limit_mb": memory_limit_mb,
            "enforced": True,
        },
        raising=False,
    )

    exit_code = trial_subprocess.main()

    captured = capsys.readouterr()
    result_payload = json.loads(captured.out.strip().split("\t", 1)[1])
    assert exit_code == 0
    assert result_payload["logs"] == [
        {
            "stage": "trial_capture",
            "event": "memory_limit_configured",
            "worker": "subprocess",
            "memory_limit_mb": 256,
            "enforced": True,
        }
    ]


def test_trial_subprocess_result_line_bounds_large_payload() -> None:
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    huge_blob = "x" * (trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS + 100)

    result_line = trial_subprocess._result_line(WorkerResult(ok=True, payload={"blob": huge_blob}))

    assert "trial worker result exceeded output limit" in result_line
    assert huge_blob not in result_line
    assert len(result_line) <= trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS


def test_trial_subprocess_result_line_rejects_payload_over_full_line_limit() -> None:
    import json
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    body_limit_payload = {"ok": True, "payload": {"blob": ""}, "error": None}
    empty_body = json.dumps(body_limit_payload, sort_keys=True)
    blob_size = trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS - len(empty_body)
    body_limit_payload["payload"]["blob"] = "x" * blob_size

    result_line = trial_subprocess._result_line(WorkerResult(ok=True, payload=body_limit_payload["payload"]))

    assert len(json.dumps(body_limit_payload, sort_keys=True)) == trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS
    assert len(trial_subprocess.RESULT_PREFIX + json.dumps(body_limit_payload, sort_keys=True)) > (
        trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS
    )
    assert "trial worker result exceeded output limit" in result_line
    assert body_limit_payload["payload"]["blob"] not in result_line
    assert len(result_line) <= trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS


class FutureFake:
    def __init__(self, result_obj=None, raise_timeout: bool = False):
        self._result_obj = result_obj
        self._raise_timeout = raise_timeout
        self.cancel_called = False
        self.result_called_with_timeout = None

    def cancel(self) -> bool:
        self.cancel_called = True
        return True

    def result(self, timeout=None):
        self.result_called_with_timeout = timeout
        if self._raise_timeout:
            from concurrent.futures import TimeoutError

            raise TimeoutError()
        return self._result_obj


class ExecutorFake:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.submitted = []
        self._future = FutureFake()
        self.shutdown_called_with = None

    def set_future(self, fut: FutureFake) -> None:
        self._future = fut

    def submit(self, fn, *args, **kwargs):
        self.submitted.append((fn, args, kwargs))
        return self._future

    def shutdown(self, wait: bool = True, cancel_futures: bool = True) -> None:
        self.shutdown_called_with = (wait, cancel_futures)


class PopenFake:
    def __init__(
        self,
        calls: list[dict[str, object]],
        *,
        returncode: int = 0,
        stderr_text: str = "",
        result_payload: dict[str, object] | None = None,
        raise_timeout: bool = False,
        communicate_exception: Exception | None = None,
        pid: int = 43210,
    ) -> None:
        self.calls = calls
        self.returncode = returncode
        self.stderr_text = stderr_text
        self.result_payload = result_payload
        self.raise_timeout = raise_timeout
        self.communicate_exception = communicate_exception
        self.pid = pid
        self.killed = False
        self.wait_calls: list[dict[str, object]] = []
        self.communicate_calls: list[dict[str, object]] = []

    def __call__(self, args, *, stdin, stdout, stderr, text, env, start_new_session=False):
        call = {
            "args": args,
            "stdin": stdin,
            "stdout": stdout,
            "stderr": stderr,
            "text": text,
            "env": env,
            "start_new_session": start_new_session,
            "process": self,
        }
        self.calls.append(call)
        if self.stderr_text and hasattr(stderr, "write"):
            try:
                stderr.write(self.stderr_text)
            except TypeError:
                stderr.write(self.stderr_text.encode("utf-8"))
            stderr.flush()
        if self.result_payload is not None:
            result_path = env["WEBARCHIVER_WORKER_RESULT_PATH"]
            with open(result_path, "w", encoding="utf-8") as result_file:
                result_file.write("WEBARCHIVER_WORKER_RESULT\t" + __import__("json").dumps(self.result_payload) + "\n")
        return self

    def wait(self, timeout=None) -> int:
        self.wait_calls.append({"timeout": timeout, "killed": self.killed})
        if self.raise_timeout and not self.killed:
            import subprocess

            raise subprocess.TimeoutExpired(cmd=self.calls[-1]["args"], timeout=timeout)
        return self.returncode

    def communicate(self, input=None, timeout=None):
        self.communicate_calls.append({"input": input, "timeout": timeout, "killed": self.killed})
        self.calls[-1]["input"] = input
        self.calls[-1]["timeout"] = timeout
        if self.communicate_exception is not None and not self.killed:
            raise self.communicate_exception
        if self.raise_timeout and not self.killed:
            import subprocess

            raise subprocess.TimeoutExpired(cmd=self.calls[-1]["args"], timeout=timeout)
        return (None, self.stderr_text)

    def kill(self) -> None:
        self.killed = True


def _patch_trial_popen(monkeypatch, service_mod, popen_fake: PopenFake) -> None:
    def fail_run(*args, **kwargs):
        raise AssertionError("subprocess.run should not be called")

    monkeypatch.setattr(service_mod.subprocess, "Popen", popen_fake)
    monkeypatch.setattr(service_mod.subprocess, "run", fail_run)


def test_worker_execution_service_executes_capture_via_executor(monkeypatch) -> None:
    from webarchiver.worker.contracts import WorkerResult
    import webarchiver.worker.service as service_mod

    executor = ExecutorFake()
    executor.set_future(FutureFake(result_obj=WorkerResult(ok=True, payload={"x": 1})))
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: executor)

    svc = service_mod.WorkerExecutionService()
    req = CaptureRequest(url="https://example.com", script_id=2)
    res = svc.execute_capture(req)

    assert res.ok
    assert res.payload == {"x": 1}
    assert res.logs == [
        {
            "stage": "capture",
            "event": "worker_submitted",
            "worker": "process_pool",
            "timeout_seconds": svc.capture_timeout,
        },
        {
            "stage": "capture",
            "event": "worker_completed",
            "worker": "process_pool",
            "ok": True,
        },
    ]
    assert executor.submitted[0][0] is service_mod._execute_capture
    assert executor.submitted[0][1] == (req,)


def test_worker_capture_child_applies_configured_memory_budget(monkeypatch) -> None:
    from webarchiver.worker.contracts import WorkerResult
    import webarchiver.worker.service as service_mod

    applied: list[tuple[str, str, int]] = []

    class DbFake:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    db = DbFake()
    monkeypatch.setattr(service_mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(service_mod, "get_settings", lambda: SimpleNamespace(worker_memory_limit_mb=384))
    monkeypatch.setattr(
        service_mod,
        "worker_memory_limit_log",
        lambda stage, worker, memory_limit_mb: applied.append((stage, worker, memory_limit_mb))
        or {
            "stage": stage,
            "event": "memory_limit_configured",
            "worker": worker,
            "memory_limit_mb": memory_limit_mb,
            "enforced": True,
        },
        raising=False,
    )
    monkeypatch.setattr(service_mod, "run_capture", lambda db_arg, request: WorkerResult(ok=True, payload={}))

    result = service_mod._execute_capture(CaptureRequest(url="https://example.com", script_id=2))

    assert result.ok is True
    assert applied == [("capture", "process_pool", 384)]
    assert result.logs == [
        {
            "stage": "capture",
            "event": "memory_limit_configured",
            "worker": "process_pool",
            "memory_limit_mb": 384,
            "enforced": True,
        }
    ]
    assert db.closed is True


def test_worker_execution_service_executes_apply_schema_via_executor(monkeypatch) -> None:
    from webarchiver.worker.contracts import WorkerResult
    import webarchiver.worker.service as service_mod

    executor = ExecutorFake()
    executor.set_future(FutureFake(result_obj=WorkerResult(ok=True, payload={"y": 2})))
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: executor)

    svc = service_mod.WorkerExecutionService()
    req = ApplySchemaRequest(script_id=2)
    res = svc.execute_apply_schema(req)

    assert res.ok
    assert res.payload == {"y": 2}
    assert res.logs == [
        {
            "stage": "apply_schema",
            "event": "worker_submitted",
            "worker": "process_pool",
            "timeout_seconds": svc.apply_schema_timeout,
        },
        {
            "stage": "apply_schema",
            "event": "worker_completed",
            "worker": "process_pool",
            "ok": True,
        },
    ]
    assert executor.submitted[0][0] is service_mod._execute_apply_schema
    assert executor.submitted[0][1] == (req,)


@pytest.mark.parametrize("method_name", ["execute_capture", "execute_apply_schema"])
def test_worker_execution_service_timeout_cancels_and_returns_error(monkeypatch, method_name: str) -> None:
    import webarchiver.worker.service as service_mod

    executor = ExecutorFake()
    fut = FutureFake(raise_timeout=True)
    executor.set_future(fut)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: executor)

    svc = service_mod.WorkerExecutionService()
    if method_name == "execute_capture":
        req = CaptureRequest(url="https://example.com", script_id=2)
        res = svc.execute_capture(req)
    else:
        req = ApplySchemaRequest(script_id=2)
        res = svc.execute_apply_schema(req)

    assert not res.ok
    assert res.error is not None
    assert "timeout" in res.error.lower()
    assert fut.cancel_called
    assert res.logs[0]["event"] == "worker_submitted"
    assert res.logs[-1]["event"] == "worker_timeout"
    assert res.logs[-1]["cancel_requested"] is True


def test_worker_execution_service_shutdown_delegates_to_executor(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    executor = ExecutorFake()
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: executor)

    svc = service_mod.WorkerExecutionService()
    svc.shutdown(wait=False, cancel_futures=False)

    assert executor.shutdown_called_with == (False, False)


def test_worker_execution_service_context_manager_calls_shutdown(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    executor = ExecutorFake()
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: executor)

    with service_mod.WorkerExecutionService():
        pass

    assert executor.shutdown_called_with is not None


def test_trial_subprocess_env_includes_database_url_and_result_path() -> None:
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    env = service_mod._trial_subprocess_env(
        "postgresql+psycopg://trial@localhost/db",
        result_path="/tmp/result",
        memory_limit_mb=256,
    )

    assert env["WEBARCHIVER_DATABASE_URL"] == "postgresql+psycopg://trial@localhost/db"
    assert env[trial_subprocess.RESULT_PATH_ENV] == "/tmp/result"
    assert env["WEBARCHIVER_WORKER_MEMORY_LIMIT_MB"] == "256"


def test_trial_subprocess_env_does_not_inherit_privileged_or_secret_parent_values(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql+psycopg://main:secret@localhost/db")
    monkeypatch.setenv("WEBARCHIVER_ADMIN_TOKEN", "admin-secret")
    monkeypatch.setenv("PGPASSWORD", "postgres-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "cloud-secret")
    monkeypatch.setenv("RANDOM_SECRET", "random-secret")
    monkeypatch.setenv("PYTHONPATH", "/tmp/test-pythonpath")
    monkeypatch.setenv("PATH", "/tmp/test-bin")
    monkeypatch.setenv("LANG", "C.UTF-8")

    env = service_mod._trial_subprocess_env("postgresql+psycopg://trial@localhost/db", result_path="/tmp/result")

    assert env["WEBARCHIVER_DATABASE_URL"] == "postgresql+psycopg://trial@localhost/db"
    assert env[trial_subprocess.RESULT_PATH_ENV] == "/tmp/result"
    assert env["PYTHONPATH"] == "/tmp/test-pythonpath"
    assert env["PATH"] == "/tmp/test-bin"
    assert env["LANG"] == "C.UTF-8"
    assert "WEBARCHIVER_ADMIN_TOKEN" not in env
    assert "PGPASSWORD" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "RANDOM_SECRET" not in env


def test_parse_trial_worker_result_rejects_non_boolean_ok() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX + json.dumps({"ok": "false", "payload": {}, "error": None})
    )

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid ok value"


def test_parse_trial_worker_result_rejects_non_string_error() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX + json.dumps({"ok": False, "payload": {}, "error": {"detail": "boom"}})
    )

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_parse_trial_worker_result_rejects_non_dict_payload() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX + json.dumps({"ok": True, "payload": ["capture_id", 7], "error": None})
    )

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_parse_trial_worker_result_rejects_extra_top_level_keys() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX
        + json.dumps({"ok": True, "payload": {}, "error": None, "extra": "ignored"})
    )

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_parse_trial_worker_result_preserves_structured_logs() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX
        + json.dumps(
            {
                "ok": True,
                "payload": {},
                "error": None,
                "logs": [{"stage": "trial_capture", "event": "worker_side_completed", "ok": True}],
            }
        )
    )

    assert result.ok is True
    assert result.logs == [{"stage": "trial_capture", "event": "worker_side_completed", "ok": True}]


def test_worker_execution_service_executes_trial_capture_via_sanitized_subprocess(monkeypatch) -> None:
    import json
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload={"ok": True, "payload": {"capture_id": 7}, "error": None})

    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql+psycopg://main@localhost/db")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    executor = ExecutorFake()
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: executor)

    svc = service_mod.WorkerExecutionService()
    request = _trial_capture_request()

    result = svc.execute_trial_capture(request)

    assert result.ok is True
    assert result.payload == {}
    assert result.logs == [
        {
            "stage": "trial_capture",
            "event": "worker_started",
            "worker": "subprocess",
            "timeout_seconds": svc.capture_timeout,
        },
        {
            "stage": "trial_capture",
            "event": "worker_completed",
            "worker": "subprocess",
            "returncode": 0,
            "ok": True,
        },
    ]
    assert calls[0]["text"] is True
    assert calls[0]["stdin"] == subprocess.PIPE
    assert calls[0]["stdout"] == subprocess.DEVNULL
    assert calls[0]["stderr"] != subprocess.PIPE
    assert hasattr(calls[0]["stderr"], "write")
    assert calls[0]["start_new_session"] is True
    assert calls[0]["timeout"] == svc.capture_timeout
    assert calls[0]["args"][0] == service_mod.sys.executable
    assert calls[0]["args"][1:] == ["-m", "webarchiver.worker.trial_subprocess"]
    assert calls[0]["env"]["WEBARCHIVER_DATABASE_URL"] == "postgresql+psycopg://trial@localhost/db"
    assert calls[0]["env"]["WEBARCHIVER_WORKER_MEMORY_LIMIT_MB"] == str(svc.memory_limit_mb)
    assert calls[0]["env"][trial_subprocess.RESULT_PATH_ENV]
    assert "postgresql+psycopg://trial@localhost/db" not in calls[0]["args"]
    submitted_payload = json.loads(calls[0]["input"])
    assert submitted_payload["trial_database_url"] == "postgresql+psycopg://trial@localhost/db"
    assert submitted_payload["package_script_id"] == 10
    assert submitted_payload["script_id_by_path"] == {TRIAL_SCRIPT_PATH: 42}
    assert "script_path" not in submitted_payload
    assert "script_id" not in submitted_payload


def test_worker_execution_service_trial_capture_drops_untrusted_payload_fields(monkeypatch) -> None:
    import base64
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    encoded_secret = base64.b64encode(trial_database_url.encode("utf-8")).decode("ascii")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {
                "capture_kind": "get",
                "capture_id": 7,
                "encoded_debug_url": encoded_secret,
                "nested": {"also_untrusted": encoded_secret},
            },
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert encoded_secret not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_untrusted_capture_kind(monkeypatch) -> None:
    import base64
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    encoded_secret = base64.b64encode(trial_database_url.encode("utf-8")).decode("ascii")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {"capture_kind": encoded_secret, "capture_id": 7},
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert encoded_secret not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_untrusted_capture_id(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    encoded_secret_id = int.from_bytes(b"postgresql+psycopg://trial:secret@localhost/db", "big")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {"capture_kind": "get", "capture_id": encoded_secret_id},
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url="postgresql+psycopg://trial:secret@localhost/db")
    )

    assert result.ok is True
    assert result.payload == {}
    assert str(encoded_secret_id) not in repr(result.payload)


def test_worker_execution_service_trial_capture_returns_worker_result_for_unserializable_request_extra(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    calls: list[object] = []

    def fake_process_runner(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("subprocess should not be launched")

    monkeypatch.setattr(service_mod.subprocess, "Popen", fake_process_runner)
    monkeypatch.setattr(service_mod.subprocess, "run", fake_process_runner)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url, extra={"bad": object()})
    )

    assert result.ok is False
    assert result.error is not None
    assert "serializable" in result.error or "not JSON serializable" in result.error
    assert trial_database_url not in result.error
    assert calls == []


def test_worker_execution_service_trial_capture_returns_worker_result_for_communicate_broken_pipe(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, communicate_exception=BrokenPipeError("closed"))
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert "closed" in result.error or "broken pipe" in result.error.lower()
    assert trial_database_url not in result.error
    assert popen_fake.killed is True
    assert any(call["killed"] is True for call in popen_fake.communicate_calls + popen_fake.wait_calls)


def test_worker_execution_service_trial_capture_returns_worker_result_for_communicate_oserror(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, communicate_exception=OSError("send failed"))
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert "send failed" in result.error
    assert trial_database_url not in result.error
    assert popen_fake.killed is True
    assert any(call["killed"] is True for call in popen_fake.communicate_calls + popen_fake.wait_calls)
    assert not service_mod.os.path.exists(calls[0]["env"][trial_subprocess.RESULT_PATH_ENV])


def test_worker_execution_service_trial_capture_returns_worker_result_for_popen_startup_failure(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    result_paths: list[str] = []

    def fake_popen(*args, **kwargs):
        result_paths.append(kwargs["env"][trial_subprocess.RESULT_PATH_ENV])
        raise OSError("startup failed")

    def fail_run(*args, **kwargs):
        raise AssertionError("subprocess.run should not be called")

    monkeypatch.setattr(service_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(service_mod.subprocess, "run", fail_run)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert "startup failed" in result.error
    assert trial_database_url not in result.error
    assert result_paths
    assert not service_mod.os.path.exists(result_paths[0])


def test_worker_execution_service_trial_capture_timeout_returns_error(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, raise_timeout=True)
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture timeout"
    assert result.logs[0]["event"] == "worker_started"
    assert result.logs[-1]["event"] == "worker_timeout"
    assert result.logs[-1]["worker"] == "subprocess"
    assert result.logs[-1]["kill_requested"] is True
    assert popen_fake.killed is True
    assert popen_fake.communicate_calls[0]["timeout"] == svc.capture_timeout
    assert any(call["killed"] is True for call in popen_fake.communicate_calls[1:] + popen_fake.wait_calls)


def test_worker_execution_service_trial_capture_timeout_kills_process_group_when_available(monkeypatch) -> None:
    import signal
    import webarchiver.worker.service as service_mod

    calls: list[dict[str, object]] = []
    killpg_calls: list[tuple[int, int]] = []
    popen_fake = PopenFake(calls, raise_timeout=True, pid=98765)
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    def fake_killpg(pid, sig):
        killpg_calls.append((pid, sig))
        popen_fake.killed = True

    monkeypatch.setattr(service_mod.os, "killpg", fake_killpg)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture timeout"
    assert killpg_calls == [(98765, signal.SIGKILL)]
    assert any(call["killed"] is True for call in popen_fake.communicate_calls[1:] + popen_fake.wait_calls)


def test_worker_execution_service_trial_capture_nonzero_exit_returns_generic_error(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text="boom\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture worker failed"


def test_worker_execution_service_trial_capture_drops_trial_database_url_from_stderr(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text=f"connection failed for {trial_database_url}\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert trial_database_url not in result.error


def test_worker_execution_service_trial_capture_nonzero_stderr_is_bounded_and_redacted(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        returncode=2,
        stderr_text=f"connection failed for {trial_database_url}\n" + "x" * (service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS + 10),
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error == "trial capture worker failed"
    assert trial_database_url not in result.error
    assert "[truncated]" not in result.error


def test_worker_execution_service_trial_capture_redacts_stderr_before_truncating_boundary_secret(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:boundary-secret@localhost/db"
    prefix = "x" * (service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS - 8)
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        returncode=2,
        stderr_text=prefix + trial_database_url + "\nmore stderr after the secret",
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error == "trial capture worker failed"
    assert "trial:boundary-secret" not in result.error
    assert trial_database_url not in result.error
    assert "[truncated]" not in result.error


def test_read_trial_worker_stderr_drops_partial_database_url_at_raw_read_boundary() -> None:
    from tempfile import TemporaryFile

    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:boundary-secret@localhost/db"
    limit = service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS
    stderr_text = (
        ("A" * 100)
        + trial_database_url
        + ("B" * (limit - 100 - len(trial_database_url) - 10))
        + trial_database_url[:35]
    )

    with TemporaryFile(mode="w+t", encoding="utf-8") as stderr_file:
        stderr_file.write(stderr_text)
        output = service_mod._read_trial_worker_stderr(stderr_file, trial_database_url)

    assert service_mod.TRIAL_DATABASE_URL_REDACTION in output
    assert "boundary" not in output
    assert trial_database_url not in output
    assert "[truncated]" in output


def test_read_trial_worker_stderr_handles_invalid_utf8_bytes_without_raising() -> None:
    from tempfile import TemporaryFile

    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:boundary-secret@localhost/db"
    stderr_bytes = b"invalid:\xff\xfe\n" + (b"x" * (service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS + 10))

    with TemporaryFile(mode="w+b") as stderr_file:
        stderr_file.write(stderr_bytes)
        output = service_mod._read_trial_worker_stderr(stderr_file, trial_database_url)

    assert isinstance(output, str)
    assert "\ufffd" in output
    assert "[truncated]" in output
    assert len(output) <= service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS + len("\n... [truncated]")


def test_read_trial_worker_stderr_removes_partial_database_url_prefix_before_tail() -> None:
    from tempfile import TemporaryFile

    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:boundary-secret@localhost/db"
    stderr_text = "prefix " + trial_database_url[:35] + "TAIL"

    with TemporaryFile(mode="w+t", encoding="utf-8") as stderr_file:
        stderr_file.write(stderr_text)
        output = service_mod._read_trial_worker_stderr(stderr_file, trial_database_url)

    assert "boundary" not in output
    assert "postgresql+psycopg://trial:" not in output
    assert trial_database_url not in output


def test_worker_execution_service_trial_capture_drops_trial_database_url_from_worker_error(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    worker_error = f"runtime error connecting to {trial_database_url}"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload={"ok": False, "payload": None, "error": worker_error})
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert trial_database_url not in result.error


def test_worker_execution_service_trial_capture_drops_script_controlled_worker_error(monkeypatch) -> None:
    import base64
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    encoded_secret = base64.b64encode(trial_database_url.encode("utf-8")).decode("ascii")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={"ok": False, "payload": None, "error": f"script failure {encoded_secret}"},
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert encoded_secret not in result.error


def test_worker_execution_service_trial_capture_drops_script_controlled_stderr(monkeypatch) -> None:
    import base64
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    encoded_secret = base64.b64encode(trial_database_url.encode("utf-8")).decode("ascii")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text=f"script stderr {encoded_secret}\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert encoded_secret not in result.error


def test_worker_execution_service_trial_capture_drops_trial_database_url_from_worker_payload(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {
                "capture_id": 7,
                "debug_url": trial_database_url,
                "nested": {
                    "message": f"connected to {trial_database_url}",
                    "list": ["safe", trial_database_url, {"again": trial_database_url}],
                },
                "count": 3,
                "flag": True,
            },
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert trial_database_url not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_partial_trial_database_url_from_worker_error(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    worker_error = "runtime error connecting to " + trial_database_url[:35] + "TAIL"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload={"ok": False, "payload": None, "error": worker_error})
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert "trial:secret" not in result.error
    assert "postgresql+psycopg://trial:" not in result.error
    assert trial_database_url not in result.error


def test_worker_execution_service_trial_capture_drops_scheme_stripped_database_url_fragments(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {
                "capture_id": 7,
                "dsn_without_scheme": "trial:secret@localhost/db",
                "password_only": "secret",
                "nested": {"userinfo": "trial:secret"},
            },
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert "trial:secret" not in repr(result.payload)
    assert "secret" not in repr(result.payload)
    assert "localhost/db" not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_scheme_stripped_database_url_from_stderr(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text="dsn trial:secret@localhost/db failed\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert "trial:secret" not in result.error
    assert "secret" not in result.error
    assert "localhost/db" not in result.error


def test_worker_execution_service_trial_capture_drops_decoded_database_url_fragments(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:SUPERSECRET%40TAIL@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {
                "capture_id": 7,
                "decoded_suffix": "SUPERSECRET@TAIL@localhost/db",
                "decoded_password_prefix": "SUPERSECRET",
                "decoded_password_inner": "SECRET",
                "decoded_password_middle": "SECRET@TAIL",
                "decoded_password_tail": "TAIL",
            },
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert "SUPERSECRET" not in repr(result.payload)
    assert "SECRET@TAIL" not in repr(result.payload)
    assert "TAIL@localhost/db" not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_decoded_database_url_fragments_from_stderr(
    monkeypatch,
) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:SUPERSECRET%40TAIL@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text="dsn SUPERSECRET@TAIL@localhost/db failed\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert "SUPERSECRET" not in result.error
    assert "TAIL@localhost/db" not in result.error


def test_worker_execution_service_trial_capture_ignores_noisy_stdout_and_reads_result_file(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload={"ok": True, "payload": {"capture_id": 7}, "error": None})
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is True
    assert result.payload == {}
    assert result.error is None
    assert calls[0]["stdout"] == service_mod.subprocess.DEVNULL


def test_worker_execution_service_trial_capture_reads_full_prefixed_result_line(monkeypatch) -> None:
    import json
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    result_payload = {"ok": True, "payload": {"capture_id": 7, "blob": ""}, "error": None}
    empty_body = json.dumps(result_payload)
    blob_size = trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS - len(trial_subprocess.RESULT_PREFIX) - len(empty_body)
    result_payload["payload"]["blob"] = "x" * blob_size
    result_body = json.dumps(result_payload)
    assert len(trial_subprocess.RESULT_PREFIX + result_body) == trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload=result_payload)
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is True
    assert result.payload == {}
    assert result.error is None


def test_read_trial_worker_result_file_rejects_oversized_file_with_valid_prefix(tmp_path) -> None:
    import json
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    result_path = tmp_path / "oversized-result.jsonl"
    valid_line = trial_subprocess.RESULT_PREFIX + json.dumps({"ok": True, "payload": {"capture_id": 7}, "error": None}) + "\n"
    result_path.write_text(valid_line + ("x" * trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS), encoding="utf-8")

    result = service_mod._read_trial_worker_result_file(str(result_path))

    assert result.ok is False
    assert result.error == "trial capture worker result exceeded output limit"


@pytest.mark.parametrize(
    "result_text",
    [
        'garbage\nWEBARCHIVER_WORKER_RESULT\t{"ok": true, "payload": {"capture_id": 7}, "error": null}\n',
        'WEBARCHIVER_WORKER_RESULT\t{"ok": true, "payload": {"capture_id": 7}, "error": null}\ngarbage\n',
        (
            'WEBARCHIVER_WORKER_RESULT\t{"ok": false, "payload": null, "error": "first"}\n'
            'WEBARCHIVER_WORKER_RESULT\t{"ok": true, "payload": {"capture_id": 7}, "error": null}\n'
        ),
    ],
)
def test_read_trial_worker_result_file_rejects_extra_content_or_multiple_results(tmp_path, result_text: str) -> None:
    import webarchiver.worker.service as service_mod

    result_path = tmp_path / "malformed-result.jsonl"
    result_path.write_text(result_text, encoding="utf-8")

    result = service_mod._read_trial_worker_result_file(str(result_path))

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_read_trial_worker_result_file_rejects_non_regular_file_before_opening(monkeypatch, tmp_path) -> None:
    import os
    import webarchiver.worker.service as service_mod

    result_path = tmp_path / "worker-result-fifo"
    os.mkfifo(result_path)

    def fail_open(*args, **kwargs):
        raise AssertionError("FIFO should be rejected before opening")

    monkeypatch.setattr("builtins.open", fail_open)

    result = service_mod._read_trial_worker_result_file(str(result_path))

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_worker_execution_service_trial_capture_timeout_returns_error_when_kill_races(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    class RacingKillPopenFake(PopenFake):
        def kill(self) -> None:
            raise ProcessLookupError("process already exited")

    calls: list[dict[str, object]] = []
    popen_fake = RacingKillPopenFake(calls, raise_timeout=True)
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod.os, "killpg", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError("group gone")))
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture timeout"


def test_settings_worker_limits_are_positive() -> None:
    from webarchiver.settings import Settings

    with pytest.raises(ValidationError):
        Settings(worker_max_processes=0)
    with pytest.raises(ValidationError):
        Settings(worker_capture_timeout_seconds=0.0)
    with pytest.raises(ValidationError):
        Settings(worker_apply_schema_timeout_seconds=-1.0)
    with pytest.raises(ValidationError):
        Settings(worker_memory_limit_mb=0)


def test_settings_require_trial_database_url_when_hard_trial_isolation_enabled() -> None:
    from webarchiver.settings import Settings

    with pytest.raises(ValidationError) as excinfo:
        Settings(enable_trial_db_role_isolation=True, trial_database_url=None)

    assert "trial_database_url is required when enable_trial_db_role_isolation is true" in str(excinfo.value)


def test_settings_rejects_blank_trial_database_url_when_hard_trial_isolation_enabled() -> None:
    from webarchiver.settings import Settings

    with pytest.raises(ValidationError) as excinfo:
        Settings(enable_trial_db_role_isolation=True, trial_database_url="   ")

    assert "trial_database_url is required when enable_trial_db_role_isolation is true" in str(excinfo.value)


def test_settings_accept_trial_database_url_and_role_name_for_hard_trial_isolation() -> None:
    from webarchiver.settings import Settings

    settings = Settings(
        enable_trial_db_role_isolation=True,
        trial_database_url="postgresql+psycopg://webarchiver_trial:secret@localhost:5432/webarchiver",
        trial_db_role_name="webarchiver_trial",
    )

    assert settings.enable_trial_db_role_isolation is True
    assert settings.trial_database_url == "postgresql+psycopg://webarchiver_trial:secret@localhost:5432/webarchiver"
    assert settings.trial_db_role_name == "webarchiver_trial"
