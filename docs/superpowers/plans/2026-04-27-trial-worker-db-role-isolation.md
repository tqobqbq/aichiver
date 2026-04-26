# Trial Worker DB Role Isolation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run unreviewed route-package trial capture code in a subprocess whose project database path is a restricted PostgreSQL trial role bound to the trial schema.

**Architecture:** Keep trusted active package execution unchanged. For trial packages, the control plane resolves the package router and script metadata with the normal database role, ensures the trial schema and grants, then launches a one-shot worker subprocess with `WEBARCHIVER_DATABASE_URL` overridden to the restricted trial URL before DB/session modules are imported in the child. The child binds the trial schema context and executes only the selected script path, so script-internal `SessionLocal()` calls use the restricted role and trial search path.

**Tech Stack:** Python 3.11+, SQLAlchemy 2.x ORM, Pydantic Settings v2, PostgreSQL schema/grant semantics, subprocess worker execution, pytest.

---

## File Structure

- Modify `src/webarchiver/settings.py` to add hard trial DB isolation settings and validation.
- Modify `src/webarchiver/db/session.py` to expose an explicit database URL session factory helper while keeping `SessionLocal()` behavior unchanged.
- Modify `src/webarchiver/worker/contracts.py` to add `TrialCaptureRequest`.
- Modify `src/webarchiver/worker/runtime.py` to add a trial capture runtime that uses a resolved `script_path` and binds trial schema context.
- Create `src/webarchiver/worker/trial_subprocess.py` as the JSON/stdin subprocess entrypoint for trial capture execution.
- Modify `src/webarchiver/worker/service.py` to launch the trial subprocess with the trial URL replacing `WEBARCHIVER_DATABASE_URL`, parse structured worker results, and preserve existing active capture/apply-schema worker behavior.
- Modify `src/webarchiver/route_packages/trial_staging.py` to grant per-trial-schema privileges to an existing restricted PostgreSQL role.
- Modify `src/webarchiver/route_packages/service.py` to call the grant helper when `trial_db_role_name` is configured.
- Modify `src/webarchiver/script_service.py` to delegate trial route-package capture to the worker subprocess when hard isolation is enabled and preserve current in-process trial behavior when disabled.
- Create `tests/unit/test_db_session.py` for explicit database URL session factory coverage.
- Modify `tests/unit/test_worker_service.py` for settings, trial runtime, trial subprocess, and worker service tests.
- Modify `tests/unit/test_route_package_trial_staging.py` for grant SQL tests and optional PostgreSQL permission enforcement.
- Modify `tests/unit/test_route_package_service.py` for grant invocation tests.
- Modify `tests/unit/test_script_service.py` for hard-isolation delegation tests.
- Modify `tests/unit/test_script_first_architecture_doc.py`, `tests/unit/test_operator_quickstart_doc.py`, and `tests/unit/test_script_authoring_doc.py` for documentation assertions.
- Modify `docs/security.md`, `docs/architecture.md`, `docs/script-authoring.md`, and `docs/operator-quickstart.md` to document the hard isolation mode and remaining non-goals.

## Scope Boundaries

This plan implements database write isolation for route-package trial capture execution only. It does not add container sandboxing, network egress policy, row-level promotion, durable worker job tables, artifact namespace migration, or restrictions on reviewed/active package capability.

---

### Task 1: Settings And Explicit DB Session Factory

**Files:**
- Modify: `src/webarchiver/settings.py`
- Modify: `src/webarchiver/db/session.py`
- Create: `tests/unit/test_db_session.py`
- Modify: `tests/unit/test_worker_service.py`

- [ ] **Step 1: Write failing settings validation tests**

Append these tests to `tests/unit/test_worker_service.py`:

```python
def test_settings_require_trial_database_url_when_hard_trial_isolation_enabled() -> None:
    from webarchiver.settings import Settings

    with pytest.raises(ValidationError) as excinfo:
        Settings(enable_trial_db_role_isolation=True, trial_database_url=None)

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
```

- [ ] **Step 2: Write failing explicit session factory test**

Create `tests/unit/test_db_session.py`:

```python
from webarchiver.db.session import build_session_factory


def test_build_session_factory_uses_explicit_database_url() -> None:
    engine, factory = build_session_factory("sqlite+pysqlite:///:memory:")
    db = factory()
    try:
        assert str(engine.url) == "sqlite+pysqlite:///:memory:"
        assert db.get_bind() is engine
    finally:
        db.close()
        engine.dispose()
```

- [ ] **Step 3: Run focused tests to verify they fail**

Run:

```bash
pytest tests/unit/test_worker_service.py::test_settings_require_trial_database_url_when_hard_trial_isolation_enabled tests/unit/test_worker_service.py::test_settings_accept_trial_database_url_and_role_name_for_hard_trial_isolation tests/unit/test_db_session.py -v
```

Expected: FAIL because `Settings` has no trial isolation fields and `build_session_factory` is not defined.

- [ ] **Step 4: Add settings fields and validation**

Modify `src/webarchiver/settings.py` imports and class body:

```python
from pydantic import Field, model_validator
```

Add these fields after `database_url`:

```python
    trial_database_url: str | None = None
    enable_trial_db_role_isolation: bool = False
    trial_db_role_name: str | None = None
```

Add this method inside `Settings` after the worker timeout fields:

```python
    @model_validator(mode="after")
    def _validate_trial_db_role_isolation(self) -> "Settings":
        if self.enable_trial_db_role_isolation and not self.trial_database_url:
            raise ValueError("trial_database_url is required when enable_trial_db_role_isolation is true")
        return self
```

- [ ] **Step 5: Add explicit database URL session factory helper**

Modify `src/webarchiver/db/session.py` so the global engine uses the new helper:

```python
def build_session_factory(database_url: str) -> tuple[Engine, sessionmaker[TrialAwareSession]]:
    explicit_engine = create_engine(database_url, future=True)
    factory = sessionmaker(
        bind=explicit_engine,
        class_=TrialAwareSession,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    return explicit_engine, factory


settings = get_settings()
engine, _SessionFactory = build_session_factory(settings.database_url)
```

Remove the old direct `engine = create_engine(...)` and `_SessionFactory = sessionmaker(...)` block.

- [ ] **Step 6: Run focused tests to verify they pass**

Run:

```bash
pytest tests/unit/test_worker_service.py::test_settings_require_trial_database_url_when_hard_trial_isolation_enabled tests/unit/test_worker_service.py::test_settings_accept_trial_database_url_and_role_name_for_hard_trial_isolation tests/unit/test_db_session.py -v
```

Expected: PASS.

- [ ] **Step 7: Run existing worker settings regression**

Run:

```bash
pytest tests/unit/test_worker_service.py::test_settings_worker_limits_are_positive -v
```

Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add src/webarchiver/settings.py src/webarchiver/db/session.py tests/unit/test_db_session.py tests/unit/test_worker_service.py
git commit -m "feat: add trial db isolation settings"
```

---

### Task 2: Trial Worker Contract And Runtime

**Files:**
- Modify: `src/webarchiver/worker/contracts.py`
- Modify: `src/webarchiver/worker/runtime.py`
- Modify: `tests/unit/test_worker_service.py`

- [ ] **Step 1: Write failing trial runtime tests**

Append these tests to `tests/unit/test_worker_service.py`:

```python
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
```

- [ ] **Step 2: Run focused tests to verify they fail**

Run:

```bash
pytest tests/unit/test_worker_service.py::test_run_trial_capture_uses_resolved_script_path_without_db_script_lookup tests/unit/test_worker_service.py::test_run_trial_capture_binds_and_resets_trial_schema tests/unit/test_worker_service.py::test_run_trial_capture_filters_reserved_extra_keys tests/unit/test_worker_service.py::test_run_trial_capture_returns_failed_result_on_exception -v
```

Expected: FAIL because `TrialCaptureRequest` and `run_trial_capture` are not defined.

- [ ] **Step 3: Add the trial capture request contract**

Modify `src/webarchiver/worker/contracts.py`:

```python
@dataclass(slots=True)
class TrialCaptureRequest:
    url: str
    script_id: int
    script_path: str
    trial_schema_name: str
    trial_database_url: str
    route_id: int | None = None
    trigger: str = "trial"
    extra: dict[str, object] = field(default_factory=dict)
```

- [ ] **Step 4: Add the trial runtime entrypoint**

Modify `src/webarchiver/worker/runtime.py` imports:

```python
from webarchiver.db.session import bind_trial_schema, reset_trial_schema
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, TrialCaptureRequest, WorkerResult
```

Add this function after `run_capture`:

```python
def run_trial_capture(request: TrialCaptureRequest) -> WorkerResult:
    filtered_extra = {k: v for k, v in request.extra.items() if k not in _CAPTURE_RESERVED_KEYS}
    token = bind_trial_schema(request.trial_schema_name)
    try:
        module = load_script_module(request.script_path)
        capture_fn = getattr(module, "capture_url")
        result = capture_fn(
            workspace_id=0,
            script_id=request.script_id,
            url=request.url,
            **filtered_extra,
        )
        return WorkerResult(ok=True, payload=result)
    except Exception as exc:
        return WorkerResult(ok=False, error=str(exc))
    finally:
        reset_trial_schema(token)
```

- [ ] **Step 5: Run focused tests to verify they pass**

Run:

```bash
pytest tests/unit/test_worker_service.py::test_run_trial_capture_uses_resolved_script_path_without_db_script_lookup tests/unit/test_worker_service.py::test_run_trial_capture_binds_and_resets_trial_schema tests/unit/test_worker_service.py::test_run_trial_capture_filters_reserved_extra_keys tests/unit/test_worker_service.py::test_run_trial_capture_returns_failed_result_on_exception -v
```

Expected: PASS.

- [ ] **Step 6: Run existing worker runtime tests**

Run:

```bash
pytest tests/unit/test_worker_service.py::test_run_capture_success tests/unit/test_worker_service.py::test_run_capture_reserved_keys_filtered tests/unit/test_worker_service.py::test_run_apply_schema_success -v
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add src/webarchiver/worker/contracts.py src/webarchiver/worker/runtime.py tests/unit/test_worker_service.py
git commit -m "feat: add trial capture worker runtime"
```

---

### Task 3: Trial Subprocess Execution Service

**Files:**
- Create: `src/webarchiver/worker/trial_subprocess.py`
- Modify: `src/webarchiver/worker/service.py`
- Modify: `tests/unit/test_worker_service.py`

- [ ] **Step 1: Write failing subprocess entrypoint tests**

Append these tests to `tests/unit/test_worker_service.py`:

```python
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
```

- [ ] **Step 2: Write failing worker service trial subprocess tests**

Append these tests to `tests/unit/test_worker_service.py`:

```python
def test_worker_execution_service_executes_trial_capture_via_sanitized_subprocess(monkeypatch) -> None:
    import json
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker.contracts import TrialCaptureRequest

    calls: list[dict[str, object]] = []

    def fake_run(args, *, input, text, capture_output, timeout, env, check):
        calls.append(
            {
                "args": args,
                "input": input,
                "text": text,
                "capture_output": capture_output,
                "timeout": timeout,
                "env": env,
                "check": check,
            }
        )
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=service_mod.TRIAL_RESULT_PREFIX + json.dumps({"ok": True, "payload": {"capture_id": 7}, "error": None}) + "\n",
            stderr="",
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
    assert calls[0]["capture_output"] is True
    assert calls[0]["check"] is False
    assert calls[0]["timeout"] == svc.capture_timeout
    assert calls[0]["env"]["WEBARCHIVER_DATABASE_URL"] == "postgresql+psycopg://trial@localhost/db"
    assert "postgresql+psycopg://trial@localhost/db" not in calls[0]["args"]
    submitted_payload = json.loads(calls[0]["input"])
    assert submitted_payload["trial_database_url"] == "postgresql+psycopg://trial@localhost/db"
    assert submitted_payload["script_path"] == "/scripts/10/capture.py"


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

    monkeypatch.setattr(
        service_mod.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args=["python"], returncode=2, stdout="", stderr="boom\n"),
    )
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
```

- [ ] **Step 3: Run focused tests to verify they fail**

Run:

```bash
pytest tests/unit/test_worker_service.py::test_trial_subprocess_main_emits_prefixed_worker_result tests/unit/test_worker_service.py::test_trial_subprocess_main_returns_failed_result_for_invalid_request tests/unit/test_worker_service.py::test_worker_execution_service_executes_trial_capture_via_sanitized_subprocess tests/unit/test_worker_service.py::test_worker_execution_service_trial_capture_timeout_returns_error tests/unit/test_worker_service.py::test_worker_execution_service_trial_capture_nonzero_exit_returns_stderr -v
```

Expected: FAIL because `trial_subprocess.py`, `TRIAL_RESULT_PREFIX`, and `execute_trial_capture()` are missing.

- [ ] **Step 4: Create the trial subprocess entrypoint**

Create `src/webarchiver/worker/trial_subprocess.py`:

```python
from __future__ import annotations

from dataclasses import asdict
import json
import sys

from webarchiver.worker.contracts import TrialCaptureRequest, WorkerResult


RESULT_PREFIX = "WEBARCHIVER_WORKER_RESULT\t"


def _result_line(result: WorkerResult) -> str:
    try:
        body = json.dumps(asdict(result), sort_keys=True)
    except TypeError as exc:
        fallback = WorkerResult(ok=False, error=f"trial worker result is not JSON serializable: {exc}")
        body = json.dumps(asdict(fallback), sort_keys=True)
    return f"{RESULT_PREFIX}{body}"


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        request = TrialCaptureRequest(**payload)
        from webarchiver.worker.runtime import run_trial_capture

        result = run_trial_capture(request)
    except Exception as exc:
        result = WorkerResult(ok=False, error=str(exc))
    print(_result_line(result), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 5: Add trial subprocess support to the worker service**

Modify `src/webarchiver/worker/service.py` imports:

```python
from dataclasses import asdict
import json
import os
import subprocess
import sys
```

Modify worker contract imports:

```python
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, TrialCaptureRequest, WorkerResult
```

Add these constants and helpers above `WorkerExecutionService`:

```python
TRIAL_RESULT_PREFIX = "WEBARCHIVER_WORKER_RESULT\t"


def _trial_subprocess_env(trial_database_url: str) -> dict[str, str]:
    env = os.environ.copy()
    env["WEBARCHIVER_DATABASE_URL"] = trial_database_url
    return env


def _parse_trial_worker_result(stdout: str) -> WorkerResult:
    for line in reversed(stdout.splitlines()):
        if line.startswith(TRIAL_RESULT_PREFIX):
            raw_payload = line[len(TRIAL_RESULT_PREFIX):]
            payload = json.loads(raw_payload)
            return WorkerResult(
                ok=bool(payload.get("ok")),
                payload=payload.get("payload"),
                error=payload.get("error"),
            )
    return WorkerResult(ok=False, error="trial capture worker returned no result")
```

Add this method to `WorkerExecutionService`:

```python
    def execute_trial_capture(self, request: TrialCaptureRequest) -> WorkerResult:
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "webarchiver.worker.trial_subprocess"],
                input=json.dumps(asdict(request)),
                text=True,
                capture_output=True,
                timeout=self.capture_timeout,
                env=_trial_subprocess_env(request.trial_database_url),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return WorkerResult(ok=False, error="trial capture timeout")
        if completed.returncode != 0:
            error = completed.stderr.strip() or f"trial capture worker exited with code {completed.returncode}"
            return WorkerResult(ok=False, error=error)
        try:
            return _parse_trial_worker_result(completed.stdout)
        except Exception as exc:
            return WorkerResult(ok=False, error=f"trial capture worker returned invalid result: {exc}")
```

- [ ] **Step 6: Run focused tests to verify they pass**

Run:

```bash
pytest tests/unit/test_worker_service.py::test_trial_subprocess_main_emits_prefixed_worker_result tests/unit/test_worker_service.py::test_trial_subprocess_main_returns_failed_result_for_invalid_request tests/unit/test_worker_service.py::test_worker_execution_service_executes_trial_capture_via_sanitized_subprocess tests/unit/test_worker_service.py::test_worker_execution_service_trial_capture_timeout_returns_error tests/unit/test_worker_service.py::test_worker_execution_service_trial_capture_nonzero_exit_returns_stderr -v
```

Expected: PASS.

- [ ] **Step 7: Run existing worker executor regressions**

Run:

```bash
pytest tests/unit/test_worker_service.py::test_worker_execution_service_executes_capture_via_executor tests/unit/test_worker_service.py::test_worker_execution_service_executes_apply_schema_via_executor tests/unit/test_worker_service.py::test_worker_execution_service_timeout_cancels_and_returns_error -v
```

Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add src/webarchiver/worker/trial_subprocess.py src/webarchiver/worker/service.py tests/unit/test_worker_service.py
git commit -m "feat: execute trial capture in isolated subprocess"
```

---

### Task 4: Trial Schema Grants For Restricted DB Role

**Files:**
- Modify: `src/webarchiver/route_packages/trial_staging.py`
- Modify: `src/webarchiver/route_packages/service.py`
- Modify: `tests/unit/test_route_package_trial_staging.py`
- Modify: `tests/unit/test_route_package_service.py`

- [ ] **Step 1: Write failing grant SQL tests**

Append these tests to `tests/unit/test_route_package_trial_staging.py`:

```python
def test_grant_trial_schema_access_emits_schema_table_sequence_and_default_privileges() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.grant_trial_schema_access(db, schema_name="trial_pkg_12_run_34", role_name="webarchiver_trial")

    assert db.executed == [
        ("GRANT USAGE, CREATE ON SCHEMA trial_pkg_12_run_34 TO webarchiver_trial", {}),
        (
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA trial_pkg_12_run_34 TO webarchiver_trial",
            {},
        ),
        (
            "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA trial_pkg_12_run_34 TO webarchiver_trial",
            {},
        ),
        (
            "ALTER DEFAULT PRIVILEGES IN SCHEMA trial_pkg_12_run_34 "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO webarchiver_trial",
            {},
        ),
        (
            "ALTER DEFAULT PRIVILEGES IN SCHEMA trial_pkg_12_run_34 "
            "GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO webarchiver_trial",
            {},
        ),
    ]


def test_grant_trial_schema_access_rejects_unsafe_role_name_before_sql_execution() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    with pytest.raises(ValueError, match="Unsafe SQL identifier"):
        staging.grant_trial_schema_access(db, schema_name="trial_pkg_12_run_34", role_name="webarchiver_trial;DROP")

    assert db.executed == []
```

- [ ] **Step 2: Write failing route package service grant invocation test**

Append this test to `tests/unit/test_route_package_service.py`:

```python
def test_start_trial_run_grants_trial_schema_access_when_trial_role_is_configured() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=1, version=2)
    query = MagicMock()
    query.filter.return_value.with_for_update.return_value.one.return_value = package
    running_query = MagicMock()
    running_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = None
    db.query.side_effect = [query, running_query]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls, patch(
        "webarchiver.route_packages.service.get_settings",
        return_value=SimpleNamespace(trial_db_role_name="webarchiver_trial"),
    ):
        staging = staging_cls.return_value
        staging.schema_name.return_value = "trial_pkg_5_run_1"
        staging.artifact_namespace.return_value = "trial-artifacts/5/1"

        def fake_flush():
            added = db.add.call_args.args[0]
            added.id = 1

        db.flush.side_effect = fake_flush
        result = service.start_trial_run(db, package_id=5, max_trial_urls=3)

    assert result.schema_name == "trial_pkg_5_run_1"
    staging.create_trial_schema.assert_called_once_with(db, schema_name="trial_pkg_5_run_1")
    staging.grant_trial_schema_access.assert_called_once_with(
        db,
        schema_name="trial_pkg_5_run_1",
        role_name="webarchiver_trial",
    )
```

- [ ] **Step 3: Run focused tests to verify they fail**

Run:

```bash
pytest tests/unit/test_route_package_trial_staging.py::test_grant_trial_schema_access_emits_schema_table_sequence_and_default_privileges tests/unit/test_route_package_trial_staging.py::test_grant_trial_schema_access_rejects_unsafe_role_name_before_sql_execution tests/unit/test_route_package_service.py::test_start_trial_run_grants_trial_schema_access_when_trial_role_is_configured -v
```

Expected: FAIL because `grant_trial_schema_access()` and `get_settings` import in route-package service are missing.

- [ ] **Step 4: Add the grant helper**

Add this method to `RoutePackageTrialStaging` in `src/webarchiver/route_packages/trial_staging.py` after `create_trial_schema()`:

```python
    def grant_trial_schema_access(self, db: Any, *, schema_name: str, role_name: str) -> None:
        schema = safe_sql_identifier(schema_name)
        role = safe_sql_identifier(role_name)
        db.execute(text(f"GRANT USAGE, CREATE ON SCHEMA {schema} TO {role}"))
        db.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}"))
        db.execute(text(f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {schema} TO {role}"))
        db.execute(
            text(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role}"
            )
        )
        db.execute(
            text(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                f"GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {role}"
            )
        )
```

- [ ] **Step 5: Call the grant helper from trial run creation**

Modify `src/webarchiver/route_packages/service.py` imports:

```python
from webarchiver.settings import get_settings
```

Modify `_create_trial_run_without_commit()` after `staging.create_trial_schema(...)`:

```python
        trial_role = get_settings().trial_db_role_name
        if trial_role:
            staging.grant_trial_schema_access(
                db,
                schema_name=trial_run.schema_name,
                role_name=trial_role,
            )
```

- [ ] **Step 6: Run focused tests to verify they pass**

Run:

```bash
pytest tests/unit/test_route_package_trial_staging.py::test_grant_trial_schema_access_emits_schema_table_sequence_and_default_privileges tests/unit/test_route_package_trial_staging.py::test_grant_trial_schema_access_rejects_unsafe_role_name_before_sql_execution tests/unit/test_route_package_service.py::test_start_trial_run_grants_trial_schema_access_when_trial_role_is_configured -v
```

Expected: PASS.

- [ ] **Step 7: Run trial staging and route package service regressions**

Run:

```bash
pytest tests/unit/test_route_package_trial_staging.py tests/unit/test_route_package_service.py -v
```

Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add src/webarchiver/route_packages/trial_staging.py src/webarchiver/route_packages/service.py tests/unit/test_route_package_trial_staging.py tests/unit/test_route_package_service.py
git commit -m "feat: grant trial schema access to restricted role"
```

---

### Task 5: Script Service Hard-Isolation Delegation

**Files:**
- Modify: `src/webarchiver/script_service.py`
- Modify: `tests/unit/test_script_service.py`

- [ ] **Step 1: Write failing hard-isolation delegation test**

Append this test to `tests/unit/test_script_service.py`:

```python
def test_execute_url_delegates_trial_package_to_worker_when_hard_isolation_enabled(monkeypatch) -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(ok=True, payload={"capture_kind": "get", "capture_id": 77})
    service = ScriptExecutionService(worker_execution=worker)
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    monkeypatch.setattr("webarchiver.script_service._get_registry", lambda: fake_registry)

    fake_router = MagicMock()
    fake_router.route_url.return_value = "/scripts/10/capture.py"
    monkeypatch.setattr("webarchiver.script_service.load_script_module", MagicMock(return_value=fake_router))
    monkeypatch.setattr(
        "webarchiver.script_service.get_settings",
        lambda: SimpleNamespace(
            enable_trial_db_role_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )

    claim = SimpleNamespace(
        allowed=True,
        trial_run=SimpleNamespace(id=9, schema_name="trial_pkg_5_run_9", artifact_namespace="trial-artifacts/5/9"),
        blocked_url=None,
    )
    service.route_package_service = MagicMock()
    service.route_package_service.claim_trial_execution.return_value = claim
    service.trial_staging = MagicMock()

    result = service.execute_url(db, "https://example.com/a")

    assert result.is_trial is True
    assert result.trial_run_id == 9
    assert result.script_id == 42
    assert result.script_path == "/scripts/10/capture.py"
    assert result.capture_kind == "get"
    assert result.capture_id == 77
    service.trial_staging.execution_context.assert_not_called()
    worker.execute_trial_capture.assert_called_once()
    request = worker.execute_trial_capture.call_args.args[0]
    assert request.url == "https://example.com/a"
    assert request.script_id == 42
    assert request.script_path == "/scripts/10/capture.py"
    assert request.trial_schema_name == "trial_pkg_5_run_9"
    assert request.trial_database_url == "postgresql+psycopg://trial@localhost/db"
```

- [ ] **Step 2: Write failing active-package non-delegation test**

Append this test to `tests/unit/test_script_service.py`:

```python
def test_execute_url_does_not_use_trial_worker_for_active_package_when_hard_isolation_enabled(monkeypatch) -> None:
    worker = MagicMock()
    service = ScriptExecutionService(worker_execution=worker)
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    fake_registry = MagicMock()
    fake_registry.resolve.return_value = SimpleNamespace(package_id=5, folder_id=10, status="active")
    monkeypatch.setattr("webarchiver.script_service._get_registry", lambda: fake_registry)

    fake_router = MagicMock()
    fake_router.route_url.return_value = "/scripts/10/capture.py"
    monkeypatch.setattr("webarchiver.script_service.load_script_module", MagicMock(return_value=fake_router))
    monkeypatch.setattr(
        "webarchiver.script_service.get_settings",
        lambda: SimpleNamespace(
            enable_trial_db_role_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )

    expected = object()
    monkeypatch.setattr(service, "execute_with_script", MagicMock(return_value=expected))

    result = service.execute_url(db, "https://example.com/a")

    assert result is expected
    worker.execute_trial_capture.assert_not_called()
    service.execute_with_script.assert_called_once_with(db, url="https://example.com/a", script_id=42)
```

- [ ] **Step 3: Write failing worker-failure translation test**

Append this test to `tests/unit/test_script_service.py`:

```python
def test_execute_url_wraps_trial_worker_failure_as_trial_execution_error(monkeypatch) -> None:
    from webarchiver.script_service import TrialExecutionError
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(ok=False, error="permission denied for table urls")
    service = ScriptExecutionService(worker_execution=worker)
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    monkeypatch.setattr("webarchiver.script_service._get_registry", lambda: fake_registry)

    fake_router = MagicMock()
    fake_router.route_url.return_value = "/scripts/10/capture.py"
    monkeypatch.setattr("webarchiver.script_service.load_script_module", MagicMock(return_value=fake_router))
    monkeypatch.setattr(
        "webarchiver.script_service.get_settings",
        lambda: SimpleNamespace(
            enable_trial_db_role_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )
    service.route_package_service = MagicMock()
    service.route_package_service.claim_trial_execution.return_value = SimpleNamespace(
        allowed=True,
        trial_run=SimpleNamespace(id=9, schema_name="trial_pkg_5_run_9", artifact_namespace="trial-artifacts/5/9"),
        blocked_url=None,
    )

    try:
        service.execute_url(db, "https://example.com/a")
    except TrialExecutionError as exc:
        assert exc.package_id == 5
        assert exc.trial_run_id == 9
        assert exc.url == "https://example.com/a"
        assert exc.error_kind == "permission denied for table urls"
    else:
        raise AssertionError("Expected TrialExecutionError for failed trial worker")
```

- [ ] **Step 4: Run focused tests to verify they fail**

Run:

```bash
pytest tests/unit/test_script_service.py::test_execute_url_delegates_trial_package_to_worker_when_hard_isolation_enabled tests/unit/test_script_service.py::test_execute_url_does_not_use_trial_worker_for_active_package_when_hard_isolation_enabled tests/unit/test_script_service.py::test_execute_url_wraps_trial_worker_failure_as_trial_execution_error -v
```

Expected: FAIL because `ScriptExecutionService` does not accept `worker_execution` and trial execution never delegates to the worker.

- [ ] **Step 5: Add worker dependency and worker failure type**

Modify `src/webarchiver/script_service.py` imports:

```python
from webarchiver.settings import get_settings
from webarchiver.worker.contracts import TrialCaptureRequest
from webarchiver.worker.service import WorkerExecutionService
```

Add this exception class after `TrialExecutionError`:

```python
class TrialWorkerExecutionFailed(RuntimeError):
    def __init__(self, error_kind: str) -> None:
        super().__init__(error_kind)
        self.error_kind = error_kind
```

Modify `ScriptExecutionService.__init__`:

```python
    def __init__(self, *, worker_execution: WorkerExecutionService | None = None) -> None:
        self.route_package_service = RoutePackageService()
        self.trial_staging = RoutePackageTrialStaging()
        self.worker_execution = worker_execution
```

- [ ] **Step 6: Preserve worker error kind during trial wrapping**

Modify the `except Exception as exc:` block inside the trial branch of `execute_url()`:

```python
                    except Exception as exc:
                        raise TrialExecutionError(
                            package_id=selection.package_id,
                            trial_run_id=claim.trial_run.id,
                            url=url,
                            error_kind=str(getattr(exc, "error_kind", type(exc).__name__)),
                        ) from exc
```

- [ ] **Step 7: Add worker-backed trial execution helper**

Add this method to `ScriptExecutionService` before `execute_with_script()`:

```python
    def _execute_trial_capture_with_worker(
        self,
        *,
        url: str,
        script_id: int,
        script_path: str,
        trial_run_id: int,
        trial_schema_name: str,
        trial_database_url: str,
    ) -> ScriptExecutionResult:
        request = TrialCaptureRequest(
            url=url,
            script_id=script_id,
            script_path=script_path,
            trial_schema_name=trial_schema_name,
            trial_database_url=trial_database_url,
        )
        if self.worker_execution is not None:
            worker_result = self.worker_execution.execute_trial_capture(request)
        else:
            with WorkerExecutionService() as worker:
                worker_result = worker.execute_trial_capture(request)
        if not worker_result.ok:
            raise TrialWorkerExecutionFailed(worker_result.error or "trial worker failed")
        payload = worker_result.payload if isinstance(worker_result.payload, dict) else {}
        capture_kind = payload.get("capture_kind")
        capture_id = payload.get("capture_id")
        if not capture_kind or capture_id is None:
            raise TrialWorkerExecutionFailed("trial worker result missing capture_id or capture_kind")
        return ScriptExecutionResult(
            script_path=script_path,
            capture_id=int(capture_id),
            capture_kind=str(capture_kind),
            script_id=script_id,
            result=payload,
            is_trial=True,
            trial_run_id=trial_run_id,
        )
```

- [ ] **Step 8: Delegate trial package execution when hard isolation is enabled**

Modify the `if is_trial:` block in `_execute_route_package_selection()`:

```python
        if is_trial:
            if trial_run_id is None or trial_schema_name is None:
                raise TrialClaimContractError("Trial claim missing trial run metadata")
            settings = get_settings()
            if settings.enable_trial_db_role_isolation:
                if not settings.trial_database_url:
                    raise TrialWorkerExecutionFailed("trial_database_url is required when enable_trial_db_role_isolation is true")
                return self._execute_trial_capture_with_worker(
                    url=url,
                    script_id=script.id,
                    script_path=script.script_path,
                    trial_run_id=trial_run_id,
                    trial_schema_name=trial_schema_name,
                    trial_database_url=settings.trial_database_url,
                )
            with self.trial_staging.execution_context(db, schema_name=trial_schema_name):
                return self.execute_with_script(
                    db,
                    url=url,
                    script_id=script.id,
                    script_path=script.script_path,
                    is_trial=True,
                    trial_run_id=trial_run_id,
                )
```

- [ ] **Step 9: Run focused tests to verify they pass**

Run:

```bash
pytest tests/unit/test_script_service.py::test_execute_url_delegates_trial_package_to_worker_when_hard_isolation_enabled tests/unit/test_script_service.py::test_execute_url_does_not_use_trial_worker_for_active_package_when_hard_isolation_enabled tests/unit/test_script_service.py::test_execute_url_wraps_trial_worker_failure_as_trial_execution_error -v
```

Expected: PASS.

- [ ] **Step 10: Run existing script service regressions**

Run:

```bash
pytest tests/unit/test_script_service.py -v
```

Expected: PASS.

- [ ] **Step 11: Commit**

```bash
git add src/webarchiver/script_service.py tests/unit/test_script_service.py
git commit -m "feat: delegate trial package execution to isolated worker"
```

---

### Task 6: Optional PostgreSQL Permission Enforcement Test

**Files:**
- Modify: `tests/unit/test_route_package_trial_staging.py`

- [ ] **Step 1: Add optional PostgreSQL permission test**

Append this test to `tests/unit/test_route_package_trial_staging.py`:

```python
def test_trial_role_can_write_trial_schema_but_not_public_schema_in_postgres() -> None:
    from uuid import uuid4

    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import SQLAlchemyError

    postgres_url = os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL")
    if not postgres_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL to run PostgreSQL trial role permission test")

    suffix = uuid4().hex[:12]
    role_name = f"wa_trial_{suffix}"
    schema_name = f"trial_pkg_1_run_{suffix}"
    password = f"trial_{suffix}_password"
    public_table = f"wa_trial_public_guard_{suffix}"
    admin_engine = create_engine(postgres_url, future=True)
    restricted_engine = None
    role_created = False
    try:
        with admin_engine.begin() as db:
            try:
                db.execute(text(f"CREATE ROLE {role_name} LOGIN PASSWORD :password"), {"password": password})
                role_created = True
            except SQLAlchemyError as exc:
                pytest.skip(f"WEBARCHIVER_TEST_POSTGRES_URL cannot create roles: {exc}")
            db.execute(text(f"CREATE TABLE public.{public_table} (id integer primary key)"))
            db.execute(text(f"CREATE SCHEMA {schema_name}"))
            db.execute(text(f"CREATE TABLE {schema_name}.urls (id integer primary key)"))
            RoutePackageTrialStaging().grant_trial_schema_access(db, schema_name=schema_name, role_name=role_name)

        restricted_url = make_url(postgres_url).set(username=role_name, password=password)
        restricted_engine = create_engine(restricted_url, future=True)
        with pytest.raises(SQLAlchemyError):
            with restricted_engine.begin() as db:
                db.execute(text(f"INSERT INTO public.{public_table} (id) VALUES (1)"))
        with restricted_engine.begin() as db:
            db.execute(text(f"INSERT INTO {schema_name}.urls (id) VALUES (1)"))
    finally:
        if restricted_engine is not None:
            restricted_engine.dispose()
        with admin_engine.begin() as db:
            db.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
            db.execute(text(f"DROP TABLE IF EXISTS public.{public_table} CASCADE"))
            if role_created:
                db.execute(text(f"DROP ROLE IF EXISTS {role_name}"))
        admin_engine.dispose()
```

- [ ] **Step 2: Run optional test without PostgreSQL URL**

Run:

```bash
pytest tests/unit/test_route_package_trial_staging.py::test_trial_role_can_write_trial_schema_but_not_public_schema_in_postgres -v
```

Expected: SKIPPED with message containing `WEBARCHIVER_TEST_POSTGRES_URL` if the environment variable is not set. If it is set and can create roles, expected PASS.

- [ ] **Step 3: Run trial staging unit tests**

Run:

```bash
pytest tests/unit/test_route_package_trial_staging.py -v
```

Expected: PASS with the optional PostgreSQL test skipped unless `WEBARCHIVER_TEST_POSTGRES_URL` is configured.

- [ ] **Step 4: Commit**

```bash
git add tests/unit/test_route_package_trial_staging.py
git commit -m "test: cover trial db role permissions"
```

---

### Task 7: Documentation For Trial DB Role Isolation

**Files:**
- Modify: `tests/unit/test_script_first_architecture_doc.py`
- Modify: `tests/unit/test_operator_quickstart_doc.py`
- Modify: `tests/unit/test_script_authoring_doc.py`
- Modify: `docs/security.md`
- Modify: `docs/architecture.md`
- Modify: `docs/script-authoring.md`
- Modify: `docs/operator-quickstart.md`

- [ ] **Step 1: Write failing documentation assertions**

Append this test to `tests/unit/test_script_first_architecture_doc.py`:

```python
def test_security_and_architecture_describe_trial_db_role_isolation() -> None:
    security = _read("docs/security.md")
    architecture = _read("docs/architecture.md")

    assert "WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION" in security
    assert "WEBARCHIVER_TRIAL_DATABASE_URL" in security
    assert "restricted PostgreSQL role" in security
    assert "not a container sandbox" in security
    assert "worker subprocess" in architecture
    assert "trusted active packages keep the normal database role" in architecture
```

Replace `tests/unit/test_operator_quickstart_doc.py` with:

```python
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_operator_quickstart_doc_exists() -> None:
    assert (ROOT / "docs/operator-quickstart.md").exists()


def test_operator_quickstart_documents_trial_db_role_setup() -> None:
    quickstart = (ROOT / "docs/operator-quickstart.md").read_text(encoding="utf-8")

    assert "WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true" in quickstart
    assert "WEBARCHIVER_TRIAL_DATABASE_URL" in quickstart
    assert "WEBARCHIVER_TRIAL_DB_ROLE_NAME" in quickstart
    assert "CREATE ROLE webarchiver_trial" in quickstart
```

Replace `tests/unit/test_script_authoring_doc.py` with:

```python
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_script_authoring_doc_exists() -> None:
    assert (ROOT / "docs/script-authoring.md").exists()


def test_script_authoring_distinguishes_trial_and_trusted_capability() -> None:
    authoring = (ROOT / "docs/script-authoring.md").read_text(encoding="utf-8")

    assert "Trial package code may run real capture logic" in authoring
    assert "restricted PostgreSQL role" in authoring
    assert "reviewed and promoted packages" in authoring
    assert "network egress is not restricted by this mode" in authoring
```

- [ ] **Step 2: Run documentation tests to verify they fail**

Run:

```bash
pytest tests/unit/test_script_first_architecture_doc.py::test_security_and_architecture_describe_trial_db_role_isolation tests/unit/test_operator_quickstart_doc.py tests/unit/test_script_authoring_doc.py -v
```

Expected: FAIL because the new hard-isolation text is not in the docs.

- [ ] **Step 3: Update `docs/security.md`**

Add this section to `docs/security.md`:

```markdown
## Trial DB Role Isolation

When `WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true`, route-package trial capture execution runs in a worker subprocess with `WEBARCHIVER_DATABASE_URL` replaced by `WEBARCHIVER_TRIAL_DATABASE_URL`.

The trial URL should authenticate as a restricted PostgreSQL role. The control plane still uses the normal database role to create the trial schema, clone script-writable tables, and grant access to `WEBARCHIVER_TRIAL_DB_ROLE_NAME` when that role name is configured. The restricted PostgreSQL role receives `USAGE` and `CREATE` on the assigned trial schema plus table and sequence privileges inside that schema. It must not receive write privileges on `public`.

This mode is hard database write isolation for project database helpers. It is not a container sandbox, not a network egress policy, and not an OS-level resource boundary beyond the worker timeout.
```

- [ ] **Step 4: Update `docs/architecture.md`**

Add this paragraph to the script-first architecture/trial package section:

```markdown
Trial route-package capture can run through a worker subprocess. With trial DB role isolation enabled, the control plane resolves the route and selected script with the normal database role, then launches the worker with the trial database URL as its project database URL. Script-internal `SessionLocal()` calls therefore use the restricted trial role and trial schema search path. Trusted active packages keep the normal database role and broad script-first capability after review and promotion.
```

- [ ] **Step 5: Update `docs/script-authoring.md`**

Add this section:

```markdown
## Trial Versus Trusted Package Capability

Trial package code may run real capture logic before review, but operators can enable a restricted PostgreSQL role for trial execution. In that mode, database writes made through project helpers and `SessionLocal()` land in the assigned trial schema instead of formal production tables.

Reviewed and promoted packages keep the normal trusted execution path. The design intentionally keeps script capability broad after review so the platform remains a small routing and governance kernel.

Network egress is not restricted by this mode. A script that opens sockets can still reach the network unless the deployment adds an external network policy.
```

- [ ] **Step 6: Update `docs/operator-quickstart.md`**

Add this section:

````markdown
## Optional Trial DB Role Isolation

For unreviewed route-package trials, create a restricted PostgreSQL role outside Alembic:

```sql
CREATE ROLE webarchiver_trial LOGIN PASSWORD 'replace-with-a-secret';
GRANT CONNECT ON DATABASE webarchiver TO webarchiver_trial;
```

Configure the application:

```bash
WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true
WEBARCHIVER_TRIAL_DATABASE_URL=postgresql+psycopg://webarchiver_trial:replace-with-a-secret@localhost:5432/webarchiver
WEBARCHIVER_TRIAL_DB_ROLE_NAME=webarchiver_trial
```

The control-plane database role creates trial schemas and grants per-schema access to `WEBARCHIVER_TRIAL_DB_ROLE_NAME`. Do not grant this role write privileges on `public`.
````

- [ ] **Step 7: Run documentation tests to verify they pass**

Run:

```bash
pytest tests/unit/test_script_first_architecture_doc.py::test_security_and_architecture_describe_trial_db_role_isolation tests/unit/test_operator_quickstart_doc.py tests/unit/test_script_authoring_doc.py -v
```

Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add docs/security.md docs/architecture.md docs/script-authoring.md docs/operator-quickstart.md tests/unit/test_script_first_architecture_doc.py tests/unit/test_operator_quickstart_doc.py tests/unit/test_script_authoring_doc.py
git commit -m "docs: describe trial db role isolation"
```

---

### Task 8: Final Verification

**Files:**
- No source edits expected.

- [ ] **Step 1: Run focused trial isolation suites**

Run:

```bash
pytest tests/unit/test_worker_service.py tests/unit/test_script_service.py tests/unit/test_route_package_trial_staging.py tests/unit/test_route_package_service.py tests/unit/test_db_session.py -v
```

Expected: PASS, with the optional PostgreSQL permission test skipped unless `WEBARCHIVER_TEST_POSTGRES_URL` is set.

- [ ] **Step 2: Run full unit suite**

Run:

```bash
pytest
```

Expected: PASS.

- [ ] **Step 3: Run formatting and whitespace guard**

Run:

```bash
git diff --check
```

Expected: no output and exit code 0.

- [ ] **Step 4: Review final diff**

Run:

```bash
git status --short
git log --oneline --max-count=8
```

Expected: working tree clean after all task commits, with commits for settings, runtime, subprocess execution, grants, script service delegation, optional permission test, and docs.
