from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import webarchiver.application.generated_site_crawlers as generated_site_crawlers_module
from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService
from webarchiver.db.models import (
    CrawlerScript,
    FrontierAttempt,
    GetArtifact,
    GeneratedCrawlerAutomationRequest,
    GeneratedScriptRun,
    GeneratedSiteCrawler,
    GeneratedSiteCrawlerPayloadExtractionWorkItem,
    GeneratedSiteCrawlerPayloadExtractionWorkerLease,
    GeneratedSiteCrawlerPayload,
    PostArtifact,
)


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


class _FrontierPayloadExtractionDb:
    def __init__(
        self,
        *,
        crawler: GeneratedSiteCrawler,
        run: GeneratedScriptRun,
        request: GeneratedCrawlerAutomationRequest,
        attempts: list[FrontierAttempt],
        artifacts: list[GetArtifact],
        existing_payloads: list[GeneratedSiteCrawlerPayload] | None = None,
        existing_work_items: list[GeneratedSiteCrawlerPayloadExtractionWorkItem] | None = None,
        existing_worker_leases: list[GeneratedSiteCrawlerPayloadExtractionWorkerLease] | None = None,
    ) -> None:
        self.crawler = crawler
        self.run = run
        self.request = request
        self.attempts = attempts
        self.artifacts = artifacts
        self.payloads = existing_payloads or []
        self.work_items = existing_work_items or []
        self.worker_leases = existing_worker_leases or []
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        if model is GeneratedSiteCrawler:
            return _PayloadQuery([self.crawler])
        if model is GeneratedScriptRun:
            return _PayloadQuery([self.run])
        if model is GeneratedCrawlerAutomationRequest:
            return _StaticQuery([self.request])
        if model is FrontierAttempt:
            return _StaticQuery(self.attempts)
        if model is GeneratedSiteCrawlerPayload:
            return _PayloadQuery(self.payloads)
        if model is GeneratedSiteCrawlerPayloadExtractionWorkItem:
            return _PayloadQuery(self.work_items)
        if model is GeneratedSiteCrawlerPayloadExtractionWorkerLease:
            return _PayloadQuery(self.worker_leases)
        if model is GetArtifact:
            return _StaticQuery(self.artifacts)
        raise AssertionError(f"unexpected model {model!r}")

    def add(self, row) -> None:
        row.id = 900 + len(self.added)
        row.created_at = datetime(2026, 5, 23, tzinfo=UTC)
        self.added.append(row)
        if isinstance(row, GeneratedSiteCrawlerPayloadExtractionWorkItem):
            self.work_items.append(row)
        elif isinstance(row, GeneratedSiteCrawlerPayloadExtractionWorkerLease):
            self.worker_leases.append(row)
        else:
            self.payloads.append(row)

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        self.committed = True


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


def test_frontier_result_handoff_profile_maps_completed_schedule_to_capture_candidates() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler()
    request = _schedule_cursor_request(
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
            "completion_status": "completed",
            "summary": {
                "profile": "generated-site-crawler-schedule-ready-plan-completion-summary-v1",
                "site_crawler_id": 41,
                "crawl_job_id": 55,
                "frontier_job_created": True,
            },
        }
    )
    attempts = [
        FrontierAttempt(
            id=701,
            crawl_job_id=55,
            url_id=1001,
            status="captured",
            result_json={"capture_kind": "get", "capture_id": 9001},
            finished_at=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
        ),
        FrontierAttempt(
            id=702,
            crawl_job_id=55,
            url_id=1002,
            status="failed",
            result_json={"error_kind": "timeout"},
            finished_at=datetime(2026, 5, 23, 10, 21, tzinfo=UTC),
        ),
    ]
    crawler_query = _StaticQuery([crawler])
    request_query = _StaticQuery([request])
    attempt_query = _StaticQuery(attempts)
    db = SimpleNamespace(query=lambda model: {
        GeneratedSiteCrawler: crawler_query,
        GeneratedCrawlerAutomationRequest: request_query,
        FrontierAttempt: attempt_query,
    }[model])

    result = service.frontier_result_handoff_profile(db, crawler_id=41, limit=10)

    assert result["profile"] == "generated-site-crawler-frontier-result-handoff-profile-v1"
    assert result["site_crawler_id"] == 41
    assert result["crawl_job_ids"] == [55]
    assert result["request_count"] == 1
    assert result["attempt_count"] == 2
    assert result["attempt_status_counts"] == {"captured": 1, "failed": 1}
    assert result["capture_candidate_count"] == 1
    assert result["payload_writer_ready_count"] == 1
    assert result["attempts"][0]["source_capture_kind"] == "get"
    assert result["attempts"][0]["source_capture_id"] == 9001
    assert result["attempts"][0]["payload_writer_ready"] is True
    assert result["handoff_policy"]["payload_writer_endpoint"] == "/api/generated-scripts/site-crawlers/{crawler_id}/payloads"
    assert "payload_bytes_not_read" in result["limitations"]


def test_frontier_payload_writer_candidate_profile_marks_ready_and_existing_candidates() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler()
    request = _schedule_cursor_request(
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
            "completion_status": "completed",
            "summary": {
                "profile": "generated-site-crawler-schedule-ready-plan-completion-summary-v1",
                "site_crawler_id": 41,
                "crawl_job_id": 55,
                "frontier_job_created": True,
            },
        }
    )
    attempts = [
        FrontierAttempt(
            id=701,
            crawl_job_id=55,
            url_id=1001,
            status="captured",
            result_json={"capture_kind": "get", "capture_id": 9001},
            finished_at=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
        ),
        FrontierAttempt(
            id=702,
            crawl_job_id=55,
            url_id=1002,
            status="captured",
            result_json={"capture_kind": "get", "capture_id": 9002},
            finished_at=datetime(2026, 5, 23, 10, 21, tzinfo=UTC),
        ),
    ]
    existing_payload = GeneratedSiteCrawlerPayload(
        id=801,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        source_capture_kind="get",
        source_capture_id=9002,
        idempotency_key="existing",
        payload_digest="sha256:abc123",
        payload_size_bytes=12,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored",
        storage_policy_json={},
    )
    crawler_query = _StaticQuery([crawler])
    request_query = _StaticQuery([request])
    attempt_query = _StaticQuery(attempts)
    payload_query = _StaticQuery([existing_payload])
    db = SimpleNamespace(
        query=lambda model: {
            GeneratedSiteCrawler: crawler_query,
            GeneratedCrawlerAutomationRequest: request_query,
            FrontierAttempt: attempt_query,
            GeneratedSiteCrawlerPayload: payload_query,
        }[model]
    )

    result = service.frontier_payload_writer_candidate_profile(db, crawler_id=41, limit=10)

    assert result["profile"] == "generated-site-crawler-frontier-payload-writer-candidate-profile-v1"
    assert result["site_crawler_id"] == 41
    assert result["latest_run_id"] == 30
    assert result["candidate_count"] == 2
    assert result["ready_candidate_count"] == 1
    assert result["already_recorded_candidate_count"] == 1
    assert result["candidate_status_counts"] == {
        "already_recorded": 1,
        "ready_for_payload_extraction": 1,
    }
    ready_candidate = result["candidates"][0]
    existing_candidate = result["candidates"][1]
    assert ready_candidate["candidate_status"] == "ready_for_payload_extraction"
    assert ready_candidate["generated_run_id"] == 30
    assert ready_candidate["request_shape"] == {
        "generated_run_id": 30,
        "source_capture_kind": "get",
        "source_capture_id": 9001,
        "idempotency_key_required": True,
        "payload_required": True,
        "content_type_required": True,
    }
    expected_idempotency_key = "generated-site-crawler:41:frontier-attempt:701:capture:get:9001:run:30"
    assert ready_candidate["idempotency_key_hash_prefix"] == hashlib.sha256(
        expected_idempotency_key.encode("utf-8")
    ).hexdigest()[:16]
    assert ready_candidate["idempotency_key_returned"] is False
    assert existing_candidate["candidate_status"] == "already_recorded"
    assert existing_candidate["existing_payload_id"] == 801
    assert existing_candidate["existing_payload_storage_decision"] == "stored"
    assert "idempotency_key_hash_only" in result["limitations"]
    assert result["execution_policy"]["writes_payload"] is False


def test_enqueue_frontier_payload_extraction_work_items_materializes_ready_candidates() -> None:
    service = GeneratedSiteCrawlerService()
    request = _schedule_cursor_request(
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
            "completion_status": "completed",
            "summary": {
                "profile": "generated-site-crawler-schedule-ready-plan-completion-summary-v1",
                "site_crawler_id": 41,
                "crawl_job_id": 55,
                "frontier_job_created": True,
            },
        }
    )
    attempt = FrontierAttempt(
        id=701,
        crawl_job_id=55,
        url_id=1001,
        status="captured",
        result_json={"capture_kind": "get", "capture_id": 9001},
        finished_at=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
    )
    artifact = GetArtifact(
        id=9001,
        storage_path="get-artifacts/aa/raw.html",
        content_hash="a" * 64,
        size_bytes=12,
    )
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=request,
        attempts=[attempt],
        artifacts=[artifact],
    )

    result = service.enqueue_frontier_payload_extraction_work_items(
        db,
        crawler_id=41,
        limit=10,
        enqueue_run_id="enqueue-run-a",
        worker_id="payload-enqueuer-a",
        now=datetime(2026, 5, 23, 11, 0, tzinfo=UTC),
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-work-item-enqueue-v1"
    assert result["inserted_work_item_count"] == 1
    assert result["already_recorded_work_item_count"] == 0
    assert db.committed is True
    assert len(db.work_items) == 1
    row = db.work_items[0]
    assert row.site_crawler_id == 41
    assert row.generated_run_id == 30
    assert row.attempt_id == 701
    assert row.crawl_job_id == 55
    assert row.url_id == 1001
    assert row.source_capture_kind == "get"
    assert row.source_capture_id == 9001
    assert row.status == "pending"
    assert row.work_item_json["enqueue_run_id"] == "enqueue-run-a"
    assert row.work_item_json["candidate"]["idempotency_key_returned"] is False
    assert result["work_items"][0]["raw_queue_key_returned"] is False
    assert "not_claim_next" in result["limitations"]


def test_claim_next_payload_extraction_work_item_returns_token_once() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    row = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=801,
        queue_key="queue-key-a",
        site_crawler_id=41,
        generated_run_id=30,
        attempt_id=701,
        crawl_job_id=55,
        url_id=1001,
        source_capture_kind="get",
        source_capture_id=9001,
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=now,
        work_item_json={"profile": "generated-site-crawler-payload-extraction-work-item-compact-v1"},
    )
    query = _WorkerQuery([row])
    db = SimpleNamespace(
        query=lambda model: query if model is GeneratedSiteCrawlerPayloadExtractionWorkItem else None,
        flush=lambda: None,
    )

    result = service.claim_next_payload_extraction_work_item(
        db,
        worker_id="payload-worker-a",
        crawler_id=41,
        visibility_timeout_seconds=120,
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-work-item-claim-next-v1"
    assert result["claim_next_result"] == "claimed"
    assert isinstance(result["claim_token"], str)
    assert result["claim_token_returned_once"] is True
    assert result["claim_token_hash_prefix"] == hashlib.sha256(result["claim_token"].encode("utf-8")).hexdigest()[:16]
    assert row.status == "claimed"
    assert row.claimed_by == "payload-worker-a"
    assert row.claim_token_hash == hashlib.sha256(result["claim_token"].encode("utf-8")).hexdigest()
    assert row.attempt_count == 1
    assert row.lease_expires_at == datetime(2026, 5, 23, 11, 2, tzinfo=UTC)
    assert result["work_item"]["raw_claim_token_returned"] is False
    assert "not_payload_writer" in result["limitations"]


def test_complete_payload_extraction_work_item_token_checked_completion() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    claim_token = "claim-token-a"
    claim_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=801,
        queue_key="queue-key-a",
        site_crawler_id=41,
        generated_run_id=30,
        attempt_id=701,
        crawl_job_id=55,
        url_id=1001,
        source_capture_kind="get",
        source_capture_id=9001,
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="payload-worker-a",
        claim_token_hash=claim_hash,
        lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
        work_item_json={
            "profile": "generated-site-crawler-payload-extraction-work-item-compact-v1",
            "active_claim": {"claim_token_hash_prefix": claim_hash[:16]},
        },
    )
    query = _WorkerQuery([row])
    committed = {"value": False}
    db = SimpleNamespace(
        query=lambda model: query if model is GeneratedSiteCrawlerPayloadExtractionWorkItem else None,
        flush=lambda: None,
        commit=lambda: committed.__setitem__("value", True),
    )

    result = service.complete_payload_extraction_work_item(
        db,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token=claim_token,
        completion_status="completed",
        completion_summary={
            "result_status": "payload_stored",
            "payload_storage_decision": "stored",
            "payload_written": True,
        },
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-work-item-completion-v1"
    assert result["completion_result"] == "completed"
    assert result["claim_token_hash_prefix"] == claim_hash[:16]
    assert row.status == "completed"
    assert row.claimed_by is None
    assert row.claim_token_hash is None
    assert row.lease_expires_at is None
    assert row.last_result_status == "payload_stored"
    assert row.work_item_json["last_result"]["summary"]["payload_storage_decision"] == "stored"
    assert "active_claim" not in row.work_item_json
    assert committed["value"] is True
    assert "raw_claim_token_not_returned" in result["limitations"]


def test_complete_payload_extraction_work_item_rejects_bad_token() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    row = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=801,
        queue_key="queue-key-a",
        site_crawler_id=41,
        generated_run_id=30,
        source_capture_kind="get",
        source_capture_id=9001,
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="payload-worker-a",
        claim_token_hash=hashlib.sha256(b"expected-token").hexdigest(),
        lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
        work_item_json={},
    )
    query = _WorkerQuery([row])
    db = SimpleNamespace(
        query=lambda model: query if model is GeneratedSiteCrawlerPayloadExtractionWorkItem else None,
        flush=lambda: None,
    )

    result = service.complete_payload_extraction_work_item(
        db,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="wrong-token",
        completion_status="completed",
        now=now,
    )

    assert result["completion_result"] == "claim_token_mismatch"
    assert row.status == "claimed"
    assert row.claimed_by == "payload-worker-a"
    assert row.claim_token_hash is not None


def test_reclaim_expired_payload_extraction_work_items_requeues_and_dead_letters() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    expired_retry = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=801,
        queue_key="queue-key-a",
        site_crawler_id=41,
        generated_run_id=30,
        source_capture_kind="get",
        source_capture_id=9001,
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="payload-worker-a",
        claim_token_hash="a" * 64,
        lease_expires_at=datetime(2026, 5, 23, 10, 55, tzinfo=UTC),
        work_item_json={},
    )
    expired_dead = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=802,
        queue_key="queue-key-b",
        site_crawler_id=41,
        generated_run_id=30,
        source_capture_kind="get",
        source_capture_id=9002,
        status="claimed",
        attempt_count=3,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="payload-worker-a",
        claim_token_hash="b" * 64,
        lease_expires_at=datetime(2026, 5, 23, 10, 54, tzinfo=UTC),
        work_item_json={},
    )
    active = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=803,
        queue_key="queue-key-c",
        site_crawler_id=41,
        generated_run_id=30,
        source_capture_kind="get",
        source_capture_id=9003,
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="payload-worker-a",
        claim_token_hash="c" * 64,
        lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
        work_item_json={},
    )
    query = _WorkerQuery([expired_retry, expired_dead, active])
    committed = {"value": False}
    db = SimpleNamespace(
        query=lambda model: query if model is GeneratedSiteCrawlerPayloadExtractionWorkItem else None,
        flush=lambda: None,
        commit=lambda: committed.__setitem__("value", True),
    )

    result = service.reclaim_expired_payload_extraction_work_items(
        db,
        limit=10,
        retry_delay_seconds=60,
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-work-item-expired-claim-reclaim-v1"
    assert result["reclaimed_work_item_count"] == 1
    assert result["dead_lettered_work_item_count"] == 1
    assert expired_retry.status == "pending"
    assert expired_retry.next_attempt_at == datetime(2026, 5, 23, 11, 1, tzinfo=UTC)
    assert expired_retry.claimed_by is None
    assert expired_retry.claim_token_hash is None
    assert expired_retry.last_result_status == "lease_expired_reclaimed"
    assert expired_dead.status == "failed"
    assert expired_dead.last_result_status == "lease_expired_dead_lettered"
    assert active.status == "claimed"
    assert committed["value"] is True
    assert "raw_claim_tokens_not_returned" in result["limitations"]


def test_process_claimed_payload_extraction_work_item_writes_payload_and_completes(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    source_key = "get-artifacts/aa/raw.html"
    storage.objects[source_key] = b"<html><body><h1>Useful title</h1><p>Important topic text.</p></body></html>"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    claim_token = "claim-token-a"
    claim_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    crawler = _active_payload_crawler()
    crawler.storage_policy_json = {**crawler.storage_policy_json, "max_payload_bytes": 4096}
    request = _schedule_cursor_request()
    attempt = FrontierAttempt(
        id=701,
        crawl_job_id=55,
        url_id=1001,
        status="captured",
        result_json={"capture_kind": "get", "capture_id": 9001},
    )
    artifact = GetArtifact(
        id=9001,
        storage_path=source_key,
        content_hash=hashlib.sha256(storage.objects[source_key]).hexdigest(),
        size_bytes=len(storage.objects[source_key]),
    )
    work_item = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=801,
        queue_key="queue-key-a",
        site_crawler_id=41,
        generated_run_id=30,
        attempt_id=701,
        crawl_job_id=55,
        url_id=1001,
        source_capture_kind="get",
        source_capture_id=9001,
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="payload-worker-a",
        claim_token_hash=claim_hash,
        lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
        work_item_json={"profile": "generated-site-crawler-payload-extraction-work-item-compact-v1"},
    )
    db = _FrontierPayloadExtractionDb(
        crawler=crawler,
        run=_generated_run(),
        request=request,
        attempts=[attempt],
        artifacts=[artifact],
        existing_work_items=[work_item],
    )

    result = service.process_claimed_payload_extraction_work_item(
        db,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token=claim_token,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-work-item-process-claimed-v1"
    assert result["process_result"] == "completed"
    assert result["extraction_result"]["execution_status"] == "payload_writer_called"
    assert result["completion"]["completion_result"] == "completed"
    assert work_item.status == "completed"
    assert work_item.claimed_by is None
    assert work_item.claim_token_hash is None
    assert work_item.last_result_status == "payload_writer_called"
    assert len(db.payloads) == 1
    assert db.payloads[0].source_capture_id == 9001
    assert result["execution_policy"]["completes_work_item"] is True
    assert "raw_claim_token_not_returned" in result["limitations"]


def test_heartbeat_payload_extraction_work_item_records_compact_progress() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    claim_token = "claim-token-a"
    claim_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    work_item = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=801,
        queue_key="queue-key-a",
        site_crawler_id=41,
        generated_run_id=30,
        source_capture_kind="get",
        source_capture_id=9001,
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="payload-worker-a",
        claim_token_hash=claim_hash,
        lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
        work_item_json={"profile": "generated-site-crawler-payload-extraction-work-item-compact-v1"},
    )
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
        existing_work_items=[work_item],
    )

    result = service.heartbeat_payload_extraction_work_item(
        db,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token=claim_token,
        worker_stage="reading_source",
        progress_summary={
            "phase": "source_read",
            "payload_bytes_read": False,
            "payload_written": False,
            "raw_url": "https://example.invalid/secret",
        },
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-work-item-heartbeat-v1"
    assert result["heartbeat_result"] == "recorded"
    assert result["worker_stage"] == "reading_source"
    assert result["worker_id_hash_prefix"] != "payload-worker-a"
    assert result["progress_summary"] == {
        "phase": "source_read",
        "payload_bytes_read": False,
        "payload_written": False,
    }
    assert work_item.work_item_json["last_heartbeat"]["worker_stage"] == "reading_source"
    assert work_item.work_item_json["last_heartbeat"]["claim_token_hash_prefix"] == claim_hash[:16]
    assert "claim-token-a" not in str(result)
    assert db.committed is False


def test_heartbeat_payload_extraction_work_item_rejects_bad_token_without_mutation() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    work_item = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=801,
        queue_key="queue-key-a",
        site_crawler_id=41,
        generated_run_id=30,
        source_capture_kind="get",
        source_capture_id=9001,
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="payload-worker-a",
        claim_token_hash=hashlib.sha256(b"claim-token-a").hexdigest(),
        lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
        work_item_json={"profile": "generated-site-crawler-payload-extraction-work-item-compact-v1"},
    )
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
        existing_work_items=[work_item],
    )

    result = service.heartbeat_payload_extraction_work_item(
        db,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="wrong-token",
        worker_stage="reading_source",
        now=now,
    )

    assert result["heartbeat_result"] == "claim_token_mismatch"
    assert "last_heartbeat" not in work_item.work_item_json


def test_renew_payload_extraction_work_item_claim_extends_lease() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    claim_token = "claim-token-a"
    claim_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    previous_lease = datetime(2026, 5, 23, 11, 1, tzinfo=UTC)
    work_item = GeneratedSiteCrawlerPayloadExtractionWorkItem(
        id=801,
        queue_key="queue-key-a",
        site_crawler_id=41,
        generated_run_id=30,
        source_capture_kind="get",
        source_capture_id=9001,
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="payload-worker-a",
        claim_token_hash=claim_hash,
        lease_expires_at=previous_lease,
        work_item_json={"profile": "generated-site-crawler-payload-extraction-work-item-compact-v1"},
    )
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
        existing_work_items=[work_item],
    )

    result = service.renew_payload_extraction_work_item_claim(
        db,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token=claim_token,
        visibility_timeout_seconds=300,
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-work-item-claim-renewal-v1"
    assert result["renewal_result"] == "renewed"
    assert work_item.lease_expires_at == datetime(2026, 5, 23, 11, 5, tzinfo=UTC)
    assert work_item.work_item_json["last_renewal"]["previous_lease_expires_at"] == previous_lease.isoformat()
    assert work_item.work_item_json["last_renewal"]["claim_token_hash_prefix"] == claim_hash[:16]
    assert result["execution_policy"]["claim_token_hash_only_verified"] is True
    assert "claim-token-a" not in str(result)


def test_acquire_payload_extraction_worker_lease_writes_hash_only_response() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
    )

    result = service.acquire_payload_extraction_worker_lease(
        db,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-worker-lease-acquire-v1"
    assert result["lease_result"] == "acquired"
    assert result["worker_id_hash_prefix"] != "payload-worker-a"
    assert result["worker_group"] == "primary"
    assert result["lease_generation"] == 1
    assert result["expires_at"] == datetime(2026, 5, 23, 11, 1, tzinfo=UTC).isoformat()
    assert len(db.worker_leases) == 1
    assert db.worker_leases[0].worker_id == "payload-worker-a"
    assert db.worker_leases[0].worker_id_hash_prefix == result["worker_id_hash_prefix"]
    assert "payload-worker-a" not in str(result)


def test_renew_payload_extraction_worker_lease_requires_matching_active_generation() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    lease = GeneratedSiteCrawlerPayloadExtractionWorkerLease(
        id=901,
        worker_id="payload-worker-a",
        worker_id_hash_prefix=hashlib.sha256(b"payload-worker-a").hexdigest()[:16],
        worker_group="primary",
        lease_generation=3,
        status="active",
        acquired_at=datetime(2026, 5, 23, 10, 55, tzinfo=UTC),
        renewed_at=datetime(2026, 5, 23, 10, 59, tzinfo=UTC),
        expires_at=datetime(2026, 5, 23, 11, 1, tzinfo=UTC),
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
        transition_count=1,
        worker_json={},
    )
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
        existing_worker_leases=[lease],
    )

    result = service.renew_payload_extraction_worker_lease(
        db,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=3,
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-worker-lease-renewal-v1"
    assert result["renewal_result"] == "renewed"
    assert lease.expires_at == datetime(2026, 5, 23, 11, 1, tzinfo=UTC)
    mismatch = service.renew_payload_extraction_worker_lease(
        db,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=2,
        now=now,
    )
    assert mismatch["renewal_result"] == "not_active"


def test_release_payload_extraction_worker_lease_marks_matching_generation_released_without_raw_worker_id() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    lease = GeneratedSiteCrawlerPayloadExtractionWorkerLease(
        id=901,
        worker_id="payload-worker-a",
        worker_id_hash_prefix=hashlib.sha256(b"payload-worker-a").hexdigest()[:16],
        worker_group="primary",
        lease_generation=3,
        status="active",
        acquired_at=datetime(2026, 5, 23, 10, 55, tzinfo=UTC),
        renewed_at=datetime(2026, 5, 23, 10, 59, tzinfo=UTC),
        expires_at=datetime(2026, 5, 23, 11, 1, tzinfo=UTC),
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
        transition_count=1,
        worker_json={},
    )
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
        existing_worker_leases=[lease],
    )

    result = service.release_payload_extraction_worker_lease(
        db,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=3,
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-worker-lease-release-v1"
    assert result["release_result"] == "released"
    assert lease.status == "released"
    assert lease.expires_at == now
    assert result["raw_worker_identity_returned"] is False
    assert "payload-worker-a" not in str(result)


def test_expire_stale_payload_extraction_worker_leases_marks_expired_without_raw_worker_id() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    expired = GeneratedSiteCrawlerPayloadExtractionWorkerLease(
        id=901,
        worker_id="payload-worker-a",
        worker_id_hash_prefix=hashlib.sha256(b"payload-worker-a").hexdigest()[:16],
        worker_group="primary",
        lease_generation=3,
        status="active",
        acquired_at=datetime(2026, 5, 23, 10, 55, tzinfo=UTC),
        renewed_at=datetime(2026, 5, 23, 10, 58, tzinfo=UTC),
        expires_at=datetime(2026, 5, 23, 10, 59, tzinfo=UTC),
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
        transition_count=1,
        worker_json={},
    )
    active = GeneratedSiteCrawlerPayloadExtractionWorkerLease(
        id=902,
        worker_id="payload-worker-b",
        worker_id_hash_prefix=hashlib.sha256(b"payload-worker-b").hexdigest()[:16],
        worker_group="primary",
        lease_generation=1,
        status="active",
        acquired_at=now,
        renewed_at=now,
        expires_at=datetime(2026, 5, 23, 11, 1, tzinfo=UTC),
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
        transition_count=0,
        worker_json={},
    )
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
        existing_worker_leases=[expired, active],
    )

    result = service.expire_stale_payload_extraction_worker_leases(
        db,
        limit=10,
        worker_group="primary",
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-worker-lease-expire-stale-v1"
    assert result["expired_worker_lease_count"] == 1
    assert expired.status == "expired"
    assert active.status == "active"
    assert result["expired_lease_profiles"][0]["raw_worker_identity_returned"] is False
    assert "payload-worker-a" not in str(result)


def test_payload_extraction_worker_lease_liveness_profile_summarizes_without_raw_worker_ids() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    leases = [
        GeneratedSiteCrawlerPayloadExtractionWorkerLease(
            id=901,
            worker_id="payload-worker-a",
            worker_id_hash_prefix=hashlib.sha256(b"payload-worker-a").hexdigest()[:16],
            worker_group="primary",
            lease_generation=1,
            status="active",
            acquired_at=now,
            renewed_at=now,
            expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
            lease_duration_seconds=300,
            heartbeat_interval_seconds=30,
            transition_count=0,
            worker_json={},
        ),
        GeneratedSiteCrawlerPayloadExtractionWorkerLease(
            id=902,
            worker_id="payload-worker-b",
            worker_id_hash_prefix=hashlib.sha256(b"payload-worker-b").hexdigest()[:16],
            worker_group="primary",
            lease_generation=1,
            status="active",
            acquired_at=now,
            renewed_at=now,
            expires_at=datetime(2026, 5, 23, 10, 59, tzinfo=UTC),
            lease_duration_seconds=300,
            heartbeat_interval_seconds=30,
            transition_count=0,
            worker_json={},
        ),
    ]
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
        existing_worker_leases=leases,
    )

    result = service.payload_extraction_worker_lease_liveness_profile(
        db,
        limit=10,
        worker_group="primary",
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-worker-lease-liveness-profile-v1"
    assert result["status_counts"] == {"active": 2}
    assert result["liveness_counts"] == {"active": 1, "expired_active": 1}
    assert len(result["lease_profiles"]) == 2
    assert result["execution_policy"]["raw_worker_identity_returned"] is False
    assert "payload-worker-a" not in str(result)
    assert "metadata_only_worker_lease_liveness_profile" in result["limitations"]


def test_payload_extraction_work_item_liveness_profile_summarizes_heartbeat_pressure() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    rows = [
        GeneratedSiteCrawlerPayloadExtractionWorkItem(
            id=801,
            queue_key="queue-key-a",
            site_crawler_id=41,
            generated_run_id=30,
            source_capture_kind="get",
            source_capture_id=9001,
            status="claimed",
            next_attempt_at=now,
            claimed_by="payload-worker-a",
            claim_token_hash="a" * 64,
            lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
            work_item_json={
                "last_heartbeat": {
                    "heartbeat_at": datetime(2026, 5, 23, 10, 59, 30, tzinfo=UTC).isoformat(),
                    "worker_stage": "extracting",
                }
            },
        ),
        GeneratedSiteCrawlerPayloadExtractionWorkItem(
            id=802,
            queue_key="queue-key-b",
            site_crawler_id=41,
            generated_run_id=30,
            source_capture_kind="get",
            source_capture_id=9002,
            status="claimed",
            next_attempt_at=now,
            claimed_by="payload-worker-a",
            claim_token_hash="b" * 64,
            lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
            work_item_json={
                "last_heartbeat": {
                    "heartbeat_at": datetime(2026, 5, 23, 10, 55, tzinfo=UTC).isoformat(),
                    "worker_stage": "extracting",
                }
            },
        ),
        GeneratedSiteCrawlerPayloadExtractionWorkItem(
            id=803,
            queue_key="queue-key-c",
            site_crawler_id=41,
            generated_run_id=30,
            source_capture_kind="get",
            source_capture_id=9003,
            status="claimed",
            next_attempt_at=now,
            claimed_by="payload-worker-b",
            claim_token_hash="c" * 64,
            lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
            work_item_json={},
        ),
        GeneratedSiteCrawlerPayloadExtractionWorkItem(
            id=804,
            queue_key="queue-key-d",
            site_crawler_id=41,
            generated_run_id=30,
            source_capture_kind="get",
            source_capture_id=9004,
            status="claimed",
            next_attempt_at=now,
            claimed_by="payload-worker-c",
            claim_token_hash="d" * 64,
            lease_expires_at=datetime(2026, 5, 23, 10, 59, tzinfo=UTC),
            work_item_json={},
        ),
    ]
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
        existing_work_items=rows,
    )

    result = service.payload_extraction_work_item_liveness_profile(
        db,
        heartbeat_stale_after_seconds=120,
        limit=10,
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-work-item-liveness-profile-v1"
    assert result["claimed_work_item_scan_count"] == 4
    assert result["liveness_status_counts"] == {
        "active_heartbeat": 1,
        "expired_lease": 1,
        "missing_heartbeat": 1,
        "stale_heartbeat": 1,
    }
    assert result["heartbeat_stage_counts"] == {"extracting": 2}
    assert len(result["worker_claim_counts"]) == 3
    assert result["execution_policy"]["raw_worker_identity_returned"] is False
    assert "metadata_only_payload_extraction_work_item_liveness_profile" in result["limitations"]
    assert "payload-worker-a" not in str(result)
    assert "claim-token" not in str(result)


def test_payload_extraction_worker_fleet_profile_summarizes_backlog_and_worker_readiness() -> None:
    service = GeneratedSiteCrawlerService()
    now = datetime(2026, 5, 23, 11, 0, tzinfo=UTC)
    worker_a_hash = hashlib.sha256(b"payload-worker-a").hexdigest()[:16]
    rows = [
        GeneratedSiteCrawlerPayloadExtractionWorkItem(
            id=811,
            queue_key="queue-key-pending",
            site_crawler_id=41,
            generated_run_id=30,
            source_capture_kind="get",
            source_capture_id=9101,
            status="pending",
            next_attempt_at=datetime(2026, 5, 23, 10, 59, tzinfo=UTC),
            work_item_json={},
        ),
        GeneratedSiteCrawlerPayloadExtractionWorkItem(
            id=812,
            queue_key="queue-key-delayed",
            site_crawler_id=41,
            generated_run_id=30,
            source_capture_kind="get",
            source_capture_id=9102,
            status="pending",
            next_attempt_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
            last_result_status="lease_expired_reclaimed",
            work_item_json={},
        ),
        GeneratedSiteCrawlerPayloadExtractionWorkItem(
            id=813,
            queue_key="queue-key-claimed",
            site_crawler_id=41,
            generated_run_id=30,
            source_capture_kind="get",
            source_capture_id=9103,
            status="claimed",
            next_attempt_at=now,
            claimed_by="payload-worker-a",
            claim_token_hash="a" * 64,
            lease_expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
            work_item_json={
                "last_heartbeat": {
                    "heartbeat_at": datetime(2026, 5, 23, 10, 59, 30, tzinfo=UTC).isoformat(),
                    "worker_stage": "extracting",
                }
            },
        ),
        GeneratedSiteCrawlerPayloadExtractionWorkItem(
            id=814,
            queue_key="queue-key-expired",
            site_crawler_id=41,
            generated_run_id=30,
            source_capture_kind="get",
            source_capture_id=9104,
            status="claimed",
            next_attempt_at=now,
            claimed_by="payload-worker-b",
            claim_token_hash="b" * 64,
            lease_expires_at=datetime(2026, 5, 23, 10, 59, tzinfo=UTC),
            work_item_json={},
        ),
    ]
    leases = [
        GeneratedSiteCrawlerPayloadExtractionWorkerLease(
            id=921,
            worker_id="payload-worker-a",
            worker_id_hash_prefix=worker_a_hash,
            worker_group="primary",
            lease_generation=1,
            status="active",
            acquired_at=now,
            renewed_at=now,
            expires_at=datetime(2026, 5, 23, 11, 5, tzinfo=UTC),
            lease_duration_seconds=300,
            heartbeat_interval_seconds=30,
            transition_count=0,
            worker_json={},
        ),
    ]
    db = _FrontierPayloadExtractionDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        request=_schedule_cursor_request(),
        attempts=[],
        artifacts=[],
        existing_work_items=rows,
        existing_worker_leases=leases,
    )

    result = service.payload_extraction_worker_fleet_profile(
        db,
        limit=20,
        worker_group="primary",
        heartbeat_stale_after_seconds=120,
        target_ready_backlog_per_worker=2,
        max_recommended_worker_count=10,
        now=now,
    )

    assert result["profile"] == "generated-site-crawler-payload-extraction-worker-fleet-profile-v1"
    assert result["readiness_status"] == "warning"
    assert result["fleet_summary"]["pending_due_count"] == 1
    assert result["fleet_summary"]["pending_delayed_count"] == 1
    assert result["fleet_summary"]["retry_pending_count"] == 1
    assert result["fleet_summary"]["claimed_active_count"] == 1
    assert result["fleet_summary"]["claimed_expired_count"] == 1
    assert result["fleet_summary"]["recommended_worker_count"] == 2
    assert result["fleet_summary"]["healthy_worker_count"] == 1
    assert result["fleet_summary"]["degraded_worker_count"] == 1
    assert result["scaling_recommendation"]["recommended_action"] == "scale_generated_payload_extraction_workers"
    assert result["execution_policy"]["worker_ids_hash_only_returned"] is True
    assert "generated_site_crawler_payload_extraction_worker_fleet_profile" in result["limitations"]
    assert "payload-worker-a" not in str(result)
    assert "claim-token" not in str(result)


def test_write_next_frontier_payload_candidate_dry_run_reads_bounded_source_without_writing(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    source_key = "get-artifacts/aa/raw.html"
    storage.objects[source_key] = b"<html><script>ignore()</script><body><h1>Useful title</h1><p>Important topic text.</p></body></html>"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    request = _schedule_cursor_request(
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
            "completion_status": "completed",
            "summary": {
                "profile": "generated-site-crawler-schedule-ready-plan-completion-summary-v1",
                "site_crawler_id": 41,
                "crawl_job_id": 55,
                "frontier_job_created": True,
            },
        }
    )
    attempt = FrontierAttempt(
        id=701,
        crawl_job_id=55,
        url_id=1001,
        status="captured",
        result_json={"capture_kind": "get", "capture_id": 9001},
        finished_at=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
    )
    artifact = GetArtifact(
        id=9001,
        storage_path=source_key,
        content_hash=hashlib.sha256(storage.objects[source_key]).hexdigest(),
        size_bytes=len(storage.objects[source_key]),
    )
    crawler = _active_payload_crawler()
    crawler.storage_policy_json = {**crawler.storage_policy_json, "max_payload_bytes": 4096}
    db = _FrontierPayloadExtractionDb(
        crawler=crawler,
        run=_generated_run(),
        request=request,
        attempts=[attempt],
        artifacts=[artifact],
    )

    result = service.write_next_frontier_payload_candidate(db, crawler_id=41, limit=10, apply=False)

    assert result["profile"] == "generated-site-crawler-frontier-payload-extraction-write-next-v1"
    assert result["execution_status"] == "dry_run_ready"
    assert result["payload_bytes_read"] is True
    assert result["payload_written"] is False
    assert result["payload_writer_result"] is None
    assert result["extraction_summary"]["extracted_text_char_count"] > 0
    assert result["extraction_summary"]["idempotency_key_hash_prefix"] == hashlib.sha256(
        b"generated-site-crawler:41:frontier-attempt:701:capture:get:9001:run:30"
    ).hexdigest()[:16]
    assert storage.put_calls == []
    assert db.added == []
    assert "dry_run_only" in result["limitations"]
    assert "source_payload_bytes_not_returned" in result["limitations"]


def test_write_next_frontier_payload_candidate_apply_records_useful_payload(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    source_key = "get-artifacts/aa/raw.html"
    storage.objects[source_key] = b"<html><body><h1>Useful title</h1><p>Important topic text.</p></body></html>"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    request = _schedule_cursor_request(
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
            "completion_status": "completed",
            "summary": {
                "profile": "generated-site-crawler-schedule-ready-plan-completion-summary-v1",
                "site_crawler_id": 41,
                "crawl_job_id": 55,
                "frontier_job_created": True,
            },
        }
    )
    attempt = FrontierAttempt(
        id=701,
        crawl_job_id=55,
        url_id=1001,
        status="captured",
        result_json={"capture_kind": "get", "capture_id": 9001},
        finished_at=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
    )
    artifact = GetArtifact(
        id=9001,
        storage_path=source_key,
        content_hash=hashlib.sha256(storage.objects[source_key]).hexdigest(),
        size_bytes=len(storage.objects[source_key]),
    )
    crawler = _active_payload_crawler()
    crawler.storage_policy_json = {**crawler.storage_policy_json, "max_payload_bytes": 4096}
    db = _FrontierPayloadExtractionDb(
        crawler=crawler,
        run=_generated_run(),
        request=request,
        attempts=[attempt],
        artifacts=[artifact],
    )

    result = service.write_next_frontier_payload_candidate(db, crawler_id=41, limit=10, apply=True)

    assert result["execution_status"] == "payload_writer_called"
    assert result["payload_bytes_read"] is True
    assert result["payload_written"] is True
    assert result["payload_writer_result"]["storage_decision"] == "stored"
    assert db.committed is True
    assert len(db.added) == 1
    row = db.added[0]
    assert row.source_capture_kind == "get"
    assert row.source_capture_id == 9001
    assert row.idempotency_key == "generated-site-crawler:41:frontier-attempt:701:capture:get:9001:run:30"
    assert row.provenance_json["extractor"] == "generated-site-crawler-frontier-baseline-useful-payload-v1"
    assert row.provenance_json["source_digest_prefix"] == hashlib.sha256(storage.objects[source_key]).hexdigest()[:16]
    assert len(storage.put_calls) == 1
    stored_payload = json.loads(storage.put_calls[0][1].decode("utf-8"))
    assert stored_payload["profile"] == "generated-site-crawler-frontier-baseline-useful-payload-v1"
    assert stored_payload["text"] == "Useful title Important topic text."
    assert "extracted_payload_body_not_returned" in result["limitations"]


def test_write_next_frontier_payload_candidate_uses_schema_guided_site_fields(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    source_key = "get-artifacts/aa/schema.html"
    storage.objects[source_key] = (
        b"<html><body><article>"
        b"<h1 class=\"headline\">Schema title</h1>"
        b"<p data-role=\"summary\">Precise summary text.</p>"
        b"<nav>template link</nav>"
        b"</article></body></html>"
    )
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    request = _schedule_cursor_request(
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
            "completion_status": "completed",
            "summary": {
                "profile": "generated-site-crawler-schedule-ready-plan-completion-summary-v1",
                "site_crawler_id": 41,
                "crawl_job_id": 55,
                "frontier_job_created": True,
            },
        }
    )
    attempt = FrontierAttempt(
        id=701,
        crawl_job_id=55,
        url_id=1001,
        status="captured",
        result_json={"capture_kind": "get", "capture_id": 9001},
        finished_at=datetime(2026, 5, 23, 10, 20, tzinfo=UTC),
    )
    artifact = GetArtifact(
        id=9001,
        storage_path=source_key,
        content_hash=hashlib.sha256(storage.objects[source_key]).hexdigest(),
        size_bytes=len(storage.objects[source_key]),
    )
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v1",
            "selector_version": "selector-v1",
            "fields": [
                {"name": "title", "selector": "h1.headline"},
                {"name": "summary", "selector": "p[data-role=summary]"},
            ],
        }
    )
    crawler.storage_policy_json = {**crawler.storage_policy_json, "max_payload_bytes": 4096}
    db = _FrontierPayloadExtractionDb(
        crawler=crawler,
        run=_generated_run(),
        request=request,
        attempts=[attempt],
        artifacts=[artifact],
    )

    result = service.write_next_frontier_payload_candidate(db, crawler_id=41, limit=10, apply=True)

    assert result["execution_status"] == "payload_writer_called"
    assert result["payload_written"] is True
    assert result["extraction_summary"]["profile"] == "generated-site-crawler-frontier-schema-guided-useful-payload-v1"
    assert result["extraction_summary"]["field_count"] == 2
    assert result["extraction_summary"]["matched_field_count"] == 2
    assert result["extraction_summary"]["field_coverage_ratio"] == 1.0
    assert "schema_guided_site_specific_extractor" in result["limitations"]
    assert "not_autonomous_ai_extractor" in result["limitations"]
    assert "Schema title" not in str(result)
    assert "Precise summary text." not in str(result)
    row = db.added[0]
    assert row.provenance_json["extractor"] == "generated-site-crawler-frontier-schema-guided-useful-payload-v1"
    assert row.provenance_json["field_count"] == 2
    assert row.provenance_json["matched_field_count"] == 2
    assert "Schema title" not in str(row.provenance_json)
    stored_payload = json.loads(storage.put_calls[0][1].decode("utf-8"))
    assert stored_payload["profile"] == "generated-site-crawler-frontier-schema-guided-useful-payload-v1"
    assert stored_payload["schema_version"] == "schema-v1"
    assert stored_payload["selector_version"] == "selector-v1"
    assert [field["value"] for field in stored_payload["fields"]] == ["Schema title", "Precise summary text."]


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


def test_schedule_worker_tick_claims_pending_schedule_request_and_returns_safe_plan() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _schedule_cursor_crawler(
        seed_urls_json=["https://example.com/seed-a", "https://example.com/seed-b"],
        field_schema_json={"schema_version": "schema-v1", "selector_version": "selector-v1"},
    )
    run = _generated_run(id=30, script_id=12, status="generated")
    request = _schedule_worker_request(
        request_json={
            "profile": "generated-site-crawler-schedule-request-v1",
            "crawler": {
                "id": 41,
                "script_id": 12,
                "latest_run_id": 30,
                "next_due_at": "2026-05-23T10:00:00+00:00",
            },
            "schedule": {"trigger": "interval", "interval_hours": 24},
            "scope": {"apex_domain": "example.com", "allowed_path_prefix_count": 1},
            "topic_objective": {"topic": "snn", "objective_present": True},
            "seed_url_count": 2,
            "execution_policy": {"launch_crawler": False, "advances_next_due_at": False},
        },
    )
    db = _WorkerDb(requests=[request], crawlers=[crawler], runs=[run])

    result = service.schedule_worker_tick(
        db,
        worker_id="site-worker-a",
        visibility_timeout_seconds=90,
        now=datetime(2026, 5, 23, 10, 5, tzinfo=UTC),
    )

    assert db.committed is True
    assert request.request_status == "claimed"
    assert request.claimed_by_worker == "site-worker-a"
    assert request.claim_expires_at == datetime(2026, 5, 23, 10, 6, 30, tzinfo=UTC)
    assert request.claim_token_hash is not None
    assert request.claim_token_hash_prefix == request.claim_token_hash[:16]
    assert request.claim_json["plan_status"] == "ready"
    assert request.claim_json["execution_policy"]["launch_crawler"] is False
    assert result["tick_result"] == "claimed"
    assert result["plan_status"] == "ready"
    assert result["claim_token"]
    assert result["request"]["request_status"] == "claimed"
    plan = result["execution_plan"]
    assert plan["request_id"] == 601
    assert plan["site_crawler_id"] == 41
    assert plan["script_id"] == 12
    assert plan["latest_run_id"] == 30
    assert plan["generated_run_status"] == "generated"
    assert plan["seed_url_count"] == 2
    assert plan["policy_flags"]["launch_crawler"] is False
    assert plan["policy_flags"]["raw_seed_urls_returned"] is False
    assert "https://example.com/seed-a" not in str(result)
    assert "request_json" not in result
    assert "print('raw script')" not in str(result)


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


def test_record_useful_payload_rejects_removed_minhash_lsh_policy(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    crawler = _active_payload_crawler(
        storage_policy_json={
            **_active_payload_crawler().storage_policy_json,
            "minhash_lsh_index_enabled": True,
            "minhash_permutation_count": 16,
            "lsh_band_count": 4,
        }
    )
    db = _PayloadDb(crawler=crawler, run=_generated_run())

    with pytest.raises(ValueError, match="generated_site_crawler_payload_lsh_bands has been removed"):
        service.record_useful_payload(
            db,
            crawler_id=41,
            generated_run_id=30,
            payload=b"useful alpha beta gamma delta epsilon zeta eta theta text",
            content_type="text/plain",
            idempotency_key="minhash-payload",
        )

    assert db.added == []
    assert storage.put_calls == []


def test_record_useful_payload_rejects_removed_similarity_policy(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    policy = {
        **_active_payload_crawler().storage_policy_json,
        "similarity_storage_skip_enabled": True,
        "similarity_storage_skip_min_score": 0.9,
        "similarity_storage_skip_candidate_limit": 10,
    }
    crawler = _active_payload_crawler(storage_policy_json=policy)
    db = _PayloadDb(crawler=crawler, run=_generated_run())

    with pytest.raises(ValueError, match="generated_site_crawler_payload_similarity_verifications have been removed"):
        service.record_useful_payload(
            db,
            crawler_id=41,
            generated_run_id=30,
            payload=b'{"title":"alpha","body":"shared useful topic text"}',
            content_type="application/json",
            source_capture_kind="get",
            source_capture_id=100,
        )

    assert db.added == []
    assert storage.put_calls == []


def test_record_useful_payload_rejects_removed_cross_crawler_similarity_policy(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    policy = {
        **_active_payload_crawler().storage_policy_json,
        "similarity_storage_skip_enabled": True,
        "cross_crawler_similarity_storage_skip_enabled": True,
        "similarity_storage_skip_min_score": 0.9,
        "similarity_storage_skip_candidate_limit": 10,
    }
    crawler = _active_payload_crawler(storage_policy_json=policy)
    db = _PayloadDb(crawler=crawler, run=_generated_run())

    with pytest.raises(ValueError, match="generated_site_crawler_payload_lsh_bands"):
        service.record_useful_payload(
            db,
            crawler_id=41,
            generated_run_id=30,
            payload=b'{"title":"alpha","body":"shared useful topic text"}',
            content_type="application/json",
            source_capture_kind="get",
            source_capture_id=100,
        )

    assert db.added == []
    assert storage.put_calls == []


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


def test_payload_storage_pressure_profile_summarizes_bounded_payload_rows_without_storage_keys() -> None:
    service = GeneratedSiteCrawlerService()
    stored = GeneratedSiteCrawlerPayload(
        id=701,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="stored",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/stored.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        content_signature_algorithm="normalized-payload-sha256-v1",
        content_signature="sha256:" + ("b" * 64),
        near_duplicate_decision="unique_signature",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        template_noise_ratio=0.05,
        schema_version="schema-v1",
        selector_version="selector-v1",
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    duplicate_skipped = GeneratedSiteCrawlerPayload(
        id=702,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="duplicate",
        payload_storage_key=None,
        payload_digest="sha256:" + ("c" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        content_signature_algorithm="normalized-payload-sha256-v1",
        content_signature="sha256:" + ("b" * 64),
        duplicate_of_payload_id=701,
        near_duplicate_decision="skipped_exact_signature_match",
        storage_decision="skipped",
        decision_reason="near_duplicate_signature_match",
        template_noise_ratio=0.2,
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    rejected = GeneratedSiteCrawlerPayload(
        id=703,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="rejected",
        payload_storage_key=None,
        payload_digest="sha256:" + ("d" * 64),
        payload_size_bytes=300,
        payload_content_type="text/plain",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="rejected",
        decision_reason="payload_size_exceeds_policy",
        template_noise_ratio=0.6,
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    other_crawler = GeneratedSiteCrawlerPayload(
        id=704,
        site_crawler_id=42,
        generated_run_id=30,
        script_id=12,
        idempotency_key="other-crawler",
        payload_storage_key="generated-site-crawler-payloads/crawler-42/aa/stored.json",
        payload_digest="sha256:" + ("e" * 64),
        payload_size_bytes=999,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    for index, row in enumerate((stored, duplicate_skipped, rejected, other_crawler)):
        row.created_at = datetime(2026, 5, 23, 10, index, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payloads=[stored, duplicate_skipped, rejected, other_crawler],
    )

    result = service.payload_storage_pressure_profile(db, limit=10, site_crawler_id=41, generated_run_id=30)

    assert result["profile"] == "generated-site-crawler-payload-storage-pressure-profile-v1"
    assert result["sampled_payload_count"] == 3
    assert result["payload_truncated"] is False
    assert result["storage_pressure"]["status"] == "storage_pressure_observed"
    assert result["storage_pressure"]["stored_payload_count"] == 1
    assert result["storage_pressure"]["skipped_payload_count"] == 1
    assert result["storage_pressure"]["rejected_payload_count"] == 1
    assert result["storage_pressure"]["duplicate_signature_skipped_count"] == 1
    assert result["storage_pressure"]["signature_present_count"] == 2
    assert result["storage_pressure"]["observed_payload_bytes"] == 500
    assert result["storage_pressure"]["stored_payload_bytes"] == 100
    assert result["storage_pressure"]["avoided_object_write_bytes"] == 400
    assert result["decision_reason_counts"]["near_duplicate_signature_match"] == 1
    assert result["near_duplicate_decision_counts"]["skipped_exact_signature_match"] == 1
    assert result["template_noise_bucket_counts"] == {
        "gt_0_50": 1,
        "lte_0_10": 1,
        "lte_0_25": 1,
    }
    assert "payload_storage_key_not_returned" in result["limitations"]
    assert all("payload_storage_key" not in row for row in result["payload_profiles"])
    assert result["payload_profiles"][0]["payload_digest_prefix"] == "sha256:" + ("a" * 16)
    assert result["payload_profiles"][0]["content_signature_prefix"] == "sha256:" + ("b" * 16)


def test_payload_field_similarity_candidate_profile_uses_minimized_field_evidence_without_values() -> None:
    service = GeneratedSiteCrawlerService()
    title_hash = "a" * 16
    author_hash = "b" * 16
    title_digest = "c" * 16
    author_digest = "d" * 16

    def provenance(*fields: dict[str, object]) -> dict[str, object]:
        return {
            "field_evidence": {
                "profile": "generated-site-crawler-field-evidence-minimized-v1",
                "field_count": len(fields),
                "fields": list(fields),
                "raw_field_values_returned": False,
                "raw_text_returned": False,
            }
        }

    rows = [
        GeneratedSiteCrawlerPayload(
            id=701,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            payload_digest="sha256:" + ("1" * 64),
            payload_size_bytes=100,
            payload_kind="ai_useful_payload",
            payload_role="primary",
            storage_decision="stored",
            provenance_json=provenance(
                {
                    "field_name": "title",
                    "field_name_hash_prefix": title_hash,
                    "value_digest_prefix": title_digest,
                    "confidence_bucket": "very_high",
                    "evidence_source_bucket": "json_ld",
                    "value_length_bucket": "le_32",
                    "raw_value_returned": False,
                },
                {
                    "field_name": "author",
                    "field_name_hash_prefix": author_hash,
                    "value_digest_prefix": author_digest,
                    "confidence_bucket": "high",
                    "evidence_source_bucket": "microdata",
                    "value_length_bucket": "le_64",
                    "raw_value_returned": False,
                },
            ),
        ),
        GeneratedSiteCrawlerPayload(
            id=702,
            site_crawler_id=41,
            generated_run_id=31,
            script_id=12,
            payload_digest="sha256:" + ("2" * 64),
            payload_size_bytes=120,
            payload_kind="ai_useful_payload",
            payload_role="primary",
            storage_decision="stored",
            provenance_json=provenance(
                {
                    "field_name": "title",
                    "field_name_hash_prefix": title_hash,
                    "value_digest_prefix": title_digest,
                    "confidence_bucket": "high",
                    "evidence_source_bucket": "json_ld",
                    "value_length_bucket": "le_32",
                    "raw_value_returned": False,
                },
                {
                    "field_name": "author",
                    "field_name_hash_prefix": author_hash,
                    "value_digest_prefix": author_digest,
                    "confidence_bucket": "medium",
                    "evidence_source_bucket": "microdata",
                    "value_length_bucket": "le_64",
                    "raw_value_returned": False,
                },
            ),
        ),
        GeneratedSiteCrawlerPayload(
            id=703,
            site_crawler_id=42,
            generated_run_id=32,
            script_id=12,
            payload_digest="sha256:" + ("3" * 64),
            payload_size_bytes=140,
            payload_kind="ai_useful_payload",
            payload_role="primary",
            storage_decision="stored",
            provenance_json=provenance(
                {
                    "field_name": "title",
                    "field_name_hash_prefix": title_hash,
                    "value_digest_prefix": title_digest,
                    "confidence_bucket": "very_high",
                    "evidence_source_bucket": "json_ld",
                    "value_length_bucket": "le_32",
                    "raw_value_returned": False,
                }
            ),
        ),
    ]
    for row in rows:
        row.created_at = datetime(2026, 5, 23, 13, 0, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payloads=rows,
    )

    result = service.payload_field_similarity_candidate_profile(db, limit=10)

    assert result["profile"] == "generated-site-crawler-payload-field-similarity-candidate-profile-v1"
    assert result["sampled_payload_count"] == 3
    assert result["payloads_with_field_evidence_count"] == 3
    assert result["field_evidence_count"] == 5
    assert result["candidate_pair_count"] == 3
    assert result["same_crawler_candidate_pair_count"] == 1
    assert result["cross_crawler_candidate_pair_count"] == 2
    assert result["profile_policy"]["reads_payload_body"] is False
    assert result["profile_policy"]["returns_raw_field_value"] is False
    assert "raw_field_values_not_returned" in result["limitations"]
    first = result["candidate_profiles"][0]
    assert first["payload_id"] == 701
    assert first["candidate_payload_id"] == 702
    assert first["shared_field_digest_count"] == 2
    assert first["field_similarity_strength_bucket"] == "multiple_fields"
    assert first["shared_fields"][0]["value_digest_prefix"] == title_digest
    assert first["shared_fields"][0]["raw_value_returned"] is False
    assert first["payload_storage_key_returned"] is False
    assert "sensitive" not in str(result).lower()


def test_payload_field_similarity_storage_gate_preview_recommends_same_crawler_skip_without_writing() -> None:
    service = GeneratedSiteCrawlerService()
    title_hash = "a" * 16
    author_hash = "b" * 16
    title_digest = "c" * 16
    author_digest = "d" * 16

    def provenance(*fields: dict[str, object]) -> dict[str, object]:
        return {
            "field_evidence": {
                "profile": "generated-site-crawler-field-evidence-minimized-v1",
                "field_count": len(fields),
                "fields": list(fields),
                "raw_field_values_returned": False,
                "raw_text_returned": False,
            }
        }

    def field(name: str, field_hash: str, value_digest: str) -> dict[str, object]:
        return {
            "field_name": name,
            "field_name_hash_prefix": field_hash,
            "value_digest_prefix": value_digest,
            "confidence_bucket": "high",
            "evidence_source_bucket": "json_ld",
            "value_length_bucket": "le_32",
            "raw_value_returned": False,
        }

    rows = [
        GeneratedSiteCrawlerPayload(
            id=701,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            payload_digest="sha256:" + ("1" * 64),
            payload_kind="ai_useful_payload",
            payload_role="primary",
            storage_decision="stored",
            provenance_json=provenance(
                field("title", title_hash, title_digest),
                field("author", author_hash, author_digest),
            ),
        ),
        GeneratedSiteCrawlerPayload(
            id=702,
            site_crawler_id=41,
            generated_run_id=31,
            script_id=12,
            payload_digest="sha256:" + ("2" * 64),
            payload_kind="ai_useful_payload",
            payload_role="primary",
            storage_decision="stored",
            provenance_json=provenance(
                field("title", title_hash, title_digest),
                field("author", author_hash, author_digest),
            ),
        ),
        GeneratedSiteCrawlerPayload(
            id=703,
            site_crawler_id=42,
            generated_run_id=32,
            script_id=12,
            payload_digest="sha256:" + ("3" * 64),
            payload_kind="ai_useful_payload",
            payload_role="primary",
            storage_decision="stored",
            provenance_json=provenance(field("title", title_hash, title_digest)),
        ),
    ]
    for row in rows:
        row.created_at = datetime(2026, 5, 23, 13, 0, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payloads=rows,
    )

    result = service.payload_field_similarity_storage_gate_preview(
        db,
        limit=10,
        min_shared_field_digest_count=2,
    )

    assert result["profile"] == "generated-site-crawler-payload-field-similarity-storage-gate-preview-v1"
    assert result["candidate_source"]["profile"] == "generated-site-crawler-payload-field-similarity-candidate-profile-v1"
    assert result["would_skip_payload_count"] == 1
    assert result["below_threshold_candidate_count"] == 0
    assert result["skipped_cross_crawler_candidate_count"] == 2
    assert result["gate_policy"]["preview_only"] is True
    assert result["gate_policy"]["storage_skip_decision"] is False
    assert "not_storage_skip_decision" in result["limitations"]
    preview = result["candidate_profiles"][0]
    assert preview["would_skip_payload_id"] == 702
    assert preview["duplicate_of_payload_id"] == 701
    assert preview["shared_field_digest_count"] == 2
    assert preview["preview_decision"] == "would_skip_by_field_similarity"
    assert preview["payload_storage_key_returned"] is False
    assert preview["raw_field_values_returned"] is False
    assert "payload_storage_key" not in str(preview["shared_fields"])


def _create_generated_site_crawler_payloads_sqlite_table(connection: object) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE generated_site_crawler_payloads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                site_crawler_id INTEGER NOT NULL,
                generated_run_id INTEGER NOT NULL,
                script_id INTEGER NOT NULL,
                source_capture_kind VARCHAR(16),
                source_capture_id INTEGER,
                idempotency_key VARCHAR(255) NOT NULL UNIQUE,
                payload_storage_key TEXT,
                payload_digest VARCHAR(71),
                payload_size_bytes INTEGER,
                payload_content_type VARCHAR(120),
                payload_kind VARCHAR(64) NOT NULL,
                payload_role VARCHAR(32) NOT NULL,
                payload_storage_backend VARCHAR(64) NOT NULL,
                payload_hash_algorithm VARCHAR(32) NOT NULL,
                content_signature_algorithm VARCHAR(64),
                content_signature VARCHAR(71),
                duplicate_of_payload_id INTEGER,
                near_duplicate_decision VARCHAR(32),
                storage_decision VARCHAR(32) NOT NULL,
                decision_reason VARCHAR(120) NOT NULL,
                template_noise_ratio FLOAT,
                source_response_digest VARCHAR(71),
                schema_version VARCHAR(64),
                selector_version VARCHAR(64),
                storage_policy_json JSON NOT NULL,
                provenance_json JSON,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
            )
            """
        )
    )


def _create_selector_repair_trial_sqlite_tables(connection: object) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE generated_site_crawlers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                crawler_key VARCHAR(255) NOT NULL UNIQUE,
                apex_domain_id INTEGER,
                script_id INTEGER NOT NULL,
                latest_run_id INTEGER,
                route_package_id INTEGER,
                site_name VARCHAR(255),
                owner VARCHAR(120),
                status VARCHAR(32) NOT NULL DEFAULT 'draft',
                deployment_status VARCHAR(64) NOT NULL DEFAULT 'not_deployed',
                schedule_status VARCHAR(32) NOT NULL DEFAULT 'inactive',
                review_status VARCHAR(32) NOT NULL DEFAULT 'unreviewed',
                scope_json JSON NOT NULL,
                seed_urls_json JSON,
                topic_objective_json JSON NOT NULL,
                schedule_json JSON NOT NULL,
                field_schema_json JSON,
                quality_slo_json JSON NOT NULL,
                storage_policy_json JSON NOT NULL,
                reviewed_at DATETIME,
                reviewer VARCHAR(120),
                review_note TEXT,
                last_scheduled_at DATETIME,
                next_due_at DATETIME,
                last_success_at DATETIME,
                last_failure_at DATETIME,
                metadata_json JSON,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE generated_crawler_automation_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_key VARCHAR(255) NOT NULL UNIQUE,
                script_id INTEGER NOT NULL,
                latest_run_id INTEGER,
                automation_kind VARCHAR(32) NOT NULL,
                automation_status VARCHAR(64) NOT NULL,
                deployment_status VARCHAR(64) NOT NULL,
                trigger VARCHAR(120) NOT NULL,
                request_status VARCHAR(32) NOT NULL DEFAULT 'pending',
                requested_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                request_json JSON NOT NULL,
                claimed_by_worker VARCHAR(120),
                claimed_at DATETIME,
                claim_expires_at DATETIME,
                claim_token_hash VARCHAR(64),
                claim_token_hash_prefix VARCHAR(16),
                claim_count INTEGER NOT NULL DEFAULT 0,
                claim_json JSON,
                completed_at DATETIME,
                completion_status VARCHAR(32),
                completion_json JSON,
                schedule_cursor_processed_at DATETIME
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE get_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                storage_path TEXT,
                content_hash VARCHAR(64),
                size_bytes INTEGER NOT NULL,
                content_type_code INTEGER,
                payload_kind VARCHAR(64),
                payload_role VARCHAR(32),
                payload_storage_backend VARCHAR(64),
                payload_hash_algorithm VARCHAR(32),
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
            )
            """
        )
    )
    _create_generated_site_crawler_payloads_sqlite_table(connection)


def test_payload_lsh_candidate_profile_skips_removed_ledger_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_generated_site_crawler_payloads_sqlite_table(connection)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        db.add(
            GeneratedSiteCrawlerPayload(
                site_crawler_id=41,
                generated_run_id=30,
                script_id=12,
                idempotency_key="payload-real-session-lsh",
                payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/701.json",
                payload_digest="sha256:" + ("a" * 64),
                payload_size_bytes=100,
                payload_content_type="application/json",
                payload_kind="ai_useful_payload",
                payload_role="primary",
                payload_storage_backend="artifact_storage",
                payload_hash_algorithm="sha256",
                content_signature_algorithm="normalized-payload-sha256-v1",
                content_signature="sha256:" + ("b" * 64),
                storage_decision="stored",
                decision_reason="stored_single_primary_payload",
                storage_policy_json={},
            )
        )
        db.commit()

        result = service.payload_lsh_candidate_profile(db, limit=10, site_crawler_id=41)

        assert result["source_status"] == "skipped_removed_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "generated_site_crawler_payload_lsh_bands"
        assert result["removed_ledger_table_query"] is False
        assert result["sampled_band_count"] == 0
        assert result["candidate_pair_count"] == 0
        assert result["profile_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_payload_lsh_band_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_payload_lsh_similarity_verification_paths_skip_removed_ledgers_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        verification = service.payload_lsh_similarity_verification_profile(
            db,
            limit=10,
            site_crawler_id=41,
        )

        assert verification["source_status"] == "skipped_removed_ledger"
        assert verification["ledger_table"] is None
        assert verification["removed_table"] == "generated_site_crawler_payload_lsh_bands"
        assert verification["removed_ledger_table_query"] is False
        assert verification["verified_candidate_pair_count"] == 0
        assert verification["payload_read_count"] == 0
        assert verification["profile_policy"]["removed_lsh_band_ledger_table_query"] is False

        ledger = service.record_payload_lsh_similarity_verifications(db, limit=10, site_crawler_id=41)

        assert ledger["source_status"] == "skipped_removed_ledger"
        assert ledger["ledger_table"] is None
        assert ledger["removed_table"] == "generated_site_crawler_payload_similarity_verifications"
        assert ledger["removed_candidate_table"] == "generated_site_crawler_payload_lsh_bands"
        assert ledger["removed_ledger_table_query"] is False
        assert ledger["recorded_verification_count"] == 0
        assert ledger["ledger_policy"]["similarity_verification_ledger_write"] is False
        assert ledger["ledger_policy"]["removed_similarity_verification_ledger_table_query"] is False
        assert "generated_site_crawler_payload_similarity_verification_ledger_removed" in ledger["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_payload_similarity_storage_gate_preview_skips_removed_verification_ledger_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = service.payload_similarity_storage_gate_preview(
            db,
            limit=10,
            site_crawler_id=41,
            min_similarity_score=0.95,
        )

        assert result["source_status"] == "skipped_removed_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "generated_site_crawler_payload_similarity_verifications"
        assert result["removed_ledger_table_query"] is False
        assert result["sampled_verification_count"] == 0
        assert result["would_skip_payload_count"] == 0
        assert result["gate_policy"]["storage_skip_decision"] is False
        assert result["gate_policy"]["removed_similarity_verification_ledger_table_query"] is False
        assert "generated_site_crawler_payload_similarity_verification_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_payload_schema_compatibility_profile_detects_version_drift_without_storage_keys() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": ["title", "body"],
        }
    )
    matching = GeneratedSiteCrawlerPayload(
        id=711,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="matching",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/matching.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        content_signature_algorithm="normalized-payload-sha256-v1",
        content_signature="sha256:" + ("b" * 64),
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        schema_version="schema-v2",
        selector_version="selector-v1",
        storage_policy_json=crawler.storage_policy_json,
    )
    mismatched = GeneratedSiteCrawlerPayload(
        id=712,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="mismatched",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/mismatched.json",
        payload_digest="sha256:" + ("c" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        content_signature_algorithm="normalized-payload-sha256-v1",
        content_signature="sha256:" + ("d" * 64),
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        schema_version="schema-v1",
        selector_version="selector-v2",
        storage_policy_json=crawler.storage_policy_json,
    )
    missing = GeneratedSiteCrawlerPayload(
        id=713,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="missing",
        payload_storage_key=None,
        payload_digest="sha256:" + ("e" * 64),
        payload_size_bytes=80,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="skipped",
        decision_reason="template_noise_exceeds_policy",
        storage_policy_json=crawler.storage_policy_json,
    )
    for index, row in enumerate((matching, mismatched, missing)):
        row.created_at = datetime(2026, 5, 23, 11, index, tzinfo=UTC)
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=[matching, mismatched, missing])

    result = service.payload_schema_compatibility_profile(db, limit=10, site_crawler_id=41, generated_run_id=30)

    assert result["profile"] == "generated-site-crawler-payload-schema-compatibility-profile-v1"
    assert result["site_crawler_found"] is True
    assert result["sampled_payload_count"] == 3
    assert result["payload_truncated"] is False
    assert result["compatibility"]["status"] == "expected_version_mismatch_observed"
    assert result["compatibility"]["expected_schema_version"] == "schema-v2"
    assert result["compatibility"]["expected_selector_version"] == "selector-v1"
    assert result["compatibility"]["missing_schema_version_count"] == 1
    assert result["compatibility"]["missing_selector_version_count"] == 1
    assert result["compatibility"]["expected_schema_mismatch_count"] == 1
    assert result["compatibility"]["expected_selector_mismatch_count"] == 1
    assert result["compatibility"]["stored_payload_count"] == 2
    assert result["compatibility"]["compatible_stored_payload_count"] == 1
    assert result["compatibility"]["incompatible_stored_payload_count"] == 1
    assert result["schema_version_counts"] == {"missing": 1, "schema-v1": 1, "schema-v2": 1}
    assert result["selector_version_counts"] == {"missing": 1, "selector-v1": 1, "selector-v2": 1}
    assert result["storage_decision_counts"] == {"skipped": 1, "stored": 2}
    assert "expected_schema_version_mismatch" in result["compatibility"]["findings"]
    assert "expected_selector_version_mismatch" in result["compatibility"]["findings"]
    assert "payload_storage_key_not_returned" in result["limitations"]
    assert all("payload_storage_key" not in row for row in result["payload_profiles"])
    assert result["payload_profiles"][0]["schema_compatibility"] == "compatible"
    assert result["payload_profiles"][1]["schema_compatibility"] == "mismatch"
    assert result["payload_profiles"][2]["schema_compatibility"] == "missing"


def test_payload_schema_compatibility_profile_handles_missing_crawler_as_read_only_finding() -> None:
    service = GeneratedSiteCrawlerService()
    payload = GeneratedSiteCrawlerPayload(
        id=714,
        site_crawler_id=42,
        generated_run_id=30,
        script_id=12,
        idempotency_key="orphan-crawler-filter",
        payload_storage_key=None,
        payload_digest="sha256:" + ("f" * 64),
        payload_size_bytes=80,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        schema_version="schema-v1",
        selector_version="selector-v1",
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    payload.created_at = datetime(2026, 5, 23, 12, 0, tzinfo=UTC)
    db = _PayloadDb(crawler=_active_payload_crawler(id=41), run=_generated_run(), existing_payloads=[payload])

    result = service.payload_schema_compatibility_profile(db, limit=10, site_crawler_id=42)

    assert result["site_crawler_found"] is False
    assert result["compatibility"]["status"] == "compatible_recent_payloads"
    assert "site_crawler_not_found" in result["compatibility"]["findings"]
    assert result["payload_profiles"][0]["schema_compatibility"] == "observed_without_expected_version"


def test_payload_quality_trend_profile_summarizes_recent_metadata_without_payload_keys() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v1"},
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    stored = GeneratedSiteCrawlerPayload(
        id=721,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="quality-stored",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/stored.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        content_signature_algorithm="normalized-payload-sha256-v1",
        content_signature="sha256:" + ("b" * 64),
        near_duplicate_decision="unique_signature",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        template_noise_ratio=0.1,
        schema_version="schema-v2",
        selector_version="selector-v1",
        storage_policy_json=crawler.storage_policy_json,
    )
    duplicate = GeneratedSiteCrawlerPayload(
        id=722,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="quality-duplicate",
        payload_storage_key=None,
        payload_digest="sha256:" + ("c" * 64),
        payload_size_bytes=120,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        content_signature_algorithm="normalized-payload-sha256-v1",
        content_signature="sha256:" + ("b" * 64),
        duplicate_of_payload_id=721,
        near_duplicate_decision="skipped_exact_signature_match",
        storage_decision="skipped",
        decision_reason="near_duplicate_signature_match",
        template_noise_ratio=0.2,
        schema_version="schema-v2",
        selector_version="selector-v1",
        storage_policy_json=crawler.storage_policy_json,
    )
    rejected = GeneratedSiteCrawlerPayload(
        id=723,
        site_crawler_id=41,
        generated_run_id=31,
        script_id=12,
        idempotency_key="quality-rejected",
        payload_storage_key=None,
        payload_digest="sha256:" + ("d" * 64),
        payload_size_bytes=300,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="rejected",
        decision_reason="payload_size_exceeds_policy",
        template_noise_ratio=0.4,
        schema_version="schema-v1",
        selector_version=None,
        storage_policy_json=crawler.storage_policy_json,
    )
    for row, created_at in (
        (stored, datetime(2026, 5, 23, 9, 0, tzinfo=UTC)),
        (duplicate, datetime(2026, 5, 23, 10, 0, tzinfo=UTC)),
        (rejected, datetime(2026, 5, 24, 9, 0, tzinfo=UTC)),
    ):
        row.created_at = created_at
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=[stored, duplicate, rejected])

    result = service.payload_quality_trend_profile(db, limit=10, site_crawler_id=41)

    assert result["profile"] == "generated-site-crawler-payload-quality-trend-profile-v1"
    assert result["sampled_payload_count"] == 3
    assert result["payload_truncated"] is False
    assert result["site_crawler_found"] is True
    quality = result["quality_trend"]
    assert quality["status"] == "quality_pressure_observed"
    assert quality["expected_schema_version"] == "schema-v2"
    assert quality["expected_selector_version"] == "selector-v1"
    assert quality["max_template_noise_ratio"] == 0.25
    assert quality["payload_count"] == 3
    assert quality["stored_payload_count"] == 1
    assert quality["skipped_payload_count"] == 1
    assert quality["rejected_payload_count"] == 1
    assert quality["stored_payload_rate"] == 0.3333
    assert quality["duplicate_signature_skipped_count"] == 1
    assert quality["schema_mismatch_count"] == 1
    assert quality["selector_missing_count"] == 1
    assert quality["template_noise_over_policy_count"] == 1
    assert quality["average_template_noise_ratio"] == 0.2333
    assert quality["observed_payload_bytes"] == 520
    assert quality["stored_payload_bytes"] == 100
    assert quality["avoided_object_write_bytes"] == 420
    assert "duplicate_signature_skip_observed" in quality["findings"]
    assert "template_noise_over_policy_observed" in quality["findings"]
    assert "schema_version_mismatch" in quality["findings"]
    assert "selector_version_missing" in quality["findings"]
    run_profiles = {profile["bucket"]: profile for profile in result["run_profiles"]}
    assert run_profiles["run-30"]["payload_count"] == 2
    assert run_profiles["run-31"]["rejected_payload_count"] == 1
    day_profiles = {profile["bucket"]: profile for profile in result["day_profiles"]}
    assert day_profiles["2026-05-23"]["payload_count"] == 2
    assert day_profiles["2026-05-24"]["payload_count"] == 1
    assert "payload_storage_key_not_returned" in result["limitations"]
    assert all("payload_storage_key" not in row for row in result["payload_profiles"])
    assert result["payload_profiles"][2]["template_noise_over_policy"] is True


def test_payload_quality_alert_profile_derives_low_cardinality_alerts_without_payload_keys() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v1"},
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    stored = GeneratedSiteCrawlerPayload(
        id=721,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="quality-alert-stored",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/stored.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        template_noise_ratio=0.1,
        schema_version="schema-v2",
        selector_version="selector-v1",
        storage_policy_json=crawler.storage_policy_json,
    )
    rejected_schema = GeneratedSiteCrawlerPayload(
        id=722,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="quality-alert-rejected-schema",
        payload_storage_key=None,
        payload_digest="sha256:" + ("b" * 64),
        payload_size_bytes=120,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="rejected",
        decision_reason="payload_size_exceeds_policy",
        template_noise_ratio=0.4,
        schema_version="schema-v1",
        selector_version=None,
        storage_policy_json=crawler.storage_policy_json,
    )
    rejected_selector = GeneratedSiteCrawlerPayload(
        id=723,
        site_crawler_id=41,
        generated_run_id=31,
        script_id=12,
        idempotency_key="quality-alert-rejected-selector",
        payload_storage_key=None,
        payload_digest="sha256:" + ("c" * 64),
        payload_size_bytes=140,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="rejected",
        decision_reason="payload_size_exceeds_policy",
        template_noise_ratio=0.5,
        schema_version=None,
        selector_version="selector-v2",
        storage_policy_json=crawler.storage_policy_json,
    )
    for index, row in enumerate((stored, rejected_schema, rejected_selector)):
        row.created_at = datetime(2026, 5, 24, 9, index, tzinfo=UTC)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=[stored, rejected_schema, rejected_selector],
    )

    result = service.payload_quality_alert_profile(db, limit=10, site_crawler_id=41, min_payload_count=3)

    assert result["profile"] == "generated-site-crawler-payload-quality-alert-profile-v1"
    assert result["source"] == "generated_site_crawler_payload_quality_trend_profile"
    assert result["sampled_payload_count"] == 3
    assert result["alert_status"] == "critical"
    alert_names = {alert["alert_name"]: alert for alert in result["alerts"]}
    assert alert_names["rejected_payload_rate_high"]["severity"] == "critical"
    assert alert_names["stored_payload_rate_low"]["severity"] == "critical"
    assert alert_names["schema_selector_issue_rate_high"]["severity"] == "critical"
    assert alert_names["template_noise_over_policy_rate_high"]["severity"] == "critical"
    assert result["quality_trend_summary"]["rejected_payload_rate"] == 0.6667
    assert result["profile_policy"]["writes_alert_rows"] is False
    assert result["profile_policy"]["sends_notifications"] is False
    assert "payload_storage_key_not_returned" in result["limitations"]
    assert "not_notification_delivery" in result["limitations"]


def test_payload_quality_runbook_profile_maps_alerts_to_operator_guidance_without_payload_keys() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v1"},
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    stored = GeneratedSiteCrawlerPayload(
        id=721,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="quality-runbook-stored",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/stored.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        template_noise_ratio=0.1,
        schema_version="schema-v2",
        selector_version="selector-v1",
        storage_policy_json=crawler.storage_policy_json,
    )
    rejected = GeneratedSiteCrawlerPayload(
        id=722,
        site_crawler_id=41,
        generated_run_id=31,
        script_id=12,
        idempotency_key="quality-runbook-rejected",
        payload_storage_key=None,
        payload_digest="sha256:" + ("b" * 64),
        payload_size_bytes=120,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="rejected",
        decision_reason="payload_size_exceeds_policy",
        template_noise_ratio=0.5,
        schema_version="schema-v1",
        selector_version=None,
        storage_policy_json=crawler.storage_policy_json,
    )
    skipped = GeneratedSiteCrawlerPayload(
        id=723,
        site_crawler_id=41,
        generated_run_id=31,
        script_id=12,
        idempotency_key="quality-runbook-skipped",
        payload_storage_key=None,
        payload_digest="sha256:" + ("c" * 64),
        payload_size_bytes=140,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        content_signature_algorithm="normalized-payload-sha256-v1",
        content_signature="sha256:" + ("d" * 64),
        duplicate_of_payload_id=721,
        near_duplicate_decision="skipped_exact_signature_match",
        storage_decision="skipped",
        decision_reason="near_duplicate_signature_match",
        template_noise_ratio=0.3,
        schema_version=None,
        selector_version="selector-v2",
        storage_policy_json=crawler.storage_policy_json,
    )
    for index, row in enumerate((stored, rejected, skipped)):
        row.created_at = datetime(2026, 5, 24, 10, index, tzinfo=UTC)
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=[stored, rejected, skipped])

    result = service.payload_quality_runbook_profile(db, limit=10, site_crawler_id=41, min_payload_count=3)

    assert result["profile"] == "generated-site-crawler-payload-quality-runbook-profile-v1"
    assert result["source"] == "generated_site_crawler_payload_quality_alert_profile"
    assert result["runbook_status"] == "critical"
    action_names = {action["recommended_action"] for action in result["recommended_actions"]}
    assert "review_payload_size_schema_and_storage_policy" in action_names
    assert "review_schema_selector_versions_and_repair_candidate" in action_names
    assert result["automation_policy"]["auto_remediation"] is False
    assert result["profile_policy"]["reads_payload_body"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "generated-site-crawler-payloads/crawler-41" not in dumped
    assert "payload_storage_key_not_returned" in result["limitations"]
    assert "not_notification_delivery" in result["limitations"]


def test_payload_quality_prometheus_metrics_renders_low_cardinality_snapshot_without_payload_keys() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v1"},
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    rejected = GeneratedSiteCrawlerPayload(
        id=731,
        site_crawler_id=41,
        generated_run_id=32,
        script_id=12,
        idempotency_key="quality-metrics-rejected",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/private.json",
        payload_digest="sha256:" + ("e" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="rejected",
        decision_reason="payload_size_exceeds_policy",
        template_noise_ratio=0.5,
        schema_version="schema-v1",
        selector_version=None,
        storage_policy_json=crawler.storage_policy_json,
    )
    rejected.created_at = datetime(2026, 5, 24, 11, 0, tzinfo=UTC)
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=[rejected])

    result = service.payload_quality_prometheus_metrics(db, limit=10, site_crawler_id=41, min_payload_count=1)

    assert result["profile"] == "generated-site-crawler-payload-quality-prometheus-metrics-v1"
    assert result["source"] == "generated_site_crawler_payload_quality_runbook_profile"
    assert result["content_type"].startswith("text/plain")
    assert result["runbook_status"] == "critical"
    text = result["metrics_text"]
    assert "webarchiver_generated_site_crawler_payload_quality_runbook_status" in text
    assert 'status="critical"} 3' in text
    assert "webarchiver_generated_site_crawler_payload_quality_alert_count" in text
    assert "generated-site-crawler-payloads/crawler-41" not in text
    assert result["profile_policy"]["metrics_low_cardinality"] is True
    assert "minimal_prometheus_text_snapshot" in result["limitations"]
    assert "not_notification_delivery" in result["limitations"]


def test_payload_quality_prometheus_alert_rules_template_references_metrics_and_runbook() -> None:
    service = GeneratedSiteCrawlerService()

    result = service.payload_quality_prometheus_alert_rules()

    assert result["profile"] == "generated-site-crawler-payload-quality-prometheus-alert-rules-v1"
    assert result["source"] == "generated_site_crawler_payload_quality_prometheus_metrics"
    assert result["content_type"].startswith("application/yaml")
    text = result["rules_text"]
    assert "WebarchiverGeneratedSiteCrawlerPayloadQualityCritical" in text
    assert "webarchiver_generated_site_crawler_payload_quality_runbook_status" in text
    assert "webarchiver_generated_site_crawler_payload_quality_recommended_action_count" in text
    assert "GET /api/generated-scripts/site-crawlers/payload-quality-runbook-profile" in text
    assert "payload_storage_key" not in text
    assert result["profile_policy"]["reads_database"] is False
    assert result["profile_policy"]["sends_notifications"] is False
    assert "not_prometheus_rule_engine" in result["limitations"]
    assert "not_alertmanager_delivery" in result["limitations"]


def test_payload_quality_webhook_payload_profile_builds_low_cardinality_payload_without_delivery() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v1"},
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    rejected = GeneratedSiteCrawlerPayload(
        id=741,
        site_crawler_id=41,
        generated_run_id=33,
        script_id=12,
        idempotency_key="quality-webhook-rejected",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/secret.json",
        payload_digest="sha256:" + ("f" * 64),
        payload_size_bytes=180,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="rejected",
        decision_reason="payload_size_exceeds_policy",
        template_noise_ratio=0.5,
        schema_version="schema-v1",
        selector_version=None,
        storage_policy_json=crawler.storage_policy_json,
    )
    rejected.created_at = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=[rejected])

    result = service.payload_quality_webhook_payload_profile(
        db,
        limit=10,
        site_crawler_id=41,
        min_payload_count=1,
        min_status="warning",
    )

    assert result["profile"] == "generated-site-crawler-payload-quality-webhook-payload-v1"
    assert result["notification_mode"] == "payload_preview_only"
    assert result["delivery_recommended"] is True
    payload = result["payload"]
    assert payload["alert_status"] == "critical"
    assert payload["delivery_recommended"] is True
    assert payload["notification_delivery_performed"] is False
    assert payload["payload_storage_key_included"] is False
    assert payload["raw_url_included"] is False
    assert payload["recommended_actions"]
    dumped = json.dumps(result, sort_keys=True)
    assert "generated-site-crawler-payloads/crawler-41" not in dumped
    assert result["profile_policy"]["accepts_webhook_url"] is False
    assert result["profile_policy"]["sends_notifications"] is False
    assert "low_cardinality_notification_payload" in result["limitations"]
    assert "not_notification_delivery" in result["limitations"]


def _rejected_payload_quality_alert_fixture() -> tuple[GeneratedSiteCrawler, GeneratedSiteCrawlerPayload]:
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v1"},
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    rejected = GeneratedSiteCrawlerPayload(
        id=751,
        site_crawler_id=41,
        generated_run_id=34,
        script_id=12,
        idempotency_key="quality-notification-rejected",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/notify-secret.json",
        payload_digest="sha256:" + ("1" * 64),
        payload_size_bytes=180,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="rejected",
        decision_reason="payload_size_exceeds_policy",
        template_noise_ratio=0.5,
        schema_version="schema-v1",
        selector_version=None,
        storage_policy_json=crawler.storage_policy_json,
    )
    rejected.created_at = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    return crawler, rejected


def test_payload_selector_drift_repair_profile_flags_missing_fields_without_raw_values() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [
                {"name": "title", "selector": "h1.title"},
                {"name": "body", "selector": "article.body"},
            ],
        },
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    title_hash = hashlib.sha256(b"title").hexdigest()[:16]
    body_hash = hashlib.sha256(b"body").hexdigest()[:16]

    def field_evidence(*, body_present: bool) -> dict[str, object]:
        fields = [
            {
                "field_name": "title",
                "field_name_hash_prefix": title_hash,
                "present": True,
                "non_empty": True,
                "confidence_bucket": "high",
                "evidence_source_bucket": "schema_guided",
                "value_length_bucket": "lte_100",
                "value_digest_prefix": "a" * 16,
            },
            {
                "field_name": "body",
                "field_name_hash_prefix": body_hash,
                "present": body_present,
                "non_empty": body_present,
                "confidence_bucket": "high" if body_present else "low",
                "evidence_source_bucket": "schema_guided",
                "value_length_bucket": "lte_100" if body_present else "0",
                "value_digest_prefix": "b" * 16 if body_present else None,
            },
        ]
        return {
            "profile": "generated-site-crawler-field-evidence-minimized-v1",
            "field_count": 2,
            "fields": fields,
            "raw_field_values_returned": False,
            "raw_text_returned": False,
        }

    rows = []
    for index, body_present in enumerate((True, False, False)):
        row = GeneratedSiteCrawlerPayload(
            id=731 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"selector-drift-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/aa/{index}.json",
            payload_digest="sha256:" + (format(index + 1, "x") * 64)[:64],
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            template_noise_ratio=0.1,
            schema_version="schema-v2",
            selector_version="selector-v1",
            provenance_json={"field_evidence": field_evidence(body_present=body_present)},
            storage_policy_json=crawler.storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 10, index, tzinfo=UTC)
        rows.append(row)
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=rows)

    result = service.payload_selector_drift_repair_profile(
        db,
        limit=10,
        site_crawler_id=41,
        min_payload_count=3,
        field_missing_rate_threshold=0.5,
    )

    assert result["profile"] == "generated-site-crawler-payload-selector-drift-repair-profile-v1"
    assert result["drift_status"] == "selector_repair_review_recommended"
    assert result["sampled_payload_count"] == 3
    assert result["expected_field_count"] == 2
    assert result["quality_summary"]["payloads_with_field_evidence_count"] == 3
    assert result["repair_candidate_count"] == 1
    assert result["repair_candidates"][0]["field_name_hash_prefix"] == body_hash
    assert result["repair_candidates"][0]["missing_rate"] == 0.6667
    assert result["repair_candidates"][0]["updates_selector"] is False
    body_profile = {field["field_name"]: field for field in result["field_profiles"]}["body"]
    assert body_profile["missing_count"] == 2
    assert body_profile["repair_candidate"] is True
    assert "field_missing_rate_repair_candidates" in result["findings"]
    assert "payload_storage_key_not_returned" in result["limitations"]
    assert "not_selector_repair_controller" in result["limitations"]
    assert "Schema title" not in str(result)


def test_selector_repair_policy_profile_defines_automation_boundaries_without_raw_selectors() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article.body"}],
        },
    )
    body_hash = hashlib.sha256(b"body").hexdigest()[:16]
    rows = []
    for index, body_present in enumerate((True, False, False)):
        row = GeneratedSiteCrawlerPayload(
            id=781 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"selector-policy-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/aa/{index}.json",
            payload_digest="sha256:" + (format(index + 1, "x") * 64)[:64],
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            schema_version="schema-v2",
            selector_version="selector-v1",
            provenance_json={
                "field_evidence": {
                    "profile": "generated-site-crawler-field-evidence-minimized-v1",
                    "fields": [
                        {
                            "field_name": "body",
                            "field_name_hash_prefix": body_hash,
                            "present": body_present,
                            "non_empty": body_present,
                            "confidence_bucket": "high" if body_present else "low",
                            "value_length_bucket": "lte_100" if body_present else "0",
                        }
                    ],
                    "raw_field_values_returned": False,
                }
            },
            storage_policy_json=crawler.storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 10, index, tzinfo=UTC)
        rows.append(row)
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=rows)

    result = service.selector_repair_policy_profile(
        db,
        limit=10,
        site_crawler_id=41,
        min_payload_count=3,
        field_missing_rate_threshold=0.5,
    )

    assert result["profile"] == "generated-site-crawler-selector-repair-policy-profile-v1"
    assert result["drift_status"] == "selector_repair_review_recommended"
    assert result["current_policy_decision"]["decision"] == "repair_request_allowed_trial_required"
    assert result["current_policy_decision"]["repair_request_allowed"] is True
    assert result["automation_boundaries"]["automatic_selector_mutation_allowed"] is False
    assert result["automation_boundaries"]["candidate_trial_required_before_selector_update"] is True
    assert result["automation_boundaries"]["human_approval_required_before_selector_update_proposal"] is True
    recommended = {
        row["drift_condition"]: row for row in result["permission_matrix"]
    }["selector_repair_review_recommended"]
    assert recommended["may_enqueue_repair_request"] is True
    assert recommended["automatic_selector_update_allowed"] is False
    assert result["profile_policy"]["writes_selector_update"] is False
    assert "not_auto_selector_mutation" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert "article.body" not in dumped
    assert "generated-site-crawler-payloads/" not in dumped


def test_enqueue_selector_drift_repair_requests_writes_compact_repair_request_once() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article.body"}],
        },
        deployment_status="deployed",
    )
    body_hash = hashlib.sha256(b"body").hexdigest()[:16]

    rows = []
    for index in range(3):
        row = GeneratedSiteCrawlerPayload(
            id=741 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"selector-repair-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/aa/{index}.json",
            payload_digest="sha256:" + (format(index + 1, "x") * 64)[:64],
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            schema_version="schema-v2",
            selector_version="selector-v1",
            provenance_json={
                "field_evidence": {
                    "profile": "generated-site-crawler-field-evidence-minimized-v1",
                    "field_count": 1,
                    "fields": [
                        {
                            "field_name": "body",
                            "field_name_hash_prefix": body_hash,
                            "present": False,
                            "non_empty": False,
                            "confidence_bucket": "low",
                            "evidence_source_bucket": "schema_guided",
                            "value_length_bucket": "0",
                        }
                    ],
                    "raw_field_values_returned": False,
                    "raw_text_returned": False,
                }
            },
            storage_policy_json=crawler.storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 11, index, tzinfo=UTC)
        rows.append(row)
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=rows)

    first = service.enqueue_selector_drift_repair_requests(
        db,
        site_crawler_id=41,
        limit=10,
        min_payload_count=3,
        field_missing_rate_threshold=0.5,
        now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
    )
    second = service.enqueue_selector_drift_repair_requests(
        db,
        site_crawler_id=41,
        limit=10,
        min_payload_count=3,
        field_missing_rate_threshold=0.5,
        now=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
    )

    assert first["profile"] == "generated-site-crawler-selector-drift-repair-request-enqueue-v1"
    assert first["inserted_request_count"] == 1
    assert first["already_recorded_request_count"] == 0
    assert first["request_status_counts"] == {"inserted": 1}
    assert second["inserted_request_count"] == 0
    assert second["already_recorded_request_count"] == 1
    assert len(db.requests) == 1
    request = db.requests[0]
    assert request.automation_kind == "repair"
    assert request.automation_status == "selector_drift_repair_candidate"
    assert request.trigger == "generated_site_crawler_payload_selector_drift"
    assert request.request_status == "pending"
    assert request.request_json["profile"] == "generated-site-crawler-selector-drift-repair-request-v1"
    assert request.request_json["crawler"]["id"] == 41
    assert request.request_json["repair_candidate"]["field_name_hash_prefix"] == body_hash
    assert request.request_json["execution_policy"]["updates_selectors"] is False
    assert first["requests"][0]["run_key_returned"] is False
    assert first["requests"][0]["request_json_returned"] is False
    assert "selector_drift_repair_request_enqueue_only" in first["limitations"]
    assert all("payload_storage_key" not in request_profile for request_profile in first["requests"])
    assert "payload_storage_key" not in str(request.request_json)
    assert "article.body" not in str(first)


def test_process_claimed_selector_drift_repair_request_completes_plan_only_with_token_guard() -> None:
    service = GeneratedSiteCrawlerService()
    claim_token = "selector-drift-claim-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    request = GeneratedCrawlerAutomationRequest(
        id=751,
        run_key="generated-site-crawler-selector-drift-repair:crawler-41:run-30:schema-schema-v2:selector-selector-v1:field-x:selector-hash-y",
        script_id=12,
        latest_run_id=30,
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        deployment_status="deployed",
        trigger="generated_site_crawler_payload_selector_drift",
        request_status="claimed",
        requested_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        request_json={
            "profile": "generated-site-crawler-selector-drift-repair-request-v1",
            "crawler": {"id": 41, "script_id": 12, "latest_run_id": 30},
            "drift_evidence": {
                "source_profile": "generated-site-crawler-payload-selector-drift-repair-profile-v1",
                "drift_status": "selector_repair_review_recommended",
                "sampled_payload_count": 3,
                "expected_schema_version": "schema-v2",
                "expected_selector_version": "selector-v1",
                "findings": ["field_missing_rate_repair_candidates"],
            },
            "repair_candidate": {
                "candidate_type": "selector_repair_review",
                "field_name": "body",
                "field_name_hash_prefix": hashlib.sha256(b"body").hexdigest()[:16],
                "selector_hash_prefix": hashlib.sha256(b"article.body").hexdigest()[:16],
                "missing_rate": 1.0,
            },
        },
        claimed_by_worker="repair-worker-a",
        claimed_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC),
        claim_expires_at=datetime(2026, 5, 24, 12, 10, tzinfo=UTC),
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claim_count=1,
        claim_json={"worker_id": "repair-worker-a"},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_requests=[request],
    )

    result = service.process_claimed_selector_drift_repair_request(
        db,
        request_id=751,
        worker_id=" repair-worker-a ",
        claim_token=claim_token,
        now=datetime(2026, 5, 24, 12, 2, tzinfo=UTC),
    )

    assert db.committed is True
    assert request.request_status == "completed"
    assert request.completion_status == "completed"
    assert request.completion_json["profile"] == "generated-site-crawler-selector-drift-repair-request-completion-v1"
    assert request.completion_json["repair_plan"]["profile"] == "generated-site-crawler-selector-drift-repair-plan-v1"
    assert request.completion_json["execution_policy"]["llm_called"] is False
    assert request.completion_json["execution_policy"]["updates_selectors"] is False
    assert result["profile"] == "generated-site-crawler-selector-drift-repair-request-process-claimed-v1"
    assert result["process_result"] == "completed_plan_only"
    assert result["repair_plan"]["recommended_next_step"] == "run_generated_spec_repair_trial_before_selector_update"
    assert result["execution_policy"]["llm_called"] is False
    assert "not_selector_update" in result["limitations"]
    dumped = json.dumps(result)
    assert claim_token not in dumped
    assert "article.body" not in dumped
    assert result["request"]["request_json_returned"] is False


def test_process_claimed_selector_drift_repair_request_rejects_bad_token_without_completion() -> None:
    service = GeneratedSiteCrawlerService()
    claim_token = "selector-drift-claim-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    request = GeneratedCrawlerAutomationRequest(
        id=752,
        run_key="generated-site-crawler-selector-drift-repair:crawler-41:run-30:schema-schema-v2:selector-selector-v1:field-x:selector-hash-y",
        script_id=12,
        latest_run_id=30,
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        deployment_status="deployed",
        trigger="generated_site_crawler_payload_selector_drift",
        request_status="claimed",
        requested_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        request_json={},
        claimed_by_worker="repair-worker-a",
        claimed_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC),
        claim_expires_at=datetime(2026, 5, 24, 12, 10, tzinfo=UTC),
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claim_count=1,
        claim_json={"worker_id": "repair-worker-a"},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_requests=[request],
    )

    result = service.process_claimed_selector_drift_repair_request(
        db,
        request_id=752,
        worker_id="repair-worker-a",
        claim_token="wrong-token",
        now=datetime(2026, 5, 24, 12, 2, tzinfo=UTC),
    )

    assert db.committed is False
    assert request.request_status == "claimed"
    assert request.completion_json is None
    assert result["process_result"] == "claim_token_mismatch"
    assert result["repair_plan"] is None


def test_selector_drift_repair_trial_profile_replays_minimized_evidence_without_raw_values() -> None:
    service = GeneratedSiteCrawlerService()
    body_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"article.body").hexdigest()[:16]
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article.body"}],
        },
    )
    request = GeneratedCrawlerAutomationRequest(
        id=753,
        run_key="generated-site-crawler-selector-drift-repair:crawler-41:run-30:schema-schema-v2:selector-selector-v1:field-x:selector-hash-y",
        script_id=12,
        latest_run_id=30,
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        deployment_status="deployed",
        trigger="generated_site_crawler_payload_selector_drift",
        request_status="completed",
        requested_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        request_json={
            "profile": "generated-site-crawler-selector-drift-repair-request-v1",
            "crawler": {"id": 41, "script_id": 12, "latest_run_id": 30},
            "repair_candidate": {
                "candidate_type": "selector_repair_review",
                "field_name": "body",
                "field_name_hash_prefix": body_hash,
                "selector_hash_prefix": selector_hash,
                "missing_rate": 0.6667,
            },
        },
        completion_status="completed",
        completion_json={"profile": "generated-site-crawler-selector-drift-repair-request-completion-v1"},
    )

    def payload(index: int, *, present: bool) -> GeneratedSiteCrawlerPayload:
        row = GeneratedSiteCrawlerPayload(
            id=760 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            source_capture_kind="get",
            source_capture_id=9000 + index,
            idempotency_key=f"selector-trial-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/aa/{index}.json",
            payload_digest="sha256:" + (format(index + 1, "x") * 64)[:64],
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            schema_version="schema-v2",
            selector_version="selector-v1",
            provenance_json={
                "field_evidence": {
                    "profile": "generated-site-crawler-field-evidence-minimized-v1",
                    "fields": [
                        {
                            "field_name": "body",
                            "field_name_hash_prefix": body_hash,
                            "present": present,
                            "non_empty": present,
                            "confidence_bucket": "high" if present else "low",
                            "evidence_source_bucket": "schema_guided",
                            "value_length_bucket": "lte_100" if present else "0",
                            "value_digest_prefix": "c" * 16 if present else None,
                            "value": "raw body text must not leak",
                        }
                    ],
                }
            },
            storage_policy_json=crawler.storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 13, index, tzinfo=UTC)
        return row

    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=[payload(0, present=True), payload(1, present=False), payload(2, present=False)],
        existing_requests=[request],
    )

    result = service.selector_drift_repair_trial_profile(
        db,
        request_id=753,
        limit=10,
        min_selector_success_rate=0.8,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-repair-trial-profile-v1"
    assert result["trial_status"] == "selector_trial_failed"
    assert result["recommended_action"] == "run_generated_spec_selector_repair_trial_before_selector_update"
    assert result["trial_evidence"]["observed_payload_count"] == 3
    assert result["trial_evidence"]["non_empty_count"] == 1
    assert result["trial_evidence"]["missing_count"] == 2
    assert result["trial_evidence"]["selector_success_rate"] == 0.3333
    assert result["execution_policy"]["updates_selectors"] is False
    assert result["execution_policy"]["llm_called"] is False
    assert result["execution_policy"]["payload_body_read"] is False
    assert "minimized_field_evidence_only" in result["limitations"]
    dumped = json.dumps(result)
    assert "article.body" not in dumped
    assert "raw body text" not in dumped
    assert "payload_storage_key" not in dumped


def test_selector_drift_candidate_selector_trial_profile_reads_bounded_source_dom_without_leaking(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    source_key_a = "get-artifacts/aa/source-a.html"
    source_key_b = "get-artifacts/aa/source-b.html"
    storage.objects[source_key_a] = b"<html><body><div class='body'>Recovered article text</div></body></html>"
    storage.objects[source_key_b] = b"<html><body><main>Fallback body text</main></body></html>"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)

    body_hash = hashlib.sha256(b"body").hexdigest()[:16]
    old_selector_hash = hashlib.sha256(b"article.body").hexdigest()[:16]
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article.body"}],
        },
    )
    request = GeneratedCrawlerAutomationRequest(
        id=754,
        run_key="generated-site-crawler-selector-drift-repair:crawler-41:run-30:schema-schema-v2:selector-selector-v1:field-x:selector-hash-y",
        script_id=12,
        latest_run_id=30,
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        deployment_status="deployed",
        trigger="generated_site_crawler_payload_selector_drift",
        request_status="completed",
        requested_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        request_json={
            "profile": "generated-site-crawler-selector-drift-repair-request-v1",
            "crawler": {"id": 41, "script_id": 12, "latest_run_id": 30},
            "repair_candidate": {
                "candidate_type": "selector_repair_review",
                "field_name": "body",
                "field_name_hash_prefix": body_hash,
                "selector_hash_prefix": old_selector_hash,
                "missing_rate": 1.0,
            },
        },
    )

    def stored_payload(index: int, capture_id: int) -> GeneratedSiteCrawlerPayload:
        row = GeneratedSiteCrawlerPayload(
            id=770 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            source_capture_kind="get",
            source_capture_id=capture_id,
            idempotency_key=f"selector-candidate-trial-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/aa/{index}.json",
            payload_digest="sha256:" + (format(index + 1, "x") * 64)[:64],
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            schema_version="schema-v2",
            selector_version="selector-v1",
            provenance_json={"field_evidence": {"profile": "generated-site-crawler-field-evidence-minimized-v1", "fields": []}},
            storage_policy_json=crawler.storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 14, index, tzinfo=UTC)
        return row

    artifact_a = GetArtifact(
        id=9101,
        storage_path=source_key_a,
        content_hash=hashlib.sha256(storage.objects[source_key_a]).hexdigest(),
        size_bytes=len(storage.objects[source_key_a]),
        is_deleted=False,
    )
    artifact_b = GetArtifact(
        id=9102,
        storage_path=source_key_b,
        content_hash=hashlib.sha256(storage.objects[source_key_b]).hexdigest(),
        size_bytes=len(storage.objects[source_key_b]),
        is_deleted=False,
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=[stored_payload(0, 9101), stored_payload(1, 9102)],
        existing_requests=[request],
        get_artifacts=[artifact_a, artifact_b],
    )

    result = service.selector_drift_candidate_selector_trial_profile(
        db,
        request_id=754,
        limit=10,
        max_source_bytes=4096,
        max_candidate_selectors=8,
        min_candidate_success_rate=0.5,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-candidate-selector-trial-profile-v1"
    assert result["trial_status"] == "candidate_selector_trial_passed"
    assert result["trial_evidence"]["source_artifact_read_count"] == 2
    assert result["trial_evidence"]["source_bytes_read"] == len(storage.objects[source_key_a]) + len(storage.objects[source_key_b])
    assert result["best_candidate_profile"]["candidate_success_rate"] >= 0.5
    assert result["best_candidate_profile"]["raw_selector_returned"] is False
    assert result["execution_policy"]["source_capture_bytes_read"] is True
    assert result["execution_policy"]["updates_selectors"] is False
    assert result["execution_policy"]["llm_called"] is False
    assert "deterministic_candidate_selectors_only" in result["limitations"]
    dumped = json.dumps(result)
    assert "article.body" not in dumped
    assert ".body" not in dumped
    assert "Recovered article text" not in dumped
    assert "source-a.html" not in dumped


def test_record_selector_drift_candidate_selector_trials_returns_removed_ledger_evidence(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    source_key = "get-artifacts/aa/source-c.html"
    storage.objects[source_key] = b"<html><body><main>Useful body text</main></body></html>"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)

    body_hash = hashlib.sha256(b"body").hexdigest()[:16]
    old_selector_hash = hashlib.sha256(b"article.body").hexdigest()[:16]
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article.body"}],
        },
    )
    request = GeneratedCrawlerAutomationRequest(
        id=755,
        run_key="generated-site-crawler-selector-drift-repair:crawler-41:run-30:schema-schema-v2:selector-selector-v1:field-x:selector-hash-y",
        script_id=12,
        latest_run_id=30,
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        deployment_status="deployed",
        trigger="generated_site_crawler_payload_selector_drift",
        request_status="completed",
        requested_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        request_json={
            "profile": "generated-site-crawler-selector-drift-repair-request-v1",
            "crawler": {"id": 41, "script_id": 12, "latest_run_id": 30},
            "repair_candidate": {
                "candidate_type": "selector_repair_review",
                "field_name": "body",
                "field_name_hash_prefix": body_hash,
                "selector_hash_prefix": old_selector_hash,
                "missing_rate": 1.0,
            },
        },
    )
    payload = GeneratedSiteCrawlerPayload(
        id=780,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        source_capture_kind="get",
        source_capture_id=9103,
        idempotency_key="selector-candidate-ledger",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/ledger.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        schema_version="schema-v2",
        selector_version="selector-v1",
        storage_policy_json=crawler.storage_policy_json,
    )
    payload.created_at = datetime(2026, 5, 24, 14, 0, tzinfo=UTC)
    artifact = GetArtifact(
        id=9103,
        storage_path=source_key,
        content_hash=hashlib.sha256(storage.objects[source_key]).hexdigest(),
        size_bytes=len(storage.objects[source_key]),
        is_deleted=False,
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=[payload],
        existing_requests=[request],
        get_artifacts=[artifact],
    )

    result = service.record_selector_drift_candidate_selector_trials(
        db,
        request_id=755,
        limit=10,
        max_source_bytes=4096,
        max_candidate_selectors=8,
        min_candidate_success_rate=0.5,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-candidate-selector-trial-ledger-v1"
    assert result["source"] == "removed_generated_site_crawler_selector_repair_trial_ledger"
    assert result["ledger_status"] == "not_persisted_removed_ledger"
    assert result["ledger_table"] is None
    assert result["removed_table"] == "generated_site_crawler_selector_repair_trials"
    assert result["removed_ledger_table_query"] is False
    assert result["recorded_trial_count"] == 0
    assert result["already_recorded_trial_count"] == 0
    assert result["skipped_trial_count"] == 1
    assert result["trial_status"] == "candidate_selector_trial_passed"
    assert result["trial_status_counts"] == {"candidate_selector_trial_passed": 1}
    assert result["ledger_profiles"] == []
    assert result["trial_evidence"]["raw_selector_returned"] is False
    assert result["trial_evidence"]["raw_dom_returned"] is False
    assert db.committed is True
    assert result["ledger_policy"]["selector_update"] is False
    assert "generated_site_crawler_selector_repair_trial_ledger_removed" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert "article.body" not in dumped
    assert "Useful body text" not in dumped
    assert "source-c.html" not in dumped
    assert "payload_storage_key" not in dumped


def test_record_selector_drift_candidate_selector_trials_skips_removed_ledger_for_real_session(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    source_key = "get-artifacts/aa/source-real-session.html"
    storage.objects[source_key] = b"<html><body><main>Useful body text</main></body></html>"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)

    body_hash = hashlib.sha256(b"body").hexdigest()[:16]
    old_selector_hash = hashlib.sha256(b"article.body").hexdigest()[:16]
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_selector_repair_trial_sqlite_tables(connection)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        db.add(
            GeneratedSiteCrawler(
                id=41,
                crawler_key="generated-site-crawler:crawler-41",
                script_id=12,
                latest_run_id=30,
                status="active",
                deployment_status="deployed",
                schedule_status="active",
                review_status="approved",
                scope_json={},
                topic_objective_json={},
                schedule_json={},
                field_schema_json={
                    "schema_version": "schema-v2",
                    "selector_version": "selector-v1",
                    "fields": [{"name": "body", "selector": "article.body"}],
                },
                quality_slo_json={},
                storage_policy_json={},
            )
        )
        db.add(
            GeneratedCrawlerAutomationRequest(
                id=755,
                run_key="selector-drift-real-session",
                script_id=12,
                latest_run_id=30,
                automation_kind="repair",
                automation_status="selector_drift_repair_candidate",
                deployment_status="deployed",
                trigger="generated_site_crawler_payload_selector_drift",
                request_status="completed",
                request_json={
                    "profile": "generated-site-crawler-selector-drift-repair-request-v1",
                    "crawler": {"id": 41, "script_id": 12, "latest_run_id": 30},
                    "repair_candidate": {
                        "candidate_type": "selector_repair_review",
                        "field_name": "body",
                        "field_name_hash_prefix": body_hash,
                        "selector_hash_prefix": old_selector_hash,
                        "missing_rate": 1.0,
                    },
                },
            )
        )
        db.add(
            GeneratedSiteCrawlerPayload(
                site_crawler_id=41,
                generated_run_id=30,
                script_id=12,
                source_capture_kind="get",
                source_capture_id=9103,
                idempotency_key="selector-candidate-real-session",
                payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/real.json",
                payload_digest="sha256:" + ("a" * 64),
                payload_size_bytes=100,
                payload_content_type="application/json",
                payload_kind="ai_useful_payload",
                payload_role="primary",
                payload_storage_backend="artifact_storage",
                payload_hash_algorithm="sha256",
                storage_decision="stored",
                decision_reason="stored_single_primary_payload",
                schema_version="schema-v2",
                selector_version="selector-v1",
                storage_policy_json={},
            )
        )
        db.add(
            GetArtifact(
                id=9103,
                storage_path=source_key,
                content_hash=hashlib.sha256(storage.objects[source_key]).hexdigest(),
                size_bytes=len(storage.objects[source_key]),
                is_deleted=False,
            )
        )
        db.commit()

        result = service.record_selector_drift_candidate_selector_trials(
            db,
            request_id=755,
            limit=10,
            max_source_bytes=4096,
            max_candidate_selectors=8,
            min_candidate_success_rate=0.5,
        )

        assert result["ledger_status"] == "not_persisted_removed_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "generated_site_crawler_selector_repair_trials"
        assert result["removed_ledger_table_query"] is False
        assert result["recorded_trial_count"] == 0
        assert result["already_recorded_trial_count"] == 0
        assert result["skipped_trial_count"] == 1
        assert result["trial_status"] == "candidate_selector_trial_passed"
        assert result["trial_status_counts"] == {"candidate_selector_trial_passed": 1}
        assert result["ledger_profiles"] == []
        assert "generated_site_crawler_selector_repair_trial_ledger_removed" in result["limitations"]
        dumped = json.dumps(result, sort_keys=True)
        assert "article.body" not in dumped
        assert "Useful body text" not in dumped
        assert "source-real-session.html" not in dumped
    finally:
        db.close()
        engine.dispose()


def test_approve_selector_drift_candidate_selector_trial_returns_removed_ledger_evidence() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
    )

    result = service.approve_selector_drift_candidate_selector_trial(
        db,
        trial_id=901,
        decision="approve",
        reviewer_id="selector-reviewer@example.test",
        review_note="safe to propose selector update",
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-candidate-selector-trial-approval-v1"
    assert result["source"] == "removed_generated_site_crawler_selector_repair_trial_and_approval_ledgers"
    assert result["approval_status"] == "not_persisted_removed_ledger"
    assert result["selector_update_proposal_allowed"] is False
    assert result["recorded_approval_count"] == 0
    assert result["already_recorded_approval_count"] == 0
    assert result["approval_profile"] is None
    assert result["ledger_table"] is None
    assert result["removed_table"] == "generated_site_crawler_selector_repair_approvals"
    assert result["removed_source_table"] == "generated_site_crawler_selector_repair_trials"
    assert result["removed_ledger_table_query"] is False
    assert result["approval_policy"]["removed_ledger_table_query"] is False
    assert result["approval_policy"]["selector_update"] is False
    assert "generated_site_crawler_selector_repair_trial_ledger_removed" in result["limitations"]
    assert "generated_site_crawler_selector_repair_approval_ledger_removed" in result["limitations"]
    assert db.added == []
    dumped = json.dumps(result, sort_keys=True)
    assert "selector-reviewer@example.test" not in dumped
    assert "safe to propose" not in dumped


def test_selector_repair_approval_proposal_and_materialization_skip_removed_ledgers_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        approval = service.approve_selector_drift_candidate_selector_trial(
            db,
            trial_id=901,
            decision="approve",
            reviewer_id="selector-reviewer@example.test",
            review_note="safe to propose selector update",
        )

        assert approval["approval_status"] == "not_persisted_removed_ledger"
        assert approval["ledger_table"] is None
        assert approval["removed_table"] == "generated_site_crawler_selector_repair_approvals"
        assert approval["removed_source_table"] == "generated_site_crawler_selector_repair_trials"
        assert approval["removed_ledger_table_query"] is False
        assert approval["recorded_approval_count"] == 0
        assert approval["selector_update_proposal_allowed"] is False
        assert approval["approval_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_repair_approval_ledger_removed" in approval["limitations"]
        dumped_approval = json.dumps(approval, sort_keys=True)
        assert "selector-reviewer@example.test" not in dumped_approval
        assert "safe to propose" not in dumped_approval

        proposal = service.record_selector_drift_selector_update_proposal(db, approval_id=950)

        assert proposal["proposal_status"] == "not_persisted_removed_ledger"
        assert proposal["ledger_table"] is None
        assert proposal["removed_table"] == "generated_site_crawler_selector_update_proposals"
        assert proposal["removed_source_table"] == "generated_site_crawler_selector_repair_approvals"
        assert proposal["removed_ledger_table_query"] is False
        assert proposal["recorded_proposal_count"] == 0
        assert proposal["proposal_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_update_proposal_ledger_removed" in proposal["limitations"]

        materialization = service.record_selector_drift_selector_materialization_request(
            db,
            proposal_id=980,
            materialization_kind="manual_selector_materialization",
        )

        assert materialization["materialization_status"] == "not_persisted_removed_ledger"
        assert materialization["ledger_table"] is None
        assert materialization["removed_table"] == "generated_site_crawler_selector_materialization_requests"
        assert materialization["removed_source_table"] == "generated_site_crawler_selector_update_proposals"
        assert materialization["removed_ledger_table_query"] is False
        assert materialization["recorded_materialization_request_count"] == 0
        assert materialization["request_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_materialization_request_ledger_removed" in materialization["limitations"]

        plan = service.process_selector_drift_selector_materialization_request(db, materialization_request_id=990)

        assert plan["materialization_status"] == "skipped_removed_ledger"
        assert plan["ledger_table"] is None
        assert plan["removed_table"] == "generated_site_crawler_selector_materialization_requests"
        assert plan["removed_ledger_table_query"] is False
        assert plan["materialization_plan_recorded_count"] == 0
        assert plan["materialization_plan_skipped_count"] == 1
        assert plan["process_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_materialization_request_ledger_removed" in plan["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_record_selector_drift_selector_update_proposal_returns_removed_ledger_evidence() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
    )

    result = service.record_selector_drift_selector_update_proposal(db, approval_id=950)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-update-proposal-v1"
    assert result["source"] == "removed_generated_site_crawler_selector_repair_approval_and_update_proposal_ledgers"
    assert result["approval_status"] == "skipped_removed_ledger"
    assert result["proposal_status"] == "not_persisted_removed_ledger"
    assert result["recorded_proposal_count"] == 0
    assert result["already_recorded_proposal_count"] == 0
    assert result["proposal_profile"] is None
    assert result["ledger_table"] is None
    assert result["removed_table"] == "generated_site_crawler_selector_update_proposals"
    assert result["removed_source_table"] == "generated_site_crawler_selector_repair_approvals"
    assert result["removed_ledger_table_query"] is False
    assert result["proposal_policy"]["removed_ledger_table_query"] is False
    assert result["proposal_policy"]["selector_update_written"] is False
    assert "generated_site_crawler_selector_repair_approval_ledger_removed" in result["limitations"]
    assert "generated_site_crawler_selector_update_proposal_ledger_removed" in result["limitations"]
    assert db.added == []


def test_record_selector_drift_selector_materialization_request_returns_removed_ledger_evidence() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
    )

    result = service.record_selector_drift_selector_materialization_request(db, proposal_id=980)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-materialization-request-v1"
    assert result["source"] == "removed_generated_site_crawler_selector_update_proposal_and_materialization_request_ledgers"
    assert result["proposal_status"] == "skipped_removed_ledger"
    assert result["materialization_kind"] == "generated_spec_selector_materialization"
    assert result["materialization_status"] == "not_persisted_removed_ledger"
    assert result["recorded_materialization_request_count"] == 0
    assert result["already_recorded_materialization_request_count"] == 0
    assert result["materialization_request_profile"] is None
    assert result["ledger_table"] is None
    assert result["removed_table"] == "generated_site_crawler_selector_materialization_requests"
    assert result["removed_source_table"] == "generated_site_crawler_selector_update_proposals"
    assert result["removed_ledger_table_query"] is False
    assert result["request_policy"]["work_queue_enqueue_only"] is False
    assert result["request_policy"]["removed_ledger_table_query"] is False
    assert "generated_site_crawler_selector_update_proposal_ledger_removed" in result["limitations"]
    assert "generated_site_crawler_selector_materialization_request_ledger_removed" in result["limitations"]
    assert db.added == []


def test_process_selector_drift_selector_materialization_request_returns_removed_ledger_evidence() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
    )

    result = service.process_selector_drift_selector_materialization_request(db, materialization_request_id=990)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-materialization-plan-v1"
    assert result["source"] == "removed_generated_site_crawler_selector_materialization_request_ledger"
    assert result["previous_materialization_status"] is None
    assert result["materialization_status"] == "skipped_removed_ledger"
    assert result["materialization_plan_recorded_count"] == 0
    assert result["materialization_plan_skipped_count"] == 1
    assert result["materialization_plan"] is None
    assert result["materialization_request_profile"] is None
    assert result["ledger_table"] is None
    assert result["removed_table"] == "generated_site_crawler_selector_materialization_requests"
    assert result["removed_ledger_table_query"] is False
    assert result["process_policy"]["removed_ledger_table_query"] is False
    assert "generated_site_crawler_selector_materialization_request_ledger_removed" in result["limitations"]
    assert db.added == []


def test_materialize_selector_drift_deterministic_patch_artifact_returns_removed_ledger_evidence(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
    )

    result = service.materialize_selector_drift_deterministic_patch_artifact(
        db,
        materialization_request_id=990,
        limit=10,
        max_source_bytes=4096,
        max_candidate_selectors=8,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-materialization-patch-artifact-v1"
    assert result["source"] == "removed_generated_site_crawler_selector_materialization_request_and_patch_artifact_ledgers"
    assert result["materialization_status"] == "skipped_removed_ledger"
    assert result["materialization"] is None
    assert result["recorded_patch_artifact_count"] == 0
    assert result["already_recorded_patch_artifact_count"] == 0
    assert result["patch_artifact_profile"] is None
    assert result["ledger_table"] is None
    assert result["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
    assert result["removed_source_table"] == "generated_site_crawler_selector_materialization_requests"
    assert result["removed_ledger_table_query"] is False
    assert result["materialization_policy"]["patch_artifact_body_written"] is False
    assert result["materialization_policy"]["removed_ledger_table_query"] is False
    assert "generated_site_crawler_selector_materialization_request_ledger_removed" in result["limitations"]
    assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in result["limitations"]
    assert storage.put_calls == []
    assert db.added == []


def test_selector_patch_artifact_materialize_record_verify_apply_skip_removed_ledger_for_real_session(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        materialized = service.materialize_selector_drift_deterministic_patch_artifact(
            db,
            materialization_request_id=990,
            limit=10,
            max_source_bytes=4096,
            max_candidate_selectors=8,
        )

        assert materialized["materialization_status"] == "skipped_removed_ledger"
        assert materialized["ledger_table"] is None
        assert materialized["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert materialized["removed_source_table"] == "generated_site_crawler_selector_materialization_requests"
        assert materialized["removed_ledger_table_query"] is False
        assert materialized["recorded_patch_artifact_count"] == 0
        assert materialized["materialization_policy"]["patch_artifact_body_written"] is False
        assert materialized["materialization_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in materialized["limitations"]
        assert storage.put_calls == []

        recorded = service.record_selector_drift_selector_patch_artifact(
            db,
            materialization_request_id=990,
            patch_storage_key="selector-patches/crawler-41/request-990/patch.json",
            patch_digest="sha256:" + ("a" * 64),
            patch_size_bytes=512,
        )

        assert recorded["patch_status"] == "not_persisted_removed_ledger"
        assert recorded["ledger_table"] is None
        assert recorded["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert recorded["removed_source_table"] == "generated_site_crawler_selector_materialization_requests"
        assert recorded["removed_ledger_table_query"] is False
        assert recorded["recorded_patch_artifact_count"] == 0
        assert recorded["artifact_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in recorded["limitations"]
        assert "selector-patches/crawler-41/request-990/patch.json" not in json.dumps(recorded, sort_keys=True)

        verified = service.verify_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=994,
            max_patch_bytes=4096,
        )

        assert verified["verification_status"] == "skipped_removed_ledger"
        assert verified["ledger_table"] is None
        assert verified["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert verified["removed_ledger_table_query"] is False
        assert verified["verification_policy"]["patch_artifact_body_read"] is False
        assert verified["verification_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in verified["limitations"]

        applied = service.apply_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=996,
            max_patch_bytes=4096,
        )

        assert applied["application_status"] == "skipped_removed_ledger"
        assert applied["ledger_table"] is None
        assert applied["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert applied["removed_ledger_table_query"] is False
        assert applied["application_policy"]["crawler_field_schema_updated"] is False
        assert applied["application_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in applied["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_record_selector_drift_selector_patch_artifact_returns_removed_ledger_evidence() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
    )

    result = service.record_selector_drift_selector_patch_artifact(
        db,
        materialization_request_id=992,
        patch_storage_key="selector-patches/crawler-41/request-992/patch.json",
        patch_digest="sha256:" + ("a" * 64),
        patch_size_bytes=512,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-artifact-v1"
    assert result["source"] == "removed_generated_site_crawler_selector_materialization_request_and_patch_artifact_ledgers"
    assert result["materialization_request_status"] == "skipped_removed_ledger"
    assert result["patch_status"] == "not_persisted_removed_ledger"
    assert result["recorded_patch_artifact_count"] == 0
    assert result["already_recorded_patch_artifact_count"] == 0
    assert result["patch_artifact_profile"] is None
    assert result["ledger_table"] is None
    assert result["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
    assert result["removed_source_table"] == "generated_site_crawler_selector_materialization_requests"
    assert result["removed_ledger_table_query"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "selector-patches/crawler-41/request-992/patch.json" not in dumped
    assert result["artifact_policy"]["patch_storage_key_returned"] is False
    assert result["artifact_policy"]["removed_ledger_table_query"] is False
    assert "generated_site_crawler_selector_materialization_request_ledger_removed" in result["limitations"]
    assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in result["limitations"]
    assert db.added == []


def test_selector_patch_artifact_workflow_returns_removed_ledger_evidence_for_fake_session() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
    )

    verified = service.verify_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=994,
        max_patch_bytes=4096,
    )
    applied = service.apply_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=996,
        max_patch_bytes=4096,
    )
    schema_trial = service.post_apply_trial_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=998,
        max_patch_bytes=4096,
    )
    source_trial = service.post_apply_source_trial_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=999,
        limit=10,
        max_source_bytes=4096,
        max_patch_bytes=4096,
        min_success_rate=0.8,
    )
    live_trial = service.post_apply_live_payload_trial_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=1001,
        limit=10,
        max_source_bytes=4096,
        max_text_chars=2048,
        min_field_coverage_ratio=0.8,
    )
    promotion = service.review_selector_drift_selector_patch_promotion(
        db,
        patch_artifact_id=1004,
        decision="approve",
        reviewer_id="operator@example.test",
        review_note="ready",
    )
    rollback = service.rollback_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=1006,
        reviewer_id="operator@example.test",
        rollback_reason="quality regression",
    )

    assert verified["verification_status"] == "skipped_removed_ledger"
    assert verified["verification_policy"]["patch_artifact_body_read"] is False
    assert applied["application_status"] == "skipped_removed_ledger"
    assert applied["application_policy"]["crawler_field_schema_updated"] is False
    assert schema_trial["post_apply_trial_status"] == "skipped_removed_ledger"
    assert source_trial["post_apply_source_trial_status"] == "skipped_removed_ledger"
    assert live_trial["post_apply_live_trial_status"] == "skipped_removed_ledger"
    assert promotion["promotion_status"] == "not_persisted_removed_ledger"
    assert rollback["rollback_status"] == "skipped_removed_ledger"
    for result in (verified, applied, schema_trial, source_trial, live_trial, promotion, rollback):
        assert result["source"] == "removed_generated_site_crawler_selector_patch_artifact_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert result["removed_ledger_table_query"] is False
        assert result["patch_artifact_profile"] is None
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in result["limitations"]
    assert db.added == []
    assert db.committed is False


def test_selector_patch_profile_and_rollout_controllers_return_removed_ledger_for_fake_session() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
    )

    holdout = service.selector_patch_holdout_profile(
        db,
        crawler_id=41,
        limit=10,
        min_holdout_payload_count=3,
        max_rejected_payload_rate=0.2,
        generated_run_id=30,
    )
    auto_promotion = service.selector_patch_auto_promotion_controller(
        db,
        crawler_id=41,
        apply=True,
        limit=10,
        min_holdout_payload_count=3,
        max_rejected_payload_rate=0.2,
        generated_run_id=30,
    )
    registry = service.selector_patch_registry_promotion_controller(
        db,
        crawler_id=41,
        apply=True,
        patch_artifact_id=1007,
        limit=10,
    )
    script_activation = service.selector_patch_script_registry_activation_controller(
        db,
        crawler_id=41,
        apply=True,
        patch_artifact_id=1007,
        limit=10,
    )
    rollout = service.selector_patch_deployment_rollout_controller(
        db,
        crawler_id=41,
        apply=True,
        patch_artifact_id=1007,
        limit=10,
    )
    schedule_activation = service.selector_patch_schedule_activation_controller(
        db,
        crawler_id=41,
        apply=True,
        patch_artifact_id=1007,
        limit=10,
    )
    schedule_request = service.selector_patch_schedule_request_enqueue_controller(
        db,
        crawler_id=41,
        apply=True,
        patch_artifact_id=1007,
        limit=10,
        now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
    )
    health = service.selector_patch_health_rollback_controller(
        db,
        crawler_id=41,
        apply=True,
        limit=10,
        min_payload_count=3,
        generated_run_id=30,
    )

    assert holdout["holdout_status"] == "skipped_removed_ledger"
    assert holdout["patch_artifact_count"] == 0
    assert auto_promotion["controller_decision"] == "skipped_removed_ledger"
    assert auto_promotion["promoted_patch_artifact_count"] == 0
    assert registry["registry_updated_count"] == 0
    assert script_activation["script_registry_updated_count"] == 0
    assert rollout["deployment_updated_count"] == 0
    assert schedule_activation["schedule_updated_count"] == 0
    assert schedule_request["inserted_request_count"] == 0
    assert "selector_patch_artifact_ledger_removed" in schedule_request["blockers"]
    assert health["rollback_applied_count"] == 0
    for result in (
        holdout,
        auto_promotion,
        registry,
        script_activation,
        rollout,
        schedule_activation,
        schedule_request,
        health,
    ):
        assert result["source"] == "removed_generated_site_crawler_selector_patch_artifact_ledger"
        assert result["ledger_table"] is None
        assert result["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert result["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in result["limitations"]
    assert db.added == []
    assert db.committed is False


def test_payload_quality_alert_profile_reports_insufficient_evidence() -> None:
    service = GeneratedSiteCrawlerService()
    stored = GeneratedSiteCrawlerPayload(
        id=721,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="quality-alert-one",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/stored.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        storage_policy_json=_active_payload_crawler().storage_policy_json,
    )
    stored.created_at = datetime(2026, 5, 24, 9, 0, tzinfo=UTC)
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run(), existing_payloads=[stored])

    result = service.payload_quality_alert_profile(db, limit=10, site_crawler_id=41, min_payload_count=3)

    assert result["alert_status"] == "insufficient_evidence"
    assert result["alerts"] == [
        {
            "alert_name": "insufficient_payload_evidence",
            "severity": "info",
            "observed_value": 1,
            "threshold": 3,
            "recommended_action": "collect_more_payload_ledger_rows",
        }
    ]


def test_payload_quality_trend_profile_reports_insufficient_evidence_for_empty_sample() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run(), existing_payloads=[])

    result = service.payload_quality_trend_profile(db, limit=10, site_crawler_id=41)

    assert result["sampled_payload_count"] == 0
    assert result["quality_trend"]["status"] == "insufficient_payload_evidence"
    assert result["quality_trend"]["payload_count"] == 0
    assert result["run_profiles"] == []
    assert result["day_profiles"] == []
