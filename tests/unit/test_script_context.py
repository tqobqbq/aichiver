from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import xxhash

import webarchiver.script_runtime.context as script_context_module
import webarchiver.storage.shared as shared_storage_module
from webarchiver.db.models import Artifact
from webarchiver.capture.budget import BudgetExhausted
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.script_runtime.binding import ScriptRuntime, bind_runtime, current_runtime


def _runtime(db: object, *, script_id: int = 7, **overrides: object) -> ScriptRuntime:
    values = {
        "db": db,
        "script_id": script_id,
        "script_path": f"/tmp/{script_id}.py",
        "scripts_root": Path("/tmp"),
        "route_resolver": object(),
        "url_pool": SimpleNamespace(),
        "rate_limiter": SimpleNamespace(),
    }
    values.update(overrides)
    return ScriptRuntime(**values)  # type: ignore[arg-type]


def test_script_context_identity_is_immutable() -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)

    assert ctx.db is db
    assert ctx.script_id == 7
    with pytest.raises(FrozenInstanceError):
        ctx.script_id = 9  # type: ignore[misc]


def test_script_context_uses_bound_owner_and_root_custom_table_budget(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    runtime = _runtime(db)
    seen: list[tuple[int, object | None]] = []

    def fake_write(*_args, **kwargs):
        seen.append((kwargs["script_id"], kwargs["uow"]))
        return {"written": 1}

    def fake_update(*_args, **kwargs):
        seen.append((kwargs["script_id"], kwargs["uow"]))
        return {"updated": 1}

    def fake_delete(*_args, **kwargs):
        seen.append((kwargs["script_id"], kwargs["uow"]))
        return {"deleted": 1}

    monkeypatch.setattr(script_context_module, "write_custom_rows", fake_write)
    monkeypatch.setattr(script_context_module, "update_custom_rows", fake_update)
    monkeypatch.setattr(script_context_module, "delete_custom_rows", fake_delete)

    with bind_runtime(runtime):
        ctx.write_custom_rows("records", [{"title": "a"}])
        ctx.update_custom_rows(
            "records",
            values={"title": "b"},
            where={"id": 1},
        )
        ctx.delete_custom_rows("records", where={"id": 1})

    assert seen == [(7, runtime.custom_table_uow)] * 3


def test_script_context_custom_tables_require_a_bound_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        script_context_module,
        "select_custom_rows",
        lambda *_args, **_kwargs: pytest.fail("unbound context reached SQL"),
    )

    with pytest.raises(RuntimeError, match="outside a bound script runtime"):
        ScriptContext(db=object(), script_id=7).select_custom_rows("records")


def test_script_context_rejects_bound_script_identity_spoof(monkeypatch) -> None:
    db = object()
    runtime = _runtime(db)
    ctx = ScriptContext(db=db, script_id=7)
    monkeypatch.setattr(
        script_context_module,
        "select_custom_rows",
        lambda *_args, **_kwargs: pytest.fail("spoofed owner reached SQL"),
    )

    with bind_runtime(runtime):
        object.__setattr__(ctx, "script_id", 8)
        with pytest.raises(RuntimeError, match="script identity does not match"):
            ctx.select_custom_rows("records")


def test_script_context_rejects_bound_database_mismatch(monkeypatch) -> None:
    runtime_db = object()
    runtime = _runtime(runtime_db)
    ctx = ScriptContext(db=object(), script_id=7)
    monkeypatch.setattr(
        script_context_module,
        "write_custom_rows",
        lambda *_args, **_kwargs: pytest.fail("mismatched database reached SQL"),
    )

    with bind_runtime(runtime):
        with pytest.raises(RuntimeError, match="database does not match"):
            ctx.write_custom_rows("records", [{"title": "a"}])


def test_bound_runtime_identity_snapshot_rejects_runtime_mutation(monkeypatch) -> None:
    db = object()
    runtime = _runtime(db)
    ctx = ScriptContext(db=db, script_id=7)
    monkeypatch.setattr(
        script_context_module,
        "select_custom_rows",
        lambda *_args, **_kwargs: pytest.fail("mutated runtime reached SQL"),
    )

    with bind_runtime(runtime):
        runtime.script_id = 8
        with pytest.raises(RuntimeError, match="runtime identity changed"):
            ctx.select_custom_rows("records")


def test_current_runtime_rejects_identity_mutation() -> None:
    runtime = _runtime(object())

    with bind_runtime(runtime):
        runtime.db = object()  # type: ignore[assignment]
        with pytest.raises(RuntimeError, match="runtime identity changed"):
            current_runtime()


def test_parent_and_child_contexts_use_their_bound_owner_and_shared_budget(monkeypatch) -> None:
    db = object()
    parent = _runtime(db, script_id=7)
    child = parent.child(
        script_id=11,
        script_path="/tmp/11.py",
        action="capture",
        url="https://example.test/child",
    )
    seen: list[tuple[int, object]] = []

    def fake_write(*_args, **kwargs):
        seen.append((kwargs["script_id"], kwargs["uow"]))
        return {"written": 1}

    monkeypatch.setattr(script_context_module, "write_custom_rows", fake_write)

    with bind_runtime(parent):
        ScriptContext(db=db, script_id=7).write_custom_rows("records", [{"v": 1}])
        with bind_runtime(child):
            ScriptContext(db=db, script_id=11).write_custom_rows(
                "records", [{"v": 2}]
            )
        ScriptContext(db=db, script_id=7).write_custom_rows("records", [{"v": 3}])

    assert child.custom_table_uow is parent.custom_table_uow
    assert seen == [
        (7, parent.custom_table_uow),
        (11, parent.custom_table_uow),
        (7, parent.custom_table_uow),
    ]


def test_script_context_trial_methods_delegate_to_script_helpers(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple[object, ...]]] = []

    def fake_record_script_trial(db_arg, *, script_id, **kwargs):
        calls.append(("record_script_trial", (db_arg, script_id, kwargs)))
        return "trial-row"

    monkeypatch.setattr(script_context_module, "record_script_trial", fake_record_script_trial)
    monkeypatch.setattr(script_context_module, "get_script_trial_summary", lambda db_arg, script_id: {"script_id": script_id})
    monkeypatch.setattr(script_context_module, "can_enable_real_ddl", lambda db_arg, script_id: True)

    assert ctx.record_trial(
        capture_kind="get",
        capture_id=1,
        success=True,
        self_validation_passed=True,
        validation_report_json=None,
    ) == "trial-row"
    assert ctx.trial_summary() == {"script_id": 7}
    assert ctx.can_enable_real_ddl() is True
    assert calls[0][0] == "record_script_trial"


def test_script_context_record_trial_defers_commit_for_plan_runtime(monkeypatch) -> None:
    calls: list[bool] = []

    def fake_record_script_trial(_db, **kwargs):
        calls.append(bool(kwargs["commit"]))
        return "trial-row"

    monkeypatch.setattr(script_context_module, "record_script_trial", fake_record_script_trial)
    ctx = ScriptContext(db=object(), script_id=7)
    runtime = _runtime(ctx.db, defer_commit=True)

    with bind_runtime(runtime):
        ctx.record_trial(
            capture_kind="get",
            capture_id=1,
            success=True,
            self_validation_passed=True,
            validation_report_json=None,
        )

    assert calls == [False]


def test_script_context_uses_storage_helpers(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def fake_helper(name: str, result: str):
        def invoke(*args, **kwargs):
            calls.append((name, args, kwargs))
            return result

        return invoke

    monkeypatch.setattr(script_context_module, "get_or_create_apex_domain", fake_helper("apex", "apex-row"))
    monkeypatch.setattr(script_context_module, "get_or_create_full_domain", fake_helper("full", "full-row"))
    monkeypatch.setattr(
        script_context_module,
        "get_or_create_request_body",
        fake_helper("request_body", "request-body-row"),
        raising=False,
    )
    monkeypatch.setattr(script_context_module, "get_or_create_url", fake_helper("url", "url-row"))
    monkeypatch.setattr(script_context_module, "get_or_create_post_url", fake_helper("post_url", "post-url-row"))
    monkeypatch.setattr(script_context_module, "store_artifact", fake_helper("artifact", "artifact-row"))

    assert ctx.get_or_create_apex_domain("https://example.com") == "apex-row"
    assert ctx.get_or_create_full_domain("https://example.com") == "full-row"
    assert ctx.get_or_create_request_body(b"data", "application/json") == "request-body-row"
    assert ctx.get_or_create_url("https://example.com") == "url-row"
    assert (
        ctx.get_or_create_post_url(
            "https://example.com",
            request_content_type="application/json",
        )
        == "post-url-row"
    )
    assert ctx.store_artifact(b"data", "text/html") == "artifact-row"
    assert [name for name, _args, _kwargs in calls] == [
        "apex",
        "full",
        "request_body",
        "url",
        "post_url",
        "artifact",
    ]
    assert calls[2] == ("request_body", (db, b"data", "application/json"), {})
    assert calls[3] == ("url", (db, "https://example.com"), {})
    assert calls[4] == (
        "post_url",
        (db, "https://example.com"),
        {"request_content_type": "application/json"},
    )


def test_script_context_does_not_swallow_budget_exhaustion(monkeypatch) -> None:
    ctx = ScriptContext(db=MagicMock(), script_id=7)
    monkeypatch.setattr(
        "webarchiver.script_runtime.gateway.RoutedUrlGateway.stage_discovery",
        MagicMock(side_effect=BudgetExhausted("slice budget")),
    )

    with bind_runtime(_runtime(ctx.db)):
        try:
            ctx.ingest_discovered_url(
                "https://example.com/next",
                score=50,
                topic_score=50,
                uncertainty=50,
            )
        except BudgetExhausted:
            pass
        else:
            raise AssertionError("BudgetExhausted must propagate from staged routing")


def test_script_context_does_not_fallback_after_bound_runtime_error(monkeypatch) -> None:
    ctx = ScriptContext(db=MagicMock(), script_id=7)
    monkeypatch.setattr(
        "webarchiver.script_runtime.gateway.RoutedUrlGateway.stage_discovery",
        MagicMock(side_effect=RuntimeError("route failed")),
    )

    with bind_runtime(_runtime(ctx.db)):
        try:
            ctx.ingest_discovered_url(
                "https://example.com/next",
                score=50,
                topic_score=50,
                uncertainty=50,
            )
        except RuntimeError as exc:
            assert str(exc) == "route failed"
        else:
            raise AssertionError("bound runtime errors must not bypass routing")


def test_script_context_does_not_swallow_url_flush_error() -> None:
    ctx = ScriptContext(db=MagicMock(), script_id=7)
    url_pool = MagicMock()
    url_pool.flush_with_history.side_effect = RuntimeError("flush failed")
    runtime = _runtime(ctx.db, url_pool=url_pool)

    with bind_runtime(runtime):
        try:
            ctx.flush_discovered_urls([])
        except RuntimeError as exc:
            assert str(exc) == "flush failed"
        else:
            raise AssertionError("flush errors must propagate")


def test_shared_storage_builds_content_addressed_artifact_key_by_namespace_and_digest() -> None:
    digest = xxhash.xxh3_128_hexdigest(b"<html>body</html>")

    assert shared_storage_module.content_addressed_artifact_key(
        namespace="artifacts",
        content_hash=digest,
        content_type="text/html; charset=utf-8",
    ) == f"artifacts/{digest[:2]}/{digest}.bin"


def test_store_artifact_reuses_existing_content_addressed_payload_without_storage_write(monkeypatch) -> None:
    existing = Artifact(
        id=9,
        file_id=1,
        offset=0,
        content_hash=xxhash.xxh3_128_hexdigest(b"payload"),
        size_bytes=len(b"payload"),
        is_deleted=False,
    )
    db = _FakeDb({Artifact: [existing]})
    storage = MagicMock()
    storage.matches_bytes.return_value = True
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)

    row = shared_storage_module.store_artifact(db, b"payload", "application/json")

    assert row is existing
    storage.matches_bytes.assert_called_once_with(existing.storage_path, b"payload")
    storage.put_bytes.assert_not_called()


def test_script_context_traces_content_addressed_reuse_after_checkpoint(monkeypatch) -> None:
    existing = Artifact(
        id=9,
        file_id=1,
        offset=0,
        content_hash=xxhash.xxh3_128_hexdigest(b"payload"),
        size_bytes=len(b"payload"),
        is_deleted=False,
    )
    db = _FakeDb({Artifact: [existing]})
    storage = MagicMock()
    storage.matches_bytes.return_value = True
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)
    runtime = ScriptRuntime(
        db=db,  # type: ignore[arg-type]
        script_id=7,
        script_path="/tmp/0.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(),
        rate_limiter=SimpleNamespace(),
    )
    checkpoint = runtime.stored_artifact_checkpoint()

    with bind_runtime(runtime):
        row = ScriptContext(db=db, script_id=7).store_artifact(
            b"payload",
            "application/json",
        )

    assert row is existing
    assert runtime.stored_artifact_ids_since(checkpoint) == (9,)
    storage.matches_bytes.assert_called_once_with(existing.storage_path, b"payload")
    storage.put_bytes.assert_not_called()


class _FakeQuery:
    def __init__(self, model, rows_by_model):
        self.model = model
        self.rows_by_model = rows_by_model
        self.expressions = []

    def filter(self, *expressions):
        self.expressions.extend(expressions)
        return self

    def one_or_none(self):
        rows = self.rows_by_model[self.model]
        for row in rows:
            if all(_matches_expression(row, expression) for expression in self.expressions):
                return row
        return None


class _FakeDb:
    def __init__(self, rows_by_model):
        self._rows_by_model = rows_by_model
        self.added = []
        self.flush_calls = 0

    def query(self, model):
        if model not in self._rows_by_model:
            raise AssertionError(f"Unexpected model query: {model}")
        return _FakeQuery(model, self._rows_by_model)

    def add(self, row) -> None:
        if getattr(row, "id", None) is None:
            row.id = len(self._rows_by_model[type(row)]) + 1
        self._rows_by_model[type(row)].append(row)
        self.added.append(row)

    def flush(self) -> None:
        self.flush_calls += 1


def _matches_expression(row, expression) -> bool:
    operator_name = getattr(expression.operator, "__name__", None)
    column_name = getattr(expression.left, "name", None) or getattr(expression.left, "key", None)
    actual = getattr(row, column_name)
    expected = getattr(expression.right, "value", expression.right)
    if operator_name in {"eq", "is_"}:
        return actual == expected
    raise AssertionError(f"Unsupported filter operator: {operator_name}")
