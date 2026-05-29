from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

import webarchiver.application.generated_site_crawlers as generated_site_crawlers_module
from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService
from webarchiver.db.models import CrawlerScript, GeneratedCrawlerAutomationRequest, GeneratedScriptRun, GeneratedSiteCrawler, GeneratedSiteCrawlerPayload, GetArtifact, PostArtifact


class _CreateDb:
    def __init__(self) -> None:
        self.added = []
        self.committed = False

    def add(self, row) -> None:
        row.id = 41
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True

    def refresh(self, row) -> None:
        now = datetime(2026, 5, 23, tzinfo=UTC)
        row.created_at = now
        row.updated_at = now


class _ScheduleQuery:
    def __init__(self, rows: list[object], existing_rows: list[object] | None = None) -> None:
        self.rows = rows
        self.existing_rows = existing_rows or []
        self._run_key: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None)
        if field_name == "run_key":
            self._run_key = getattr(right, "value", None)
        return self

    def order_by(self, *_args):
        return self

    def with_for_update(self, **_kwargs):
        return self

    def limit(self, limit: int):
        return SimpleNamespace(all=lambda: self.rows[:limit])

    def all(self):
        return self.rows

    def one_or_none(self):
        if self._run_key is None:
            return None
        for row in self.existing_rows:
            if getattr(row, "run_key", None) == self._run_key:
                return row
        return None


class _StaticQuery:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def limit(self, limit: int):
        return SimpleNamespace(all=lambda: self.rows[:limit])

    def all(self):
        return self.rows

    def one_or_none(self):
        return self.rows[0] if self.rows else None


class _ScheduleDb:
    def __init__(self, due_rows: list[object], existing_rows: list[object] | None = None) -> None:
        self.due_rows = due_rows
        self.existing_rows = existing_rows or []
        self.added: list[object] = []
        self.committed = False
        self.queries: list[object] = []

    def query(self, model):
        self.queries.append(model)
        if model is GeneratedSiteCrawler:
            return _ScheduleQuery(self.due_rows)
        if model is GeneratedCrawlerAutomationRequest:
            return _ScheduleQuery([], self.existing_rows)
        raise AssertionError(f"unexpected model {model!r}")

    def add(self, row) -> None:
        row.id = 600 + len(self.added)
        self.added.append(row)
        self.existing_rows.append(row)

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        self.committed = True


class _PayloadQuery:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows
        self.filters: list[tuple[str, str, object]] = []
        self._limit: int | None = None

    def filter(self, *expressions):
        for expression in expressions:
            left = getattr(expression, "left", None)
            right = getattr(expression, "right", None)
            field_name = getattr(left, "key", None)
            if field_name is not None:
                operator_name = getattr(getattr(expression, "operator", None), "__name__", "")
                if operator_name == "gt":
                    self.filters.append((field_name, "gt", getattr(right, "value", None)))
                elif operator_name == "le":
                    self.filters.append((field_name, "le", getattr(right, "value", None)))
                elif operator_name == "is_":
                    self.filters.append((field_name, "is", getattr(right, "value", None)))
                else:
                    self.filters.append((field_name, "eq", getattr(right, "value", None)))
        return self

    def order_by(self, *_args):
        return self

    def with_for_update(self, **_kwargs):
        return self

    def limit(self, limit: int):
        self._limit = limit
        return self

    def all(self):
        rows = [
            row
            for row in self.rows
            if all(_payload_query_filter_matches(row, field_name, operator, value) for field_name, operator, value in self.filters)
        ]
        if self._limit is not None:
            return rows[: self._limit]
        return rows

    def one_or_none(self):
        rows = self.all()
        return rows[0] if rows else None


class _PayloadDb:
    def __init__(
        self,
        *,
        crawler: GeneratedSiteCrawler,
        run: GeneratedScriptRun,
        existing_payloads: list[GeneratedSiteCrawlerPayload] | None = None,
        existing_requests: list[GeneratedCrawlerAutomationRequest] | None = None,
        get_artifacts: list[GetArtifact] | None = None,
        post_artifacts: list[PostArtifact] | None = None,
        script: CrawlerScript | None = None,
    ) -> None:
        self.crawler = crawler
        self.run = run
        self.script = script or CrawlerScript(id=getattr(crawler, "script_id", 12), script_path="/tmp/generated.py")
        self.payloads = existing_payloads or []
        self.requests = existing_requests or []
        self.get_artifacts = get_artifacts or []
        self.post_artifacts = post_artifacts or []
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        if model is GeneratedSiteCrawler:
            return _PayloadQuery([self.crawler])
        if model is GeneratedScriptRun:
            return _PayloadQuery([self.run])
        if model is GeneratedSiteCrawlerPayload:
            return _PayloadQuery(self.payloads)
        if model is GeneratedCrawlerAutomationRequest:
            return _PayloadQuery(self.requests)
        if model is CrawlerScript:
            return _PayloadQuery([self.script])
        if model is GetArtifact:
            return _PayloadQuery(self.get_artifacts)
        if model is PostArtifact:
            return _PayloadQuery(self.post_artifacts)
        raise AssertionError(f"unexpected model {model!r}")

    def add(self, row) -> None:
        row.id = 700 + len(self.added)
        row.created_at = datetime(2026, 5, 23, tzinfo=UTC)
        self.added.append(row)
        if isinstance(row, GeneratedCrawlerAutomationRequest):
            self.requests.append(row)
        else:
            self.payloads.append(row)

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        self.committed = True

    def refresh(self, row) -> None:
        if getattr(row, "created_at", None) is None:
            row.created_at = datetime(2026, 5, 23, tzinfo=UTC)


def _payload_query_filter_matches(row: object, field_name: str, operator: str, value: object) -> bool:
    current = getattr(row, field_name, None)
    if operator == "is":
        if field_name == "is_deleted" and value in (False, None):
            return current in (False, None)
        return current is value
    if operator == "gt":
        return current is not None and value is not None and current > value
    if operator == "le":
        return current is not None and value is not None and current <= value
    return current == value


class _CursorQuery:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows
        self.filters: list[tuple[str, object]] = []

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None)
        if field_name is not None:
            self.filters.append((field_name, getattr(right, "value", None)))
        return self

    def with_for_update(self):
        return self

    def one_or_none(self):
        for row in self.rows:
            if all(getattr(row, field_name, None) == value for field_name, value in self.filters):
                return row
        return None


class _CursorDb:
    def __init__(
        self,
        *,
        crawler: GeneratedSiteCrawler | None,
        request: GeneratedCrawlerAutomationRequest | None,
    ) -> None:
        self.crawler = crawler
        self.request = request
        self.committed = False
        self.refreshed: list[object] = []

    def query(self, model):
        if model is GeneratedSiteCrawler:
            return _CursorQuery([self.crawler] if self.crawler is not None else [])
        if model is GeneratedCrawlerAutomationRequest:
            return _CursorQuery([self.request] if self.request is not None else [])
        raise AssertionError(f"unexpected model {model!r}")

    def commit(self) -> None:
        self.committed = True

    def refresh(self, row) -> None:
        self.refreshed.append(row)


class _WorkerQuery:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows
        self.filters: list[tuple[str, str, object]] = []
        self._limit: int | None = None
        self.with_for_update_calls: list[dict[str, object]] = []

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None)
        if field_name is not None:
            operator_name = getattr(getattr(expression, "operator", None), "__name__", "")
            if operator_name == "in_op":
                self.filters.append((field_name, "in", list(getattr(right, "value", []) or [])))
            elif operator_name == "is_":
                self.filters.append((field_name, "is", getattr(right, "value", None)))
            elif operator_name == "is_not":
                self.filters.append((field_name, "is_not", getattr(right, "value", None)))
            elif operator_name == "le":
                self.filters.append((field_name, "le", getattr(right, "value", None)))
            else:
                self.filters.append((field_name, "eq", getattr(right, "value", None)))
        return self

    def order_by(self, *_args):
        return self

    def with_for_update(self, **kwargs):
        self.with_for_update_calls.append(kwargs)
        return self

    def limit(self, limit: int):
        self._limit = limit
        return self

    def all(self):
        rows = [
            row
            for row in self.rows
            if all(
                _worker_query_filter_matches(row, field_name, operator, value)
                for field_name, operator, value in self.filters
            )
        ]
        if self._limit is not None:
            return rows[: self._limit]
        return rows

    def one_or_none(self):
        rows = self.all()
        return rows[0] if rows else None


class _WorkerDb:
    def __init__(
        self,
        *,
        requests: list[GeneratedCrawlerAutomationRequest],
        crawlers: list[GeneratedSiteCrawler] | None = None,
        runs: list[GeneratedScriptRun] | None = None,
    ) -> None:
        self.requests = requests
        self.crawlers = crawlers or []
        self.runs = runs or []
        self.committed = False
        self.queries: list[object] = []

    def query(self, model):
        self.queries.append(model)
        if model is GeneratedCrawlerAutomationRequest:
            return _WorkerQuery(self.requests)
        if model is GeneratedSiteCrawler:
            return _WorkerQuery(self.crawlers)
        if model is GeneratedScriptRun:
            return _WorkerQuery(self.runs)
        raise AssertionError(f"unexpected model {model!r}")

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        return None


def _worker_query_filter_matches(row: object, field_name: str, operator: str, value: object) -> bool:
    actual = getattr(row, field_name, None)
    if operator == "in":
        return actual in value
    if operator == "is":
        return actual is value
    if operator == "is_not":
        return actual is not value
    if operator == "le":
        return actual <= value
    return actual == value


class _FakePayloadStorage:
    def __init__(self) -> None:
        self.put_calls: list[tuple[str, bytes, str | None]] = []
        self.objects: dict[str, bytes] = {}

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> SimpleNamespace:
        self.put_calls.append((key, data, content_type))
        self.objects[key] = data
        return SimpleNamespace(
            storage_key=key,
            content_hash=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
        )

    def get_bytes(self, key: str) -> bytes:
        return self.objects[key]


def _active_payload_crawler(**overrides) -> GeneratedSiteCrawler:
    values = {
        "id": 41,
        "crawler_key": "example.com:topic",
        "script_id": 12,
        "latest_run_id": 30,
        "status": "active",
        "deployment_status": "deployed",
        "schedule_status": "active",
        "review_status": "approved",
        "scope_json": {"apex_domain": "example.com"},
        "topic_objective_json": {"topic": "snn"},
        "schedule_json": {"interval_hours": 24},
        "quality_slo_json": {"min_saved_information_hit_rate": 0.8},
        "storage_policy_json": {
            "profile": "generated-site-crawler-single-payload-storage-contract-v1",
            "single_primary_payload": True,
            "primary_payload_pointer_field": "payload_storage_key",
            "db_inline_primary_payload_allowed": False,
            "payload_kind": "ai_useful_payload",
            "max_payload_bytes": 256,
            "max_template_noise_ratio": 0.2,
            "payload_storage_backend": "artifact_storage",
            "payload_hash_algorithm": "sha256",
            "storage_skip_decision_enabled": True,
        },
    }
    values.update(overrides)
    return GeneratedSiteCrawler(**values)


def _generated_run(**overrides) -> GeneratedScriptRun:
    values = {
        "id": 30,
        "script_id": 12,
        "provider": "test",
        "pipeline_stage": "evaluate",
        "status": "generated",
    }
    values.update(overrides)
    return GeneratedScriptRun(**values)


def _schedule_cursor_crawler(**overrides) -> GeneratedSiteCrawler:
    values = {
        "id": 41,
        "crawler_key": "example.com:topic",
        "script_id": 12,
        "latest_run_id": 30,
        "status": "active",
        "deployment_status": "deployed",
        "schedule_status": "active",
        "review_status": "approved",
        "scope_json": {"apex_domain": "example.com"},
        "topic_objective_json": {"topic": "snn"},
        "schedule_json": {"trigger": "interval", "interval_hours": 24},
        "quality_slo_json": {"min_saved_information_hit_rate": 0.8},
        "storage_policy_json": {
            "profile": "generated-site-crawler-single-payload-storage-contract-v1",
            "single_primary_payload": True,
            "primary_payload_pointer_field": "payload_storage_key",
            "db_inline_primary_payload_allowed": False,
            "payload_kind": "ai_useful_payload",
            "max_payload_bytes": 256,
            "max_template_noise_ratio": 0.2,
        },
        "next_due_at": datetime(2026, 5, 23, 10, 0, tzinfo=UTC),
    }
    values.update(overrides)
    return GeneratedSiteCrawler(**values)


def _schedule_cursor_request(**overrides) -> GeneratedCrawlerAutomationRequest:
    due_at = overrides.pop("due_at", datetime(2026, 5, 23, 10, 0, tzinfo=UTC))
    completed_at = overrides.pop("completed_at", datetime(2026, 5, 23, 10, 15, tzinfo=UTC))
    values = {
        "id": 601,
        "run_key": "generated-site-crawler:schedule:crawler-41:script-12:run-30:due-20260523T100000Z",
        "script_id": 12,
        "latest_run_id": 30,
        "automation_kind": "schedule",
        "automation_status": "site_crawler_schedule_due",
        "deployment_status": "deployed",
        "trigger": "generated_site_crawler_next_due_at",
        "request_status": "completed",
        "request_json": {
            "profile": "generated-site-crawler-schedule-request-v1",
            "crawler": {
                "id": 41,
                "script_id": 12,
                "latest_run_id": 30,
                "next_due_at": due_at.isoformat(),
            },
            "execution_policy": {"launch_crawler": False, "advances_next_due_at": False},
        },
        "completed_at": completed_at,
        "completion_status": "completed",
        "completion_json": {
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
            "completion_status": "completed",
        },
    }
    values.update(overrides)
    return GeneratedCrawlerAutomationRequest(**values)


def _schedule_worker_request(**overrides) -> GeneratedCrawlerAutomationRequest:
    return _schedule_cursor_request(
        request_status="pending",
        completed_at=None,
        completion_status=None,
        completion_json=None,
        requested_at=datetime(2026, 5, 23, 10, 0, tzinfo=UTC),
        **overrides,
    )


def test_create_site_crawler_persists_control_plane_and_single_payload_contract() -> None:
    db = _CreateDb()
    service = GeneratedSiteCrawlerService()

    result = service.create_site_crawler(
        db,
        crawler_key="Example.COM:Topic",
        apex_domain_id=7,
        script_id=12,
        latest_run_id=30,
        site_name="Example",
        owner="ops",
        scope={"apex_domain": "example.com", "allowed_path_prefixes": ["/blog"]},
        seed_urls=["https://example.com/blog"],
        topic_objective={"topic": "snn", "objective": "find useful posts"},
        schedule={"trigger": "interval", "interval_hours": 24},
        field_schema={"fields": ["title", "body"]},
        quality_slo={"min_saved_information_hit_rate": 0.8, "max_template_noise_ratio": 0.2},
        storage_policy={
            "single_primary_payload": True,
            "primary_payload_pointer_field": "payload_storage_key",
            "db_inline_primary_payload_allowed": False,
            "payload_kind": "ai_useful_payload",
            "max_payload_bytes": 8192,
            "max_template_noise_ratio": 0.2,
            "compression": "zstd",
        },
        metadata={"created_by": "test"},
    )

    assert db.committed is True
    row = db.added[0]
    assert row.crawler_key == "example.com:topic"
    assert row.scope_json["apex_domain"] == "example.com"
    assert row.storage_policy_json["profile"] == "generated-site-crawler-single-payload-storage-contract-v1"
    assert row.storage_policy_json["primary_payload_pointer_field"] == "payload_storage_key"
    assert row.storage_policy_json["db_inline_primary_payload_allowed"] is False
    assert result["profile"] == "generated-site-crawler-registry-v1"
    assert result["storage_contract"]["single_primary_payload"] is True
    assert result["storage_contract"]["payload_kind"] == "ai_useful_payload"
    assert result["storage_contract"]["max_payload_bytes"] == 8192
    assert "not_crawler_execution" in result["limitations"]


@pytest.mark.parametrize(
    ("storage_policy_patch", "message"),
    [
        ({"single_primary_payload": False}, "storage_policy.single_primary_payload must be true"),
        ({"primary_payload_pointer_field": "structured_json"}, "primary_payload_pointer_field must be payload_storage_key"),
        ({"db_inline_primary_payload_allowed": True}, "db_inline_primary_payload_allowed must be false"),
        ({"payload_kind": "screenshot"}, "storage_policy.payload_kind must be"),
    ],
)
def test_create_site_crawler_rejects_non_single_payload_storage_contract(
    storage_policy_patch: dict[str, object],
    message: str,
) -> None:
    service = GeneratedSiteCrawlerService()
    storage_policy = {
        "single_primary_payload": True,
        "primary_payload_pointer_field": "payload_storage_key",
        "db_inline_primary_payload_allowed": False,
        "payload_kind": "ai_useful_payload",
        "max_payload_bytes": 4096,
        "max_template_noise_ratio": 0.25,
    }
    storage_policy.update(storage_policy_patch)

    with pytest.raises(ValueError, match=message):
        service.create_site_crawler(
            _CreateDb(),
            crawler_key="example.com:topic",
            script_id=12,
            scope={"apex_domain": "example.com"},
            topic_objective={"topic": "snn"},
            schedule={"interval_hours": 24},
            quality_slo={"min_saved_information_hit_rate": 0.8},
            storage_policy=storage_policy,
        )


def test_record_due_schedule_requests_enqueues_pending_request_without_advancing_cursor() -> None:
    service = GeneratedSiteCrawlerService()
    due_crawler = SimpleNamespace(
        id=41,
        crawler_key="example.com:topic",
        script_id=12,
        latest_run_id=30,
        route_package_id=9,
        site_name="Example",
        status="active",
        deployment_status="deployed",
        schedule_status="active",
        review_status="approved",
        next_due_at=datetime(2026, 5, 23, 10, 0, tzinfo=UTC),
        schedule_json={"trigger": "interval", "interval_hours": 24},
        scope_json={"apex_domain": "example.com", "allowed_path_prefixes": ["/blog"]},
        topic_objective_json={"topic": "snn", "objective": "find useful posts"},
        seed_urls_json=["https://example.com/blog"],
        storage_policy_json={
            "profile": "generated-site-crawler-single-payload-storage-contract-v1",
            "single_primary_payload": True,
            "primary_payload_pointer_field": "payload_storage_key",
            "db_inline_primary_payload_allowed": False,
            "payload_kind": "ai_useful_payload",
            "max_payload_bytes": 8192,
            "max_template_noise_ratio": 0.2,
            "payload_storage_backend": "artifact_storage",
            "payload_hash_algorithm": "sha256",
        },
    )
    db = _ScheduleDb([due_crawler])

    result = service.record_due_schedule_requests(db, limit=10, now=datetime(2026, 5, 23, 11, 0, tzinfo=UTC))

    assert db.committed is True
    assert db.queries == [GeneratedSiteCrawler, GeneratedCrawlerAutomationRequest]
    assert len(db.added) == 1
    request = db.added[0]
    assert request.run_key == "generated-site-crawler:schedule:crawler-41:script-12:run-30:due-20260523T100000Z"
    assert request.automation_kind == "schedule"
    assert request.request_json["seed_url_count"] == 1
    assert request.request_json["execution_policy"]["launch_crawler"] is False
    assert result["profile"] == "generated-site-crawler-schedule-request-ledger-v1"
    assert result["inserted_request_count"] == 1
    assert result["blocked_crawler_count"] == 0
    assert result["requests"][0]["request_status"] == "inserted"
    assert result["requests"][0]["automation_kind"] == "schedule"
    assert "not_schedule_daemon" in result["limitations"]


def test_record_due_schedule_requests_dedupes_existing_run_key() -> None:
    service = GeneratedSiteCrawlerService()
    due_crawler = SimpleNamespace(
        id=41,
        crawler_key="example.com:topic",
        script_id=12,
        latest_run_id=30,
        route_package_id=9,
        site_name="Example",
        status="active",
        deployment_status="deployed",
        schedule_status="active",
        review_status="approved",
        next_due_at=datetime(2026, 5, 23, 10, 0, tzinfo=UTC),
        schedule_json={"trigger": "interval", "interval_hours": 24},
        scope_json={"apex_domain": "example.com"},
        topic_objective_json={"topic": "snn"},
        seed_urls_json=[],
        storage_policy_json={
            "profile": "generated-site-crawler-single-payload-storage-contract-v1",
            "single_primary_payload": True,
            "primary_payload_pointer_field": "payload_storage_key",
            "db_inline_primary_payload_allowed": False,
            "payload_kind": "ai_useful_payload",
            "max_payload_bytes": 8192,
            "max_template_noise_ratio": 0.2,
        },
    )
    existing = GeneratedCrawlerAutomationRequest(
        run_key="generated-site-crawler:schedule:crawler-41:script-12:run-30:due-20260523T100000Z",
        script_id=12,
        latest_run_id=30,
        automation_kind="schedule",
        automation_status="site_crawler_schedule_due",
        deployment_status="deployed",
        trigger="generated_site_crawler_next_due_at",
        request_status="pending",
        request_json={},
    )
    db = _ScheduleDb([due_crawler], [existing])

    result = service.record_due_schedule_requests(db, limit=10, now=datetime(2026, 5, 23, 11, 0, tzinfo=UTC))

    assert db.committed is True
    assert len(db.added) == 0
    assert result["already_recorded_request_count"] == 1
    assert result["requests"][0]["request_status"] == "already_recorded"
    assert result["requests"][0]["request_id"] == existing.id


def test_record_due_schedule_requests_blocks_missing_latest_run() -> None:
    service = GeneratedSiteCrawlerService()
    blocked_crawler = SimpleNamespace(
        id=42,
        crawler_key="example.com:topic",
        script_id=12,
        latest_run_id=None,
        route_package_id=None,
        site_name="Example",
        status="active",
        deployment_status="deployed",
        schedule_status="active",
        review_status="approved",
        next_due_at=datetime(2026, 5, 23, 10, 0, tzinfo=UTC),
        schedule_json={"trigger": "interval", "interval_hours": 24},
        scope_json={"apex_domain": "example.com"},
        topic_objective_json={"topic": "snn"},
        seed_urls_json=[],
        storage_policy_json={
            "profile": "generated-site-crawler-single-payload-storage-contract-v1",
            "single_primary_payload": True,
            "primary_payload_pointer_field": "payload_storage_key",
            "db_inline_primary_payload_allowed": False,
            "payload_kind": "ai_useful_payload",
            "max_payload_bytes": 8192,
            "max_template_noise_ratio": 0.2,
        },
    )
    db = _ScheduleDb([blocked_crawler])

    result = service.record_due_schedule_requests(db, limit=10, now=datetime(2026, 5, 23, 11, 0, tzinfo=UTC))

    assert db.committed is True
    assert len(db.added) == 0
    assert result["blocked_crawler_count"] == 1
    assert result["requests"][0]["request_status"] == "blocked"
    assert "missing_latest_generated_run" in result["requests"][0]["blockers"]


def test_record_due_schedule_requests_blocks_incomplete_storage_contract() -> None:
    service = GeneratedSiteCrawlerService()
    blocked_crawler = SimpleNamespace(
        id=43,
        crawler_key="example.com:topic",
        script_id=12,
        latest_run_id=30,
        route_package_id=None,
        site_name="Example",
        status="active",
        deployment_status="deployed",
        schedule_status="active",
        review_status="approved",
        next_due_at=datetime(2026, 5, 23, 10, 0, tzinfo=UTC),
        schedule_json={"trigger": "interval", "interval_hours": 24},
        scope_json={"apex_domain": "example.com"},
        topic_objective_json={"topic": "snn"},
        seed_urls_json=[],
        storage_policy_json={
            "profile": "generated-site-crawler-single-payload-storage-contract-v1",
            "single_primary_payload": True,
            "primary_payload_pointer_field": "payload_storage_key",
        },
    )
    db = _ScheduleDb([blocked_crawler])

    result = service.record_due_schedule_requests(db, limit=10, now=datetime(2026, 5, 23, 11, 0, tzinfo=UTC))

    assert db.committed is True
    assert len(db.added) == 0
    assert result["blocked_crawler_count"] == 1
    assert result["requests"][0]["request_status"] == "blocked"
    assert "missing_single_payload_storage_contract" in result["requests"][0]["blockers"]


def test_advance_schedule_cursor_from_completed_request_updates_due_window() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler()
    request = _schedule_cursor_request()
    db = _CursorDb(crawler=crawler, request=request)

    result = service.advance_schedule_cursor_from_request(
        db,
        request_id=601,
        now=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
    )

    assert db.committed is True
    assert db.refreshed == [crawler]
    assert crawler.last_scheduled_at == datetime(2026, 5, 23, 10, 0, tzinfo=UTC)
    assert crawler.last_success_at == datetime(2026, 5, 23, 10, 15, tzinfo=UTC)
    assert crawler.last_failure_at is None
    assert crawler.next_due_at == datetime(2026, 5, 24, 10, 0, tzinfo=UTC)
    assert request.completion_json["schedule_cursor_advancement"]["next_due_at"] == "2026-05-24T10:00:00+00:00"
    assert result["profile"] == "generated-site-crawler-schedule-cursor-advancement-v1"
    assert result["advancement_status"] == "advanced"
    assert result["previous_next_due_at"] == "2026-05-23T10:00:00+00:00"
    assert result["next_due_at"] == "2026-05-24T10:00:00+00:00"
    assert "not_schedule_daemon" in result["limitations"]


def test_advance_schedule_cursor_from_failed_request_uses_retry_delay() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler(schedule_json={"interval_hours": 24, "failure_retry_minutes": 30})
    request = _schedule_cursor_request(
        request_status="failed",
        completion_status="failed",
        completed_at=datetime(2026, 5, 23, 10, 15, tzinfo=UTC),
        completion_json={"completion_status": "failed"},
    )
    db = _CursorDb(crawler=crawler, request=request)

    result = service.advance_schedule_cursor_from_request(
        db,
        request_id=601,
        now=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
    )

    assert db.committed is True
    assert crawler.last_success_at is None
    assert crawler.last_failure_at == datetime(2026, 5, 23, 10, 15, tzinfo=UTC)
    assert crawler.next_due_at == datetime(2026, 5, 23, 10, 45, tzinfo=UTC)
    assert result["completion_status"] == "failed"
    assert result["next_due_at"] == "2026-05-23T10:45:00+00:00"


def test_advance_schedule_cursor_skips_missed_windows_to_operator_advance_time() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler(next_due_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC))
    request = _schedule_cursor_request(
        due_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
        completed_at=datetime(2026, 5, 20, 10, 15, tzinfo=UTC),
        run_key="generated-site-crawler:schedule:crawler-41:script-12:run-30:due-20260520T100000Z",
    )
    db = _CursorDb(crawler=crawler, request=request)

    result = service.advance_schedule_cursor_from_request(
        db,
        request_id=601,
        now=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
    )

    assert db.committed is True
    assert crawler.next_due_at == datetime(2026, 5, 24, 10, 0, tzinfo=UTC)
    assert result["next_due_at"] == "2026-05-24T10:00:00+00:00"


def test_advance_schedule_cursor_is_idempotent_after_metadata_written() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler(
        last_scheduled_at=datetime(2026, 5, 23, 10, 0, tzinfo=UTC),
        last_success_at=datetime(2026, 5, 23, 10, 15, tzinfo=UTC),
        next_due_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC),
    )
    request = _schedule_cursor_request(
        completion_json={
            "schedule_cursor_advancement": {
                "profile": "generated-site-crawler-schedule-cursor-advancement-v1",
                "completion_status": "completed",
                "previous_next_due_at": "2026-05-23T10:00:00+00:00",
                "next_due_at": "2026-05-24T10:00:00+00:00",
            }
        }
    )
    db = _CursorDb(crawler=crawler, request=request)

    result = service.advance_schedule_cursor_from_request(
        db,
        request_id=601,
        now=datetime(2026, 5, 23, 11, 0, tzinfo=UTC),
    )

    assert db.committed is False
    assert result["advancement_status"] == "already_advanced"
    assert result["next_due_at"] == "2026-05-24T10:00:00+00:00"


def test_advance_schedule_cursor_blocks_stale_due_window() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler(next_due_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC))
    request = _schedule_cursor_request()
    db = _CursorDb(crawler=crawler, request=request)

    result = service.advance_schedule_cursor_from_request(
        db,
        request_id=601,
        now=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
    )

    assert db.committed is False
    assert crawler.next_due_at == datetime(2026, 5, 24, 10, 0, tzinfo=UTC)
    assert result["advancement_status"] == "blocked"
    assert "crawler_due_window_changed" in result["blockers"]


def test_advance_schedule_cursor_blocks_non_terminal_request() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler()
    request = _schedule_cursor_request(
        request_status="claimed",
        completion_status=None,
        completion_json={"completion_status": None},
    )
    db = _CursorDb(crawler=crawler, request=request)

    result = service.advance_schedule_cursor_from_request(
        db,
        request_id=601,
        now=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
    )

    assert db.committed is False
    assert result["advancement_status"] == "blocked"
    assert "request_not_terminal" in result["blockers"]


def test_advance_terminal_schedule_cursors_advances_terminal_request_and_marks_processed() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler()
    request = _schedule_cursor_request()
    db = _WorkerDb(requests=[request], crawlers=[crawler])
    advanced_at = datetime(2026, 5, 23, 10, 20, tzinfo=UTC)

    result = service.advance_terminal_schedule_cursors(
        db,
        limit=10,
        now=advanced_at,
    )

    assert result["profile"] == "generated-site-crawler-schedule-cursor-maintenance-tick-v1"
    assert result["terminal_request_count"] == 1
    assert result["processed_request_count"] == 1
    assert result["advanced_request_count"] == 1
    assert result["advancement_status_counts"] == {"advanced": 1}
    assert result["cursor_maintenance_policy"]["uses_existing_cursor_gate"] is True
    assert result["cursor_maintenance_policy"]["launches_crawler"] is False
    assert result["cursor_maintenance_policy"]["claims_worker"] is False
    assert result["cursor_maintenance_policy"]["completes_request"] is False
    assert "cursor_maintenance_tick_only" in result["limitations"]
    assert "not_crawler_execution" in result["limitations"]
    assert crawler.next_due_at == datetime(2026, 5, 24, 10, 0, tzinfo=UTC)
    assert request.schedule_cursor_processed_at == advanced_at
    assert result["requests"][0]["schedule_cursor_processed"] is True
    assert result["requests"][0]["schedule_cursor_processed_at"] == "2026-05-23T10:20:00+00:00"


def test_advance_terminal_schedule_cursors_marks_blocked_request_processed_without_advancing() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler(next_due_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC))
    request = _schedule_cursor_request()
    db = _WorkerDb(requests=[request], crawlers=[crawler])
    advanced_at = datetime(2026, 5, 23, 10, 20, tzinfo=UTC)

    result = service.advance_terminal_schedule_cursors(
        db,
        limit=10,
        now=advanced_at,
    )

    assert result["processed_request_count"] == 1
    assert result["blocked_request_count"] == 1
    assert result["advancement_status_counts"] == {"blocked": 1}
    assert request.schedule_cursor_processed_at == advanced_at
    assert crawler.next_due_at == datetime(2026, 5, 24, 10, 0, tzinfo=UTC)
    assert result["requests"][0]["blockers"] == ["crawler_due_window_changed"]


def test_advance_terminal_schedule_cursors_skips_already_processed_requests() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler()
    request = _schedule_cursor_request(
        schedule_cursor_processed_at=datetime(2026, 5, 23, 10, 25, tzinfo=UTC),
    )
    db = _WorkerDb(requests=[request], crawlers=[crawler])

    result = service.advance_terminal_schedule_cursors(
        db,
        limit=10,
        now=datetime(2026, 5, 23, 10, 30, tzinfo=UTC),
    )

    assert result["terminal_request_count"] == 0
    assert result["processed_request_count"] == 0
    assert result["advancement_status_counts"] == {}
    assert request.schedule_cursor_processed_at == datetime(2026, 5, 23, 10, 25, tzinfo=UTC)
    assert crawler.next_due_at == datetime(2026, 5, 23, 10, 0, tzinfo=UTC)


def test_schedule_worker_tick_returns_idle_without_commit_when_no_pending_request() -> None:
    service = GeneratedSiteCrawlerService()
    db = _WorkerDb(requests=[])

    result = service.schedule_worker_tick(
        db,
        worker_id="site-worker-a",
        visibility_timeout_seconds=60,
        now=datetime(2026, 5, 23, 10, 5, tzinfo=UTC),
    )

    assert db.committed is False
    assert result["profile"] == "generated-site-crawler-schedule-worker-tick-v1"
    assert result["tick_result"] == "no_pending_site_crawler_schedule_request"
    assert result["plan_status"] == "idle"
    assert result["claim_token"] is None
    assert result["execution_plan"] is None
    assert "not_crawler_execution" in result["limitations"]


def test_schedule_worker_tick_claims_stale_request_as_blocked_without_advancing_cursor() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler(next_due_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC))
    run = _generated_run(id=30, script_id=12)
    request = _schedule_worker_request()
    db = _WorkerDb(requests=[request], crawlers=[crawler], runs=[run])

    result = service.schedule_worker_tick(
        db,
        worker_id="site-worker-a",
        visibility_timeout_seconds=60,
        now=datetime(2026, 5, 23, 10, 5, tzinfo=UTC),
    )

    assert db.committed is True
    assert request.request_status == "claimed"
    assert crawler.next_due_at == datetime(2026, 5, 24, 10, 0, tzinfo=UTC)
    assert result["tick_result"] == "claimed"
    assert result["plan_status"] == "blocked"
    assert "crawler_due_window_changed" in result["blockers"]
    assert result["execution_plan"]["policy_flags"]["advances_cursor"] is False
    assert request.claim_json["blockers"] == result["blockers"]


def test_schedule_worker_tick_filters_non_site_schedule_requests_before_claiming() -> None:
    service = GeneratedSiteCrawlerService()
    sensor_like_request = _schedule_worker_request(
        id=602,
        run_key="generated-site-crawler:schedule:non-site",
        automation_status="generic_schedule_due",
    )
    site_request = _schedule_worker_request(id=603)
    crawler = _schedule_cursor_crawler()
    run = _generated_run(id=30, script_id=12)
    db = _WorkerDb(requests=[sensor_like_request, site_request], crawlers=[crawler], runs=[run])

    result = service.schedule_worker_tick(
        db,
        worker_id="site-worker-a",
        visibility_timeout_seconds=60,
        now=datetime(2026, 5, 23, 10, 5, tzinfo=UTC),
    )

    assert db.committed is True
    assert sensor_like_request.request_status == "pending"
    assert site_request.request_status == "claimed"
    assert result["request"]["id"] == 603
    assert result["skipped_request_count"] == 0
    assert result["skipped_request_profiles"] == []


def test_record_useful_payload_stores_single_primary_payload_pointer(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run())

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"useful"}',
        content_type="application/json",
        source_capture_kind="get",
        source_capture_id=99,
        template_noise_ratio=0.1,
        source_response_digest="sha256:" + hashlib.sha256(b"<html>raw</html>").hexdigest(),
        schema_version="schema-v1",
        selector_version="selector-v1",
        provenance={"source_response": "sha256:" + hashlib.sha256(b"<html>raw</html>").hexdigest()},
    )

    assert db.committed is True
    assert len(db.added) == 1
    row = db.added[0]
    assert row.storage_decision == "stored"
    assert row.decision_reason == "stored_single_primary_payload"
    assert row.payload_kind == "ai_useful_payload"
    assert row.payload_role == "primary"
    assert row.payload_storage_backend == "artifact_storage"
    assert row.payload_hash_algorithm == "sha256"
    assert row.content_signature_algorithm == "normalized-payload-sha256-v1"
    assert row.content_signature.startswith("sha256:")
    assert row.duplicate_of_payload_id is None
    assert row.near_duplicate_decision == "signature_recorded_only"
    assert row.payload_storage_key.startswith("generated-site-crawler-payloads/crawler-41/")
    assert row.storage_policy_json["db_inline_primary_payload_allowed"] is False
    assert storage.put_calls == [(row.payload_storage_key, b'{"title":"useful"}', "application/json")]
    assert result["profile"] == "generated-site-crawler-useful-payload-writer-v1"
    assert result["storage_decision"] == "stored"
    assert result["payload_storage_key"] == row.payload_storage_key
    assert result["content_signature"] == row.content_signature
    assert result["near_duplicate_decision"] == "signature_recorded_only"
    assert "payload" not in result
    assert "payload_body_not_returned" in result["limitations"]
    assert "exact_normalized_signature_only" in result["limitations"]


def test_record_useful_payload_skips_field_similar_payload_when_policy_enabled(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    policy = {
        **_active_payload_crawler().storage_policy_json,
        "field_similarity_storage_skip_enabled": True,
        "field_similarity_storage_skip_min_shared_fields": 2,
        "field_similarity_storage_skip_candidate_limit": 10,
    }

    def minimized_field_evidence() -> dict[str, object]:
        return {
            "profile": "generated-site-crawler-field-evidence-minimized-v1",
            "field_count": 2,
            "fields": [
                {
                    "field_name": "title",
                    "field_name_hash_prefix": hashlib.sha256(b"title").hexdigest()[:16],
                    "present": True,
                    "non_empty": True,
                    "confidence_bucket": "very_high",
                    "evidence_source_bucket": "json_ld",
                    "value_length_bucket": "le_32",
                    "value_digest_prefix": hashlib.sha256(b"shared title").hexdigest()[:16],
                    "raw_value_returned": False,
                },
                {
                    "field_name": "author",
                    "field_name_hash_prefix": hashlib.sha256(b"author").hexdigest()[:16],
                    "present": True,
                    "non_empty": True,
                    "confidence_bucket": "high",
                    "evidence_source_bucket": "microdata",
                    "value_length_bucket": "le_32",
                    "value_digest_prefix": hashlib.sha256(b"shared author").hexdigest()[:16],
                    "raw_value_returned": False,
                },
            ],
            "raw_field_values_returned": False,
            "raw_text_returned": False,
        }

    existing = GeneratedSiteCrawlerPayload(
        id=701,
        site_crawler_id=41,
        generated_run_id=29,
        script_id=12,
        idempotency_key="existing-field-similar",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/existing.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        provenance_json={"field_evidence": minimized_field_evidence()},
        storage_policy_json=policy,
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(storage_policy_json=policy),
        run=_generated_run(),
        existing_payloads=[existing],
    )

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"new body with same extracted fields"}',
        content_type="application/json",
        provenance={
            "field_evidence": {
                "title": {
                    "value": "shared title",
                    "confidence": 0.95,
                    "source": "json_ld",
                },
                "author": {
                    "value": "shared author",
                    "confidence": 0.8,
                    "source": "microdata",
                },
            }
        },
    )

    row = db.added[0]
    assert row.storage_decision == "skipped"
    assert row.decision_reason == "field_similarity_match"
    assert row.near_duplicate_decision == "skipped_field_similarity"
    assert row.duplicate_of_payload_id == 701
    assert row.payload_storage_key is None
    assert storage.put_calls == []
    evidence = row.provenance_json["field_similarity_storage_gate"]
    assert evidence["profile"] == "generated-site-crawler-payload-field-similarity-storage-gate-write-evidence-v1"
    assert evidence["shared_field_digest_count"] == 2
    assert evidence["field_similarity_storage_skip_enabled"] is True
    assert evidence["payload_storage_key_returned"] is False
    assert evidence["raw_field_values_returned"] is False
    assert "shared title" not in str(row.provenance_json)
    assert result["storage_decision"] == "skipped"
    assert result["payload_storage_key"] is None
    assert result["storage_contract"]["field_similarity_storage_skip_enabled"] is True
    assert result["storage_contract"]["field_similarity_storage_skip_min_shared_fields"] == 2


def test_record_useful_payload_skips_cross_crawler_field_similar_payload_when_policy_enabled(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    policy = {
        **_active_payload_crawler().storage_policy_json,
        "field_similarity_storage_skip_enabled": True,
        "cross_crawler_field_similarity_storage_skip_enabled": True,
        "field_similarity_storage_skip_min_shared_fields": 2,
        "field_similarity_storage_skip_candidate_limit": 10,
    }
    existing = GeneratedSiteCrawlerPayload(
        id=701,
        site_crawler_id=99,
        generated_run_id=29,
        script_id=12,
        idempotency_key="existing-cross-field-similar",
        payload_storage_key="generated-site-crawler-payloads/crawler-99/aa/existing.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        provenance_json={
            "field_evidence": {
                "profile": "generated-site-crawler-field-evidence-minimized-v1",
                "field_count": 2,
                "fields": [
                    {
                        "field_name": "title",
                        "field_name_hash_prefix": hashlib.sha256(b"title").hexdigest()[:16],
                        "present": True,
                        "non_empty": True,
                        "confidence_bucket": "very_high",
                        "evidence_source_bucket": "json_ld",
                        "value_length_bucket": "le_32",
                        "value_digest_prefix": hashlib.sha256(b"cross title").hexdigest()[:16],
                        "raw_value_returned": False,
                    },
                    {
                        "field_name": "author",
                        "field_name_hash_prefix": hashlib.sha256(b"author").hexdigest()[:16],
                        "present": True,
                        "non_empty": True,
                        "confidence_bucket": "high",
                        "evidence_source_bucket": "microdata",
                        "value_length_bucket": "le_32",
                        "value_digest_prefix": hashlib.sha256(b"cross author").hexdigest()[:16],
                        "raw_value_returned": False,
                    },
                ],
                "raw_field_values_returned": False,
                "raw_text_returned": False,
            }
        },
        storage_policy_json=policy,
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(storage_policy_json=policy),
        run=_generated_run(),
        existing_payloads=[existing],
    )

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"new body with cross crawler extracted fields"}',
        content_type="application/json",
        provenance={
            "field_evidence": {
                "title": {"value": "cross title", "confidence": 0.95, "source": "json_ld"},
                "author": {"value": "cross author", "confidence": 0.8, "source": "microdata"},
            }
        },
    )

    row = db.added[0]
    evidence = row.provenance_json["field_similarity_storage_gate"]
    assert row.storage_decision == "skipped"
    assert row.decision_reason == "cross_crawler_field_similarity_match"
    assert row.near_duplicate_decision == "skipped_cross_crawler_field_similarity"
    assert row.duplicate_of_payload_id == 701
    assert row.payload_storage_key is None
    assert storage.put_calls == []
    assert evidence["candidate_scope"] == "cross_crawler"
    assert evidence["duplicate_site_crawler_id"] == 99
    assert evidence["cross_crawler_field_similarity_storage_skip_enabled"] is True
    assert evidence["payload_storage_key_returned"] is False
    assert evidence["raw_field_values_returned"] is False
    assert "cross title" not in str(row.provenance_json)
    assert result["storage_decision"] == "skipped"
    assert result["storage_contract"]["cross_crawler_field_similarity_storage_skip_enabled"] is True


def test_record_useful_payload_skips_second_primary_for_same_source_capture(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    existing = GeneratedSiteCrawlerPayload(
        id=701,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        source_capture_kind="get",
        source_capture_id=100,
        idempotency_key="capture-100-first-payload",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/existing.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=31,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run(), existing_payloads=[existing])

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"second different useful payload"}',
        content_type="application/json",
        idempotency_key="capture-100-second-payload",
        source_capture_kind="get",
        source_capture_id=100,
    )

    row = db.added[0]
    assert row.storage_decision == "skipped"
    assert row.decision_reason == "source_capture_primary_payload_exists"
    assert row.near_duplicate_decision == "skipped_source_capture_primary"
    assert row.duplicate_of_payload_id == 701
    assert row.payload_storage_key is None
    assert storage.put_calls == []
    assert result["storage_decision"] == "skipped"
    assert result["payload_storage_key"] is None
    assert result["duplicate_of_payload_id"] == 701


def test_record_useful_payload_dedupes_idempotency_key_without_storage_write(monkeypatch) -> None:
    existing = GeneratedSiteCrawlerPayload(
        id=701,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="capture-99",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/existing.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=17,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    existing.created_at = datetime(2026, 5, 23, tzinfo=UTC)
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run(), existing_payloads=[existing])

    service = GeneratedSiteCrawlerService()
    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"useful"}',
        content_type="application/json",
        idempotency_key="capture-99",
    )

    assert storage.put_calls == []
    assert db.added == []
    assert result["idempotency_status"] == "already_recorded"
    assert result["payload_storage_key"] == existing.payload_storage_key


def test_record_useful_payload_skips_duplicate_content_signature_when_enabled(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    content_signature = generated_site_crawlers_module._payload_content_signature(
        payload_bytes=b'{"a":1,"b":2}',
        content_type="application/json",
    )
    existing = GeneratedSiteCrawlerPayload(
        id=701,
        site_crawler_id=41,
        generated_run_id=29,
        script_id=12,
        idempotency_key="existing",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/existing.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=13,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        content_signature_algorithm="normalized-payload-sha256-v1",
        content_signature=content_signature,
        near_duplicate_decision="unique_signature",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    existing.created_at = datetime(2026, 5, 22, tzinfo=UTC)
    crawler = _active_payload_crawler(
        storage_policy_json={
            **_active_payload_crawler().storage_policy_json,
            "near_duplicate_skip_enabled": True,
        }
    )
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=[existing])

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{ "b" : 2, "a" : 1 }',
        content_type="application/json",
        idempotency_key="new-capture",
    )

    assert storage.put_calls == []
    assert len(db.added) == 1
    row = db.added[0]
    assert row.storage_decision == "skipped"
    assert row.decision_reason == "near_duplicate_signature_match"
    assert row.payload_storage_key is None
    assert row.content_signature == content_signature
    assert row.duplicate_of_payload_id == 701
    assert row.near_duplicate_decision == "skipped_exact_signature_match"
    assert row.storage_policy_json["near_duplicate_skip_enabled"] is True
    assert result["storage_decision"] == "skipped"
    assert result["duplicate_of_payload_id"] == 701
    assert result["near_duplicate_decision"] == "skipped_exact_signature_match"


def test_record_useful_payload_skips_cross_crawler_signature_when_enabled(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    content_signature = generated_site_crawlers_module._payload_content_signature(
        payload_bytes=b'{"a":1,"b":2}',
        content_type="application/json",
    )
    existing = GeneratedSiteCrawlerPayload(
        id=721,
        site_crawler_id=99,
        generated_run_id=29,
        script_id=77,
        idempotency_key="existing-cross-crawler",
        payload_storage_key="generated-site-crawler-payloads/crawler-99/aa/existing.json",
        payload_digest="sha256:" + ("b" * 64),
        payload_size_bytes=13,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        content_signature_algorithm="normalized-payload-sha256-v1",
        content_signature=content_signature,
        near_duplicate_decision="unique_global_signature",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    existing.created_at = datetime(2026, 5, 22, tzinfo=UTC)
    crawler = _active_payload_crawler(
        storage_policy_json={
            **_active_payload_crawler().storage_policy_json,
            "cross_crawler_exact_signature_skip_enabled": True,
        }
    )
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=[existing])

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{ "b" : 2, "a" : 1 }',
        content_type="application/json",
        idempotency_key="new-cross-crawler-capture",
    )

    assert storage.put_calls == []
    assert len(db.added) == 1
    row = db.added[0]
    assert row.storage_decision == "skipped"
    assert row.decision_reason == "cross_crawler_signature_match"
    assert row.payload_storage_key is None
    assert row.content_signature == content_signature
    assert row.duplicate_of_payload_id == 721
    assert row.near_duplicate_decision == "skipped_cross_crawler_signature"
    assert row.storage_policy_json["cross_crawler_exact_signature_skip_enabled"] is True
    assert result["storage_decision"] == "skipped"
    assert result["duplicate_of_payload_id"] == 721
    assert result["near_duplicate_decision"] == "skipped_cross_crawler_signature"
    assert result["storage_contract"]["cross_crawler_exact_signature_skip_enabled"] is True


def test_record_useful_payload_records_unique_signature_when_skip_enabled(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    crawler = _active_payload_crawler(
        storage_policy_json={
            **_active_payload_crawler().storage_policy_json,
            "near_duplicate_skip_enabled": True,
        }
    )
    db = _PayloadDb(crawler=crawler, run=_generated_run())

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b"useful unique text",
        content_type="text/plain",
    )

    assert len(storage.put_calls) == 1
    assert db.added[0].storage_decision == "stored"
    assert db.added[0].near_duplicate_decision == "unique_signature"
    assert result["near_duplicate_decision"] == "unique_signature"


def test_record_useful_payload_keeps_schema_selector_versions_observational_by_default(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
    )
    db = _PayloadDb(crawler=crawler, run=_generated_run())

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"legacy schema still observed"}',
        content_type="application/json",
        schema_version="schema-v1",
        selector_version="selector-v1",
    )

    assert len(storage.put_calls) == 1
    row = db.added[0]
    assert row.storage_decision == "stored"
    assert row.decision_reason == "stored_single_primary_payload"
    assert row.storage_policy_json["schema_selector_enforcement_enabled"] is False
    assert result["storage_decision"] == "stored"


def test_record_useful_payload_rejects_missing_schema_when_enforcement_enabled(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    base_policy = _active_payload_crawler().storage_policy_json
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        storage_policy_json={**base_policy, "schema_selector_enforcement_enabled": True},
    )
    db = _PayloadDb(crawler=crawler, run=_generated_run())

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"missing schema"}',
        content_type="application/json",
    )

    assert storage.put_calls == []
    row = db.added[0]
    assert row.storage_decision == "rejected"
    assert row.decision_reason == "schema_version_required_by_policy"
    assert row.payload_storage_key is None
    assert row.storage_policy_json["schema_selector_enforcement_enabled"] is True
    assert row.storage_policy_json["enforce_schema_version"] is True
    assert row.storage_policy_json["enforce_selector_version"] is True
    assert result["storage_decision"] == "rejected"
    assert result["decision_reason"] == "schema_version_required_by_policy"


def test_record_useful_payload_rejects_selector_mismatch_when_enforced(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    base_policy = _active_payload_crawler().storage_policy_json
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        storage_policy_json={**base_policy, "enforce_selector_version": True},
    )
    db = _PayloadDb(crawler=crawler, run=_generated_run())

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"selector mismatch"}',
        content_type="application/json",
        schema_version="schema-v1",
        selector_version="selector-v1",
    )

    assert storage.put_calls == []
    row = db.added[0]
    assert row.storage_decision == "rejected"
    assert row.decision_reason == "selector_version_mismatch_by_policy"
    assert row.storage_policy_json["schema_selector_enforcement_enabled"] is True
    assert row.storage_policy_json["enforce_schema_version"] is False
    assert row.storage_policy_json["enforce_selector_version"] is True
    assert result["storage_decision"] == "rejected"


def test_record_useful_payload_stores_when_schema_selector_enforcement_matches(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    base_policy = _active_payload_crawler().storage_policy_json
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        storage_policy_json={**base_policy, "schema_selector_enforcement_enabled": True},
    )
    db = _PayloadDb(crawler=crawler, run=_generated_run())

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"matching schema"}',
        content_type="application/json",
        schema_version="schema-v2",
        selector_version="selector-v2",
    )

    assert len(storage.put_calls) == 1
    row = db.added[0]
    assert row.storage_decision == "stored"
    assert row.decision_reason == "stored_single_primary_payload"
    assert row.storage_policy_json["schema_selector_enforcement_enabled"] is True
    assert row.storage_policy_json["enforce_schema_version"] is True
    assert row.storage_policy_json["enforce_selector_version"] is True
    assert result["storage_decision"] == "stored"


def test_record_useful_payload_rejects_oversized_payload_without_storage_write(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run())

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b"x" * 300,
        content_type="text/plain",
    )

    assert storage.put_calls == []
    assert len(db.added) == 1
    row = db.added[0]
    assert row.storage_decision == "rejected"
    assert row.decision_reason == "payload_size_exceeds_policy"
    assert row.payload_storage_key is None
    assert result["storage_decision"] == "rejected"
    assert result["payload_storage_key"] is None


def test_record_useful_payload_skips_template_noise_without_storage_write(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run())

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b"useful text with too much template",
        content_type="text/plain",
        template_noise_ratio=0.5,
    )

    assert storage.put_calls == []
    assert db.added[0].storage_decision == "skipped"
    assert db.added[0].decision_reason == "template_noise_exceeds_policy"
    assert result["storage_decision"] == "skipped"


def test_record_useful_payload_blocks_non_latest_run() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(crawler=_active_payload_crawler(latest_run_id=31), run=_generated_run())

    with pytest.raises(ValueError, match="generated_run_is_not_latest_for_site_crawler"):
        service.record_useful_payload(
            db,
            crawler_id=41,
            generated_run_id=30,
            payload=b"useful",
            content_type="text/plain",
        )


def test_record_useful_payload_rejects_raw_payload_provenance() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run())

    with pytest.raises(ValueError, match="provenance must not contain raw payload fields"):
        service.record_useful_payload(
            db,
            crawler_id=41,
            generated_run_id=30,
            payload=b"useful",
            content_type="text/plain",
            provenance={"raw_text": "too much"},
        )


def test_record_useful_payload_minimizes_field_evidence_without_raw_values(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run())

    service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b'{"title":"useful"}',
        content_type="application/json",
        provenance={
            "field_evidence": {
                "title": {
                    "value": "A sensitive extracted title",
                    "confidence": 0.91,
                    "source": "json_ld",
                }
            }
        },
    )

    row = db.added[0]
    field_evidence = row.provenance_json["field_evidence"]
    field_profile = field_evidence["fields"][0]
    assert field_evidence["profile"] == "generated-site-crawler-field-evidence-minimized-v1"
    assert field_evidence["raw_field_values_returned"] is False
    assert field_profile["field_name"] == "title"
    assert field_profile["confidence_bucket"] == "very_high"
    assert field_profile["evidence_source_bucket"] == "json_ld"
    assert field_profile["value_length_bucket"] == "le_32"
    assert field_profile["raw_value_returned"] is False
    assert "value" not in field_profile
    assert "A sensitive extracted title" not in str(row.provenance_json)


def test_record_useful_payload_rejects_nested_raw_field_value_provenance() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run())

    with pytest.raises(ValueError, match="provenance must not contain raw payload fields"):
        service.record_useful_payload(
            db,
            crawler_id=41,
            generated_run_id=30,
            payload=b"useful",
            content_type="text/plain",
            provenance={"audit": {"raw_field_values": {"title": "too much"}}},
        )
