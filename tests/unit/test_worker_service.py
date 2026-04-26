from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest
from webarchiver.worker.runtime import run_apply_schema, run_capture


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
        return {"capture": "ok"}

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )
    session = SessionMock(script=_make_script())
    request = CaptureRequest(url="https://example.com", script_id=3, extra={"custom": "value"})
    result = run_capture(session, request)

    assert result.ok
    assert result.payload == {"capture": "ok"}
    assert captured[0]["custom"] == "value"
    assert captured[0]["workspace_id"] == 0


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
        extra={"workspace_id": 99, "script_id": 77, "url": "https://override", "extra": "keep"},
    )
    result = run_capture(session, request)

    assert result.ok
    assert called_args[0]["workspace_id"] == 0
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
    def apply_schema(workspace_id: int, script_id: int) -> dict[str, object]:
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


def test_run_trial_capture_uses_resolved_script_path_without_db_script_lookup(monkeypatch) -> None:
    from webarchiver.worker.contracts import TrialCaptureRequest
    from webarchiver.worker.runtime import run_trial_capture

    captured: list[dict[str, object]] = []

    def capture_url(**kwargs: object) -> dict[str, object]:
        captured.append(kwargs)
        return {"capture_kind": "get", "capture_id": 17}

    loaded_paths: list[str] = []
    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: loaded_paths.append(path) or SimpleNamespace(capture_url=capture_url),
    )

    result = run_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url="postgresql+psycopg://trial@localhost/db",
            extra={"custom": "value"},
        )
    )

    assert result.ok is True
    assert result.payload == {"capture_kind": "get", "capture_id": 17}
    assert loaded_paths == ["/scripts/10/capture.py"]
    assert captured == [
        {
            "workspace_id": 0,
            "script_id": 42,
            "url": "https://example.com/a",
            "custom": "value",
        }
    ]


def test_run_trial_capture_binds_and_resets_trial_schema(monkeypatch) -> None:
    from webarchiver.worker.contracts import TrialCaptureRequest
    from webarchiver.worker.runtime import run_trial_capture

    calls: list[tuple[str, object]] = []
    token = object()
    monkeypatch.setattr("webarchiver.worker.runtime.bind_trial_schema", lambda schema: calls.append(("bind", schema)) or token)
    monkeypatch.setattr("webarchiver.worker.runtime.reset_trial_schema", lambda value: calls.append(("reset", value)))
    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=lambda **kwargs: {"capture_kind": "get", "capture_id": 2}),
    )

    result = run_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        )
    )

    assert result.ok is True
    assert calls == [("bind", "trial_pkg_5_run_9"), ("reset", token)]


def test_run_trial_capture_filters_reserved_extra_keys(monkeypatch) -> None:
    from webarchiver.worker.contracts import TrialCaptureRequest
    from webarchiver.worker.runtime import run_trial_capture

    captured: list[dict[str, object]] = []
    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=lambda **kwargs: captured.append(kwargs) or {"capture_kind": "get", "capture_id": 5}),
    )

    result = run_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url="postgresql+psycopg://trial@localhost/db",
            extra={"workspace_id": 99, "script_id": 100, "url": "https://override", "kept": "yes"},
        )
    )

    assert result.ok is True
    assert captured[0]["workspace_id"] == 0
    assert captured[0]["script_id"] == 42
    assert captured[0]["url"] == "https://example.com/a"
    assert captured[0]["kept"] == "yes"


def test_run_trial_capture_returns_failed_result_on_exception(monkeypatch) -> None:
    from webarchiver.worker.contracts import TrialCaptureRequest
    from webarchiver.worker.runtime import run_trial_capture

    def capture_url(**kwargs: object) -> dict[str, object]:
        raise RuntimeError("permission denied for table urls")

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )

    result = run_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        )
    )

    assert result.ok is False
    assert result.error is not None
    assert "permission denied for table urls" in result.error


def test_run_trial_capture_rejects_unsafe_schema_name_as_worker_result(monkeypatch) -> None:
    from webarchiver.worker.contracts import TrialCaptureRequest
    from webarchiver.worker.runtime import run_trial_capture

    loaded_paths: list[str] = []
    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: loaded_paths.append(path) or SimpleNamespace(capture_url=lambda **kwargs: {}),
    )

    result = run_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_1_run_1;DROP",
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        )
    )

    assert result.ok is False
    assert result.error is not None
    assert "Unsafe SQL identifier" in result.error
    assert loaded_paths == []


def test_run_trial_capture_resets_trial_schema_when_capture_raises(monkeypatch) -> None:
    from webarchiver.worker.contracts import TrialCaptureRequest
    from webarchiver.worker.runtime import run_trial_capture

    schema = "trial_pkg_5_run_9"
    calls: list[tuple[str, object]] = []
    token = object()
    monkeypatch.setattr("webarchiver.worker.runtime.bind_trial_schema", lambda value: calls.append(("bind", value)) or token)
    monkeypatch.setattr("webarchiver.worker.runtime.reset_trial_schema", lambda value: calls.append(("reset", value)))

    def capture_url(**kwargs: object) -> dict[str, object]:
        raise RuntimeError("permission denied for table urls")

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )

    result = run_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name=schema,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        )
    )

    assert result.ok is False
    assert result.error is not None
    assert "permission denied for table urls" in result.error
    assert calls == [("bind", schema), ("reset", token)]


def test_trial_subprocess_main_emits_prefixed_worker_result(monkeypatch, capsys) -> None:
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    request_payload = {
        "url": "https://example.com/a",
        "script_id": 42,
        "script_path": "/scripts/10/capture.py",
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
    assert executor.submitted[0][0] is service_mod._execute_capture
    assert executor.submitted[0][1] == (req,)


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

    with service_mod.WorkerExecutionService() as _svc:
        pass

    assert executor.shutdown_called_with is not None


def test_worker_execution_service_executes_trial_capture_via_sanitized_subprocess(monkeypatch) -> None:
    import json
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker.contracts import TrialCaptureRequest

    calls: list[dict[str, object]] = []

    def fake_run(args, *, input, text, stdout, stderr, timeout, env, check):
        calls.append(
            {
                "args": args,
                "input": input,
                "text": text,
                "stdout": stdout,
                "stderr": stderr,
                "timeout": timeout,
                "env": env,
                "check": check,
            }
        )
        stdout.write(service_mod.TRIAL_RESULT_PREFIX + json.dumps({"ok": True, "payload": {"capture_id": 7}, "error": None}) + "\n")
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
        )

    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql+psycopg://main@localhost/db")
    monkeypatch.setattr(service_mod.subprocess, "run", fake_run)
    executor = ExecutorFake()
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: executor)

    svc = service_mod.WorkerExecutionService()
    request = TrialCaptureRequest(
        url="https://example.com/a",
        script_id=42,
        script_path="/scripts/10/capture.py",
        trial_schema_name="trial_pkg_5_run_9",
        trial_database_url="postgresql+psycopg://trial@localhost/db",
    )

    result = svc.execute_trial_capture(request)

    assert result.ok is True
    assert result.payload == {"capture_id": 7}
    assert calls[0]["text"] is True
    assert calls[0]["stdout"] is not None
    assert calls[0]["stderr"] is not None
    assert calls[0]["check"] is False
    assert calls[0]["timeout"] == svc.capture_timeout
    assert calls[0]["args"][0] == service_mod.sys.executable
    assert calls[0]["args"][1:] == ["-m", "webarchiver.worker.trial_subprocess"]
    assert calls[0]["env"]["WEBARCHIVER_DATABASE_URL"] == "postgresql+psycopg://trial@localhost/db"
    assert "postgresql+psycopg://trial@localhost/db" not in calls[0]["args"]
    submitted_payload = json.loads(calls[0]["input"])
    assert submitted_payload["trial_database_url"] == "postgresql+psycopg://trial@localhost/db"
    assert submitted_payload["script_path"] == "/scripts/10/capture.py"


def test_worker_execution_service_trial_capture_returns_worker_result_for_unserializable_request_extra(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod
    from webarchiver.worker.contracts import TrialCaptureRequest

    calls: list[object] = []

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("subprocess.run should not be called")

    monkeypatch.setattr(service_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url=trial_database_url,
            extra={"bad": object()},
        )
    )

    assert result.ok is False
    assert result.error is not None
    assert "serializable" in result.error or "not JSON serializable" in result.error
    assert trial_database_url not in result.error
    assert calls == []


def test_worker_execution_service_trial_capture_timeout_returns_error(monkeypatch) -> None:
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker.contracts import TrialCaptureRequest

    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=["python"], timeout=30.0)

    monkeypatch.setattr(service_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        )
    )

    assert result.ok is False
    assert result.error == "trial capture timeout"


def test_worker_execution_service_trial_capture_nonzero_exit_returns_stderr(monkeypatch) -> None:
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker.contracts import TrialCaptureRequest

    def fake_run(*args, stderr, **kwargs):
        stderr.write("boom\n")
        return subprocess.CompletedProcess(args=["python"], returncode=2)

    monkeypatch.setattr(service_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        )
    )

    assert result.ok is False
    assert result.error == "boom"


def test_worker_execution_service_trial_capture_redacts_trial_database_url_from_stderr(monkeypatch) -> None:
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker.contracts import TrialCaptureRequest

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    def fake_run(*args, stderr, **kwargs):
        stderr.write(f"connection failed for {trial_database_url}\n")
        return subprocess.CompletedProcess(args=["python"], returncode=2)

    monkeypatch.setattr(service_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url=trial_database_url,
        )
    )

    assert result.ok is False
    assert result.error == "connection failed for [REDACTED_TRIAL_DATABASE_URL]"
    assert trial_database_url not in result.error


def test_worker_execution_service_trial_capture_nonzero_stderr_is_bounded_and_redacted(monkeypatch) -> None:
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker.contracts import TrialCaptureRequest

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"

    def fake_run(*args, stderr, **kwargs):
        stderr.write(f"connection failed for {trial_database_url}\n")
        stderr.write("x" * (service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS + 10))
        return subprocess.CompletedProcess(args=["python"], returncode=2)

    monkeypatch.setattr(service_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url=trial_database_url,
        )
    )

    assert result.ok is False
    assert result.error is not None
    assert "[REDACTED_TRIAL_DATABASE_URL]" in result.error
    assert trial_database_url not in result.error
    assert "[truncated]" in result.error


def test_worker_execution_service_trial_capture_redacts_trial_database_url_from_worker_error(monkeypatch) -> None:
    import json
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker.contracts import TrialCaptureRequest

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    worker_error = f"runtime error connecting to {trial_database_url}"
    def fake_run(*args, stdout, **kwargs):
        stdout.write(service_mod.TRIAL_RESULT_PREFIX + json.dumps({"ok": False, "payload": None, "error": worker_error}) + "\n")
        return subprocess.CompletedProcess(args=["python"], returncode=0)

    monkeypatch.setattr(service_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url=trial_database_url,
        )
    )

    assert result.ok is False
    assert result.error == "runtime error connecting to [REDACTED_TRIAL_DATABASE_URL]"
    assert trial_database_url not in result.error


def test_worker_execution_service_trial_capture_parses_prefixed_result_with_stdout_noise(monkeypatch) -> None:
    import json
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker.contracts import TrialCaptureRequest

    def fake_run(*args, stdout, **kwargs):
        stdout.write(
            "debug before\n"
            + service_mod.TRIAL_RESULT_PREFIX
            + json.dumps({"ok": True, "payload": {"capture_id": 7}, "error": None})
            + "\n"
            + "debug after\n"
        )
        return subprocess.CompletedProcess(args=["python"], returncode=0)

    monkeypatch.setattr(service_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(service_mod, "ProcessPoolExecutor", lambda **kwargs: ExecutorFake())

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        TrialCaptureRequest(
            url="https://example.com/a",
            script_id=42,
            script_path="/scripts/10/capture.py",
            trial_schema_name="trial_pkg_5_run_9",
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        )
    )

    assert result.ok is True
    assert result.payload == {"capture_id": 7}
    assert result.error is None


def test_settings_worker_limits_are_positive() -> None:
    from webarchiver.settings import Settings

    with pytest.raises(ValidationError):
        Settings(worker_max_processes=0)
    with pytest.raises(ValidationError):
        Settings(worker_capture_timeout_seconds=0.0)
    with pytest.raises(ValidationError):
        Settings(worker_apply_schema_timeout_seconds=-1.0)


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
