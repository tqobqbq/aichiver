from types import SimpleNamespace
from unittest.mock import MagicMock

import xxhash

import webarchiver.script_runtime.context as script_context_module
import webarchiver.storage.shared as shared_storage_module
from webarchiver.db.models import Artifact
from webarchiver.capture.budget import BudgetExhausted
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.script_runtime.binding import bind_runtime


def test_script_context_tracks_script_id_only() -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)

    assert ctx.db is db
    assert ctx.script_id == 7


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
    runtime = SimpleNamespace(defer_commit=True)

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
        "webarchiver.script_api.submit_url",
        MagicMock(side_effect=BudgetExhausted("slice budget")),
    )

    try:
        ctx.ingest_discovered_url("https://example.com/next")
    except BudgetExhausted:
        pass
    else:
        raise AssertionError("BudgetExhausted must propagate from submit_url")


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
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)

    row = shared_storage_module.store_artifact(db, b"payload", "application/json")

    assert row is existing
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
