import webarchiver.script_context as script_context_module
import webarchiver.shared_storage as shared_storage_module
from webarchiver.db.models import TopicLinkObservation
from webarchiver.script_context import ScriptContext


def test_script_context_type_exists() -> None:
    assert ScriptContext is not None


def test_script_context_accepts_legacy_workspace_id_argument() -> None:
    db = object()
    ctx = ScriptContext(db=db, workspace_id=0, script_id=7)

    assert ctx.db is db
    assert ctx.workspace_id == 0
    assert ctx.script_id == 7


def test_script_context_trial_methods_delegate_to_governance_service(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple[object, ...]]] = []

    class FakeGovernanceService:
        def record_trial(self, db_arg, script_id, **kwargs):
            calls.append(("record_trial", (db_arg, script_id, kwargs)))
            return "trial-row"

        def get_trial_summary(self, db_arg, script_id):
            calls.append(("get_trial_summary", (db_arg, script_id)))
            return {"script_id": script_id}

        def can_enable_ddl(self, db_arg, script_id):
            calls.append(("can_enable_ddl", (db_arg, script_id)))
            return True

    monkeypatch.setattr(script_context_module, "GovernanceService", FakeGovernanceService)

    assert (
        ctx.record_trial(
            capture_kind="get",
            capture_id=1,
            success=True,
            self_validation_passed=True,
            validation_report_json=None,
        )
        == "trial-row"
    )
    assert ctx.trial_summary() == {"script_id": 7}
    assert ctx.can_enable_real_ddl() is True
    assert calls == [
        (
            "record_trial",
            (
                db,
                7,
                {
                    "capture_kind": "get",
                    "capture_id": 1,
                    "success": True,
                    "self_validation_passed": True,
                    "validation_report_json": None,
                },
            ),
        ),
        ("get_trial_summary", (db, 7)),
        ("can_enable_ddl", (db, 7)),
    ]


def test_script_context_uses_storage_helpers_without_workspace_id(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple[object, ...]]] = []

    monkeypatch.setattr(
        "webarchiver.script_context.get_or_create_apex_domain",
        lambda *args: calls.append(("apex", args)) or "apex-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_context.get_or_create_full_domain",
        lambda *args: calls.append(("full", args)) or "full-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_context.get_or_create_url",
        lambda *args: calls.append(("url", args)) or "url-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_context.store_get_artifact",
        lambda *args: calls.append(("artifact", args)) or "artifact-row",
    )

    assert ctx.get_or_create_apex_domain("https://example.com") == "apex-row"
    assert ctx.get_or_create_full_domain("https://example.com") == "full-row"
    assert ctx.get_or_create_url("https://example.com", "post") == "url-row"
    assert ctx.store_get_artifact(b"data", "text/html") == "artifact-row"

    assert calls == [
        ("apex", (db, "https://example.com")),
        ("full", (db, "https://example.com")),
        ("url", (db, "https://example.com", "post")),
        ("artifact", (db, b"data", "text/html")),
    ]


def test_script_context_exposes_discovered_url_ingest_helper(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[object, str, str]] = []

    monkeypatch.setattr(
        "webarchiver.script_context.ingest_discovered_url",
        lambda *args: calls.append(args) or "url-row",
    )

    assert ctx.ingest_discovered_url("https://example.com/about", "get") == "url-row"
    assert calls == [(db, "https://example.com/about", "get")]


class _FakeQuery:
    def __init__(self, model, rows_by_model) -> None:
        self._model = model
        self._rows_by_model = rows_by_model
        self._filters = []

    def filter(self, *expressions):
        self._filters.extend(expressions)
        return self

    def one_or_none(self):
        rows = self._rows_by_model[self._model]
        matches = [row for row in rows if all(_matches_expression(row, expression) for expression in self._filters)]
        if not matches:
            return None
        if len(matches) > 1:
            raise AssertionError(f"Expected one row for {self._model.__name__}, found {len(matches)}")
        return matches[0]


class _FakeDb:
    def __init__(self, rows_by_model) -> None:
        self._rows_by_model = rows_by_model
        self.added: list[object] = []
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


def test_script_context_records_topic_link_observation_url_ids() -> None:
    db = _FakeDb({TopicLinkObservation: []})
    ctx = ScriptContext(db=db, script_id=7)

    row = ctx.record_topic_link_observation(
        source_url_id=1,
        target_url_id=2,
        source_url="https://example.com/source",
        target_url="https://example.com/target",
        anchor_text="Topic anchor",
        surrounding_text="Topic anchor context",
        dom_region="main",
        score_json={"hit_score": 80},
    )

    assert row.source_url_id == 1
    assert row.target_url_id == 2
    assert row.source_url == "https://example.com/source"
    assert row.target_url == "https://example.com/target"
    assert db.flush_calls == 1


def _matches_expression(row, expression) -> bool:
    operator_name = getattr(expression.operator, "__name__", None)
    column_name = getattr(expression.left, "name", None) or getattr(expression.left, "key", None)
    if column_name is None:
        raise AssertionError(f"Unsupported filter column: {expression}")
    actual = getattr(row, column_name)
    expected = _extract_expected_value(expression.right)
    if operator_name in {"eq", "is_"}:
        return actual == expected
    raise AssertionError(f"Unsupported filter operator: {operator_name}")


def _extract_expected_value(value):
    visit_name = getattr(value, "__visit_name__", None)
    if visit_name == "null":
        return None
    return getattr(value, "value", value)


def test_ingest_discovered_url_creates_url_without_scheduler_rows() -> None:
    from webarchiver.db.models import ApexDomain, FullDomain, RequestMethodCode, SchemeCode, Url

    rows_by_model = {
        ApexDomain: [],
        FullDomain: [],
        SchemeCode: [],
        RequestMethodCode: [],
        Url: [],
    }
    db = _FakeDb(rows_by_model)

    url_row = shared_storage_module.ingest_discovered_url(db, "https://example.com/about", "get")

    assert url_row.original_url == "https://example.com/about"
    assert url_row.path == "/about"
    assert url_row.first_seen_at is not None
    assert url_row.last_seen_at is not None
    assert rows_by_model[Url] == [url_row]
    assert db.flush_calls == 5
    assert [type(row).__name__ for row in db.added] == [
        "ApexDomain",
        "FullDomain",
        "SchemeCode",
        "RequestMethodCode",
        "Url",
    ]


def test_ingest_discovered_url_refreshes_last_seen_for_existing_url() -> None:
    from datetime import UTC, datetime

    from webarchiver.db.models import ApexDomain, FullDomain, RequestMethodCode, SchemeCode, Url

    scheme = SchemeCode(id=1, name="https")
    method = RequestMethodCode(id=2, name="get")
    apex = ApexDomain(id=3, apex_hostname="example.com")
    full = FullDomain(id=4, apex_domain_id=apex.id, subdomain=None)
    first_seen = datetime(2026, 4, 15, 12, 0, tzinfo=UTC)
    existing = Url(
        id=5,
        full_domain_id=full.id,
        scheme_code=scheme.id,
        method_code=method.id,
        path="/about",
        original_url="https://example.com/about",
        first_seen_at=first_seen,
        last_seen_at=first_seen,
    )
    rows_by_model = {
        ApexDomain: [apex],
        FullDomain: [full],
        SchemeCode: [scheme],
        RequestMethodCode: [method],
        Url: [existing],
    }
    db = _FakeDb(rows_by_model)

    url_row = shared_storage_module.ingest_discovered_url(db, "https://example.com/about", "get")

    assert url_row is existing
    assert url_row.first_seen_at == first_seen
    assert url_row.last_seen_at is not None
    assert url_row.last_seen_at >= first_seen
    assert db.added == []
    assert db.flush_calls == 0


def test_url_table_keeps_discovery_timestamp_columns() -> None:
    from webarchiver.db.models import Base

    url_columns = set(Base.metadata.tables["urls"].columns.keys())

    assert "first_seen_at" in url_columns
    assert "last_seen_at" in url_columns
    assert "crawl_job_id" not in url_columns
    assert "frontier_status" not in url_columns
