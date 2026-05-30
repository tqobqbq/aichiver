from unittest.mock import MagicMock

import xxhash

import webarchiver.script_runtime.context as script_context_module
import webarchiver.storage.shared as shared_storage_module
from webarchiver.db.models import Artifact, TopicLinkEdge
from webarchiver.script_runtime.context import ScriptContext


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


def test_script_context_uses_storage_helpers(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple[object, ...]]] = []

    monkeypatch.setattr(script_context_module, "get_or_create_apex_domain", lambda *args: calls.append(("apex", args)) or "apex-row")
    monkeypatch.setattr(script_context_module, "get_or_create_full_domain", lambda *args: calls.append(("full", args)) or "full-row")
    monkeypatch.setattr(script_context_module, "get_or_create_url", lambda *args: calls.append(("url", args)) or "url-row")
    monkeypatch.setattr(script_context_module, "store_artifact", lambda *args: calls.append(("artifact", args)) or "artifact-row")

    assert ctx.get_or_create_apex_domain("https://example.com") == "apex-row"
    assert ctx.get_or_create_full_domain("https://example.com") == "full-row"
    assert ctx.get_or_create_url("https://example.com", "post") == "url-row"
    assert ctx.store_artifact(b"data", "text/html") == "artifact-row"
    assert [name for name, _args in calls] == ["apex", "full", "url", "artifact"]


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


def test_script_context_records_compact_topic_link_edge_for_url_ids() -> None:
    db = _FakeDb({TopicLinkEdge: []})
    ctx = ScriptContext(db=db, script_id=7)

    ctx.record_topic_link_edge(source_url_id=1, target_url_id=2, score_json={"hit_score": 80, "scorer_version": "v1"})
    ctx.record_topic_link_edge(source_url_id=1, target_url_id=2, score_json={"hit_score": 40, "scorer_version": "v2"})

    edges = db._rows_by_model[TopicLinkEdge]
    assert len(edges) == 1
    assert edges[0].source_url_id == 1
    assert edges[0].target_url_id == 2
    assert edges[0].observation_count == 2
    assert edges[0].last_topic_score == 40
    assert edges[0].max_topic_score == 80
    assert edges[0].last_scorer_version == "v2"
    assert db.flush_calls == 2


def test_script_context_does_not_create_topic_link_edge_without_both_url_ids() -> None:
    db = _FakeDb({TopicLinkEdge: []})
    ctx = ScriptContext(db=db, script_id=7)

    assert ctx.record_topic_link_edge(source_url_id=None, target_url_id=2, score_json={"hit_score": 80}) is None
    assert db._rows_by_model[TopicLinkEdge] == []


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
