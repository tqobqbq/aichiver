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
    GeneratedSiteCrawlerPayloadQualityAlertNotification,
    GeneratedSiteCrawlerPayloadExtractionWorkItem,
    GeneratedSiteCrawlerPayloadExtractionWorkerLease,
    GeneratedSiteCrawlerPayload,
    GeneratedSiteCrawlerPayloadLshBand,
    GeneratedSiteCrawlerPayloadSimilarityVerification,
    GeneratedSiteCrawlerSelectorMaterializationRequest,
    GeneratedSiteCrawlerSelectorPatchArtifact,
    GeneratedSiteCrawlerSelectorRepairApproval,
    GeneratedSiteCrawlerSelectorRepairTrial,
    GeneratedSiteCrawlerSelectorUpdateProposal,
    PostArtifact,
)
from webarchiver.db.enums import ScriptStatus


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
        existing_lsh_bands: list[GeneratedSiteCrawlerPayloadLshBand] | None = None,
        existing_similarity_verifications: list[GeneratedSiteCrawlerPayloadSimilarityVerification] | None = None,
        existing_selector_repair_approvals: list[GeneratedSiteCrawlerSelectorRepairApproval] | None = None,
        existing_selector_repair_trials: list[GeneratedSiteCrawlerSelectorRepairTrial] | None = None,
        existing_selector_update_proposals: list[GeneratedSiteCrawlerSelectorUpdateProposal] | None = None,
        existing_selector_materialization_requests: list[GeneratedSiteCrawlerSelectorMaterializationRequest] | None = None,
        existing_selector_patch_artifacts: list[GeneratedSiteCrawlerSelectorPatchArtifact] | None = None,
        existing_payload_quality_alert_notifications: list[
            GeneratedSiteCrawlerPayloadQualityAlertNotification
        ] | None = None,
        existing_requests: list[GeneratedCrawlerAutomationRequest] | None = None,
        get_artifacts: list[GetArtifact] | None = None,
        post_artifacts: list[PostArtifact] | None = None,
        script: CrawlerScript | None = None,
    ) -> None:
        self.crawler = crawler
        self.run = run
        self.script = script or CrawlerScript(id=getattr(crawler, "script_id", 12), script_path="/tmp/generated.py")
        self.payloads = existing_payloads or []
        self.lsh_bands = existing_lsh_bands or []
        self.similarity_verifications = existing_similarity_verifications or []
        self.selector_repair_approvals = existing_selector_repair_approvals or []
        self.selector_repair_trials = existing_selector_repair_trials or []
        self.selector_update_proposals = existing_selector_update_proposals or []
        self.selector_materialization_requests = existing_selector_materialization_requests or []
        self.selector_patch_artifacts = existing_selector_patch_artifacts or []
        self.payload_quality_alert_notifications = existing_payload_quality_alert_notifications or []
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
        if model is GeneratedSiteCrawlerPayloadLshBand:
            return _PayloadQuery(self.lsh_bands)
        if model is GeneratedSiteCrawlerPayloadSimilarityVerification:
            return _PayloadQuery(self.similarity_verifications)
        if model is GeneratedSiteCrawlerSelectorRepairApproval:
            return _PayloadQuery(self.selector_repair_approvals)
        if model is GeneratedSiteCrawlerSelectorRepairTrial:
            return _PayloadQuery(self.selector_repair_trials)
        if model is GeneratedSiteCrawlerSelectorUpdateProposal:
            return _PayloadQuery(self.selector_update_proposals)
        if model is GeneratedSiteCrawlerSelectorMaterializationRequest:
            return _PayloadQuery(self.selector_materialization_requests)
        if model is GeneratedSiteCrawlerSelectorPatchArtifact:
            return _PayloadQuery(self.selector_patch_artifacts)
        if model is GeneratedSiteCrawlerPayloadQualityAlertNotification:
            return _PayloadQuery(self.payload_quality_alert_notifications)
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
        if isinstance(row, GeneratedSiteCrawlerPayloadLshBand):
            self.lsh_bands.append(row)
        elif isinstance(row, GeneratedSiteCrawlerPayloadSimilarityVerification):
            self.similarity_verifications.append(row)
        elif isinstance(row, GeneratedSiteCrawlerSelectorRepairApproval):
            self.selector_repair_approvals.append(row)
        elif isinstance(row, GeneratedSiteCrawlerSelectorRepairTrial):
            self.selector_repair_trials.append(row)
        elif isinstance(row, GeneratedSiteCrawlerSelectorUpdateProposal):
            self.selector_update_proposals.append(row)
        elif isinstance(row, GeneratedSiteCrawlerSelectorMaterializationRequest):
            self.selector_materialization_requests.append(row)
        elif isinstance(row, GeneratedSiteCrawlerSelectorPatchArtifact):
            self.selector_patch_artifacts.append(row)
        elif isinstance(row, GeneratedSiteCrawlerPayloadQualityAlertNotification):
            self.payload_quality_alert_notifications.append(row)
        elif isinstance(row, GeneratedCrawlerAutomationRequest):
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
        if model is GeneratedSiteCrawlerPayloadLshBand:
            return _PayloadQuery([])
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


def test_record_useful_payload_writes_minhash_lsh_bands_when_enabled(monkeypatch) -> None:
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

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=b"useful alpha beta gamma delta epsilon zeta eta theta text",
        content_type="text/plain",
        idempotency_key="minhash-payload",
    )

    payload_rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerPayload)]
    band_rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerPayloadLshBand)]
    assert len(payload_rows) == 1
    assert len(band_rows) == 4
    payload_row = payload_rows[0]
    assert result["storage_decision"] == "stored"
    assert result["lsh_band_count"] == 4
    assert result["storage_contract"]["minhash_lsh_index_enabled"] is True
    assert result["storage_contract"]["minhash_permutation_count"] == 16
    assert result["storage_contract"]["lsh_band_count"] == 4
    assert all(row.payload_id == payload_row.id for row in band_rows)
    assert all(row.site_crawler_id == 41 for row in band_rows)
    assert all(row.generated_run_id == 30 for row in band_rows)
    assert all(row.content_signature == payload_row.content_signature for row in band_rows)
    assert [row.band_index for row in band_rows] == [0, 1, 2, 3]
    assert all(row.minhash_permutation_count == 16 for row in band_rows)
    assert all(row.lsh_band_count == 4 for row in band_rows)
    assert all(row.band_json["algorithm"] == "minhash-lsh-token-shingle-v1" for row in band_rows)
    assert all(row.band_json["raw_payload_stored"] is False for row in band_rows)
    assert "minhash_lsh_index_writer_only" in result["limitations"]


def test_record_useful_payload_skips_verified_similar_payload_when_policy_enabled(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    existing_payload = b'{"title":"alpha","body":"shared useful topic text with enough tokens for shingles"}'
    storage.objects = {
        "generated-site-crawler-payloads/crawler-41/aa/existing.json": existing_payload,
    }
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    policy = {
        **_active_payload_crawler().storage_policy_json,
        "minhash_lsh_index_enabled": True,
        "similarity_storage_skip_enabled": True,
        "similarity_storage_skip_min_score": 0.9,
        "similarity_storage_skip_candidate_limit": 10,
    }
    crawler = _active_payload_crawler(storage_policy_json=policy)
    existing = GeneratedSiteCrawlerPayload(
        id=701,
        site_crawler_id=41,
        generated_run_id=29,
        script_id=12,
        idempotency_key="existing",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/existing.json",
        payload_digest="sha256:" + hashlib.sha256(existing_payload).hexdigest(),
        payload_size_bytes=len(existing_payload),
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        storage_policy_json=policy,
    )
    lsh_rows = [
        GeneratedSiteCrawlerPayloadLshBand(
            id=801 + index,
            payload_id=701,
            site_crawler_id=41,
            generated_run_id=29,
            content_signature="sha256:" + ("a" * 64),
            band_index=band_index,
            band_hash=band_hash,
            shingle_count=10,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig701",
            band_json={"band_hash_prefix": band_hash[:16]},
        )
        for index, (band_index, band_hash) in enumerate(
            generated_site_crawlers_module._payload_lsh_band_hashes(
                payload_bytes=existing_payload,
                content_type="application/json",
                permutation_count=32,
                band_count=8,
            )
        )
    ]
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=[existing],
        existing_lsh_bands=lsh_rows,
    )

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=existing_payload,
        content_type="application/json",
        source_capture_kind="get",
        source_capture_id=100,
    )

    row = db.added[0]
    assert row.storage_decision == "skipped"
    assert row.decision_reason == "verified_similarity_match"
    assert row.near_duplicate_decision == "skipped_verified_similarity"
    assert row.duplicate_of_payload_id == 701
    assert row.payload_storage_key is None
    assert storage.put_calls == []
    assert row.provenance_json["similarity_storage_gate"]["similarity_score"] == 1.0
    assert row.storage_policy_json["similarity_storage_skip_enabled"] is True
    assert result["storage_decision"] == "skipped"
    assert result["payload_storage_key"] is None
    assert result["storage_contract"]["similarity_storage_skip_enabled"] is True


def test_record_useful_payload_skips_cross_crawler_similar_payload_when_policy_enabled(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    existing_payload = b'{"title":"alpha","body":"shared useful topic text with enough tokens for shingles"}'
    storage.objects = {
        "generated-site-crawler-payloads/crawler-99/aa/existing.json": existing_payload,
    }
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    policy = {
        **_active_payload_crawler().storage_policy_json,
        "minhash_lsh_index_enabled": True,
        "similarity_storage_skip_enabled": True,
        "cross_crawler_similarity_storage_skip_enabled": True,
        "similarity_storage_skip_min_score": 0.9,
        "similarity_storage_skip_candidate_limit": 10,
    }
    crawler = _active_payload_crawler(storage_policy_json=policy)
    existing = GeneratedSiteCrawlerPayload(
        id=701,
        site_crawler_id=99,
        generated_run_id=29,
        script_id=12,
        idempotency_key="existing-cross-crawler",
        payload_storage_key="generated-site-crawler-payloads/crawler-99/aa/existing.json",
        payload_digest="sha256:" + hashlib.sha256(existing_payload).hexdigest(),
        payload_size_bytes=len(existing_payload),
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        storage_policy_json=policy,
    )
    lsh_rows = [
        GeneratedSiteCrawlerPayloadLshBand(
            id=801 + index,
            payload_id=701,
            site_crawler_id=99,
            generated_run_id=29,
            content_signature="sha256:" + ("a" * 64),
            band_index=band_index,
            band_hash=band_hash,
            shingle_count=10,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig701",
            band_json={"band_hash_prefix": band_hash[:16]},
        )
        for index, (band_index, band_hash) in enumerate(
            generated_site_crawlers_module._payload_lsh_band_hashes(
                payload_bytes=existing_payload,
                content_type="application/json",
                permutation_count=32,
                band_count=8,
            )
        )
    ]
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=[existing],
        existing_lsh_bands=lsh_rows,
    )

    result = service.record_useful_payload(
        db,
        crawler_id=41,
        generated_run_id=30,
        payload=existing_payload,
        content_type="application/json",
        source_capture_kind="get",
        source_capture_id=100,
    )

    row = db.added[0]
    evidence = row.provenance_json["similarity_storage_gate"]
    assert row.storage_decision == "skipped"
    assert row.decision_reason == "cross_crawler_similarity_match"
    assert row.near_duplicate_decision == "skipped_cross_crawler_similarity"
    assert row.duplicate_of_payload_id == 701
    assert row.payload_storage_key is None
    assert storage.put_calls == []
    assert evidence["candidate_scope"] == "cross_crawler"
    assert evidence["duplicate_site_crawler_id"] == 99
    assert evidence["cross_crawler_similarity_storage_skip_enabled"] is True
    assert result["storage_decision"] == "skipped"
    assert result["storage_contract"]["cross_crawler_similarity_storage_skip_enabled"] is True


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


def test_payload_lsh_candidate_profile_summarizes_band_collisions_without_payload_body() -> None:
    service = GeneratedSiteCrawlerService()
    rows = [
        GeneratedSiteCrawlerPayloadLshBand(
            id=801,
            payload_id=701,
            site_crawler_id=41,
            generated_run_id=30,
            content_signature="sha256:" + ("a" * 64),
            band_index=2,
            band_hash="b" * 64,
            shingle_count=12,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig701",
            band_json={"band_hash_prefix": "b" * 16},
        ),
        GeneratedSiteCrawlerPayloadLshBand(
            id=802,
            payload_id=702,
            site_crawler_id=41,
            generated_run_id=31,
            content_signature="sha256:" + ("c" * 64),
            band_index=2,
            band_hash="b" * 64,
            shingle_count=13,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig702",
            band_json={"band_hash_prefix": "b" * 16},
        ),
        GeneratedSiteCrawlerPayloadLshBand(
            id=803,
            payload_id=703,
            site_crawler_id=42,
            generated_run_id=32,
            content_signature="sha256:" + ("d" * 64),
            band_index=2,
            band_hash="b" * 64,
            shingle_count=40,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig703",
            band_json={"band_hash_prefix": "b" * 16},
        ),
        GeneratedSiteCrawlerPayloadLshBand(
            id=804,
            payload_id=704,
            site_crawler_id=41,
            generated_run_id=30,
            content_signature="sha256:" + ("e" * 64),
            band_index=3,
            band_hash="f" * 64,
            shingle_count=12,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig704",
            band_json={"band_hash_prefix": "f" * 16},
        ),
    ]
    for index, row in enumerate(rows):
        row.created_at = datetime(2026, 5, 23, 13, index, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_lsh_bands=rows,
    )

    result = service.payload_lsh_candidate_profile(db, limit=10, site_crawler_id=41)

    assert result["profile"] == "generated-site-crawler-payload-lsh-candidate-profile-v1"
    assert result["sampled_band_count"] == 3
    assert result["band_truncated"] is False
    assert result["candidate_band_lookup_count"] == 2
    assert result["candidate_band_lookup_limit"] == 10
    assert result["candidate_band_lookup_truncated_count"] == 0
    assert result["candidate_pair_count"] == 3
    assert result["same_crawler_candidate_pair_count"] == 1
    assert result["cross_crawler_candidate_pair_count"] == 2
    assert result["multi_band_candidate_pair_count"] == 0
    assert result["candidate_strength_counts"] == {"single_band": 3}
    assert result["band_collision_counts"] == {"2:" + ("b" * 16): 4}
    assert result["profile_policy"]["candidate_generation_only"] is True
    assert "not_similarity_verification" in result["limitations"]
    assert "not_storage_skip_decision" in result["limitations"]
    assert all("payload_storage_key" not in profile for profile in result["candidate_profiles"])
    assert result["candidate_profiles"][0]["band_hash_prefix"] == "b" * 16
    assert result["candidate_profiles"][0]["shared_lsh_band_count"] == 1
    assert result["candidate_profiles"][0]["lsh_band_overlap_ratio"] == 0.125
    assert result["candidate_profiles"][0]["lsh_band_overlap_ratio_bucket"] == "lte_0_25"
    assert result["candidate_profiles"][0]["candidate_strength_bucket"] == "single_band"
    assert result["candidate_profiles"][0]["candidate_review_status"] == "weak_single_band_collision"
    assert result["candidate_profiles"][0]["candidate_generation_only"] is True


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


def test_payload_lsh_candidate_profile_counts_multi_band_candidate_strength() -> None:
    service = GeneratedSiteCrawlerService()
    rows = [
        GeneratedSiteCrawlerPayloadLshBand(
            id=801,
            payload_id=701,
            site_crawler_id=41,
            generated_run_id=30,
            content_signature="sha256:" + ("a" * 64),
            band_index=1,
            band_hash="b" * 64,
            shingle_count=12,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig701",
            band_json={"band_hash_prefix": "b" * 16},
        ),
        GeneratedSiteCrawlerPayloadLshBand(
            id=802,
            payload_id=702,
            site_crawler_id=41,
            generated_run_id=31,
            content_signature="sha256:" + ("c" * 64),
            band_index=1,
            band_hash="b" * 64,
            shingle_count=14,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig702",
            band_json={"band_hash_prefix": "b" * 16},
        ),
        GeneratedSiteCrawlerPayloadLshBand(
            id=803,
            payload_id=701,
            site_crawler_id=41,
            generated_run_id=30,
            content_signature="sha256:" + ("a" * 64),
            band_index=2,
            band_hash="d" * 64,
            shingle_count=12,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig701",
            band_json={"band_hash_prefix": "d" * 16},
        ),
        GeneratedSiteCrawlerPayloadLshBand(
            id=804,
            payload_id=702,
            site_crawler_id=41,
            generated_run_id=31,
            content_signature="sha256:" + ("c" * 64),
            band_index=2,
            band_hash="d" * 64,
            shingle_count=14,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig702",
            band_json={"band_hash_prefix": "d" * 16},
        ),
    ]
    for index, row in enumerate(rows):
        row.created_at = datetime(2026, 5, 23, 13, index, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_lsh_bands=rows,
    )

    result = service.payload_lsh_candidate_profile(db, limit=10, site_crawler_id=41)

    assert result["candidate_pair_count"] == 1
    assert result["multi_band_candidate_pair_count"] == 1
    assert result["candidate_strength_counts"] == {"multi_band_lte_3": 1}
    assert result["candidate_profiles"][0]["shared_lsh_band_count"] == 2
    assert result["candidate_profiles"][0]["lsh_band_overlap_ratio"] == 0.25
    assert result["candidate_profiles"][0]["lsh_band_overlap_ratio_bucket"] == "lte_0_25"
    assert result["candidate_profiles"][0]["candidate_strength_bucket"] == "multi_band_lte_3"
    assert result["candidate_profiles"][0]["candidate_review_status"] == "multi_band_collision_review_candidate"
    assert "band_collision_strength_only" in result["limitations"]
    assert "lsh_band_overlap_evidence_only" in result["limitations"]
    assert "not_payload_level_similarity_verification" in result["limitations"]


def test_payload_lsh_candidate_profile_reports_bounded_bucket_lookup_truncation() -> None:
    service = GeneratedSiteCrawlerService()
    rows = [
        GeneratedSiteCrawlerPayloadLshBand(
            id=801 + index,
            payload_id=701 + index,
            site_crawler_id=41,
            generated_run_id=30,
            content_signature="sha256:" + (hex(index + 10)[2:] * 64)[:64],
            band_index=4,
            band_hash="d" * 64,
            shingle_count=10 + index,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix=f"sig{index}",
            band_json={"band_hash_prefix": "d" * 16},
        )
        for index in range(4)
    ]
    for index, row in enumerate(rows):
        row.created_at = datetime(2026, 5, 23, 14, index, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_lsh_bands=rows,
    )

    result = service.payload_lsh_candidate_profile(db, limit=2, site_crawler_id=41)

    assert result["sampled_band_count"] == 2
    assert result["band_truncated"] is True
    assert result["candidate_band_lookup_count"] == 1
    assert result["candidate_band_lookup_limit"] == 2
    assert result["candidate_band_lookup_truncated_count"] == 1
    assert result["candidate_pair_count"] == 1
    assert result["candidate_profiles"][0]["candidate_review_status"] == (
        "candidate_bucket_truncated_review_required"
    )
    assert "bounded_lsh_band_key_bucket_lookups_only" in result["limitations"]


def test_payload_lsh_similarity_verification_profile_reads_bounded_payloads_without_returning_bodies(
    monkeypatch,
) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    storage.objects = {
        "generated-site-crawler-payloads/crawler-41/aa/701.json": (
            b'{"title":"alpha","body":"shared useful topic text with enough tokens for shingles"}'
        ),
        "generated-site-crawler-payloads/crawler-41/aa/702.json": (
            b'{"title":"alpha","body":"shared useful topic text with enough tokens for shingles plus delta"}'
        ),
    }
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    payload_rows = [
        GeneratedSiteCrawlerPayload(
            id=701,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key="payload-701",
            payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/701.json",
            payload_digest="sha256:" + hashlib.sha256(storage.objects["generated-site-crawler-payloads/crawler-41/aa/701.json"]).hexdigest(),
            payload_size_bytes=len(storage.objects["generated-site-crawler-payloads/crawler-41/aa/701.json"]),
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        ),
        GeneratedSiteCrawlerPayload(
            id=702,
            site_crawler_id=41,
            generated_run_id=31,
            script_id=12,
            idempotency_key="payload-702",
            payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/702.json",
            payload_digest="sha256:" + hashlib.sha256(storage.objects["generated-site-crawler-payloads/crawler-41/aa/702.json"]).hexdigest(),
            payload_size_bytes=len(storage.objects["generated-site-crawler-payloads/crawler-41/aa/702.json"]),
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        ),
    ]
    lsh_rows = [
        GeneratedSiteCrawlerPayloadLshBand(
            id=801,
            payload_id=701,
            site_crawler_id=41,
            generated_run_id=30,
            content_signature="sha256:" + ("a" * 64),
            band_index=1,
            band_hash="b" * 64,
            shingle_count=10,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig701",
            band_json={"band_hash_prefix": "b" * 16},
        ),
        GeneratedSiteCrawlerPayloadLshBand(
            id=802,
            payload_id=702,
            site_crawler_id=41,
            generated_run_id=31,
            content_signature="sha256:" + ("c" * 64),
            band_index=1,
            band_hash="b" * 64,
            shingle_count=10,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix="sig702",
            band_json={"band_hash_prefix": "b" * 16},
        ),
    ]
    for index, row in enumerate(lsh_rows):
        row.created_at = datetime(2026, 5, 23, 15, index, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payloads=payload_rows,
        existing_lsh_bands=lsh_rows,
    )

    result = service.payload_lsh_similarity_verification_profile(db, limit=10, site_crawler_id=41)

    assert result["profile"] == "generated-site-crawler-payload-lsh-similarity-verification-profile-v1"
    assert result["verified_candidate_pair_count"] == 1
    assert result["payload_read_count"] == 2
    assert result["payload_read_bytes"] == sum(len(value) for value in storage.objects.values())
    assert result["verification_status_counts"] == {"verified_possible_similarity": 1}
    assert result["similarity_bucket_counts"] == {"gte_0_50": 1}
    profile = result["candidate_profiles"][0]
    assert profile["similarity_score"] >= 0.5
    assert profile["payload_storage_key_returned"] is False
    assert profile["payload_body_returned"] is False
    assert "payload_storage_key" not in profile
    assert "payload_body" not in profile
    assert result["profile_policy"]["reads_payload_body"] is True
    assert result["profile_policy"]["storage_skip_decision"] is False
    assert "normalized_shingle_jaccard_only" in result["limitations"]
    assert "not_storage_skip_decision" in result["limitations"]


def test_payload_lsh_similarity_verification_profile_skips_large_payload_without_reading(
    monkeypatch,
) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    payload_rows = [
        GeneratedSiteCrawlerPayload(
            id=701,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key="payload-701",
            payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/701.json",
            payload_digest="sha256:" + ("a" * 64),
            payload_size_bytes=999,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        ),
        GeneratedSiteCrawlerPayload(
            id=702,
            site_crawler_id=41,
            generated_run_id=31,
            script_id=12,
            idempotency_key="payload-702",
            payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/702.json",
            payload_digest="sha256:" + ("b" * 64),
            payload_size_bytes=80,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        ),
    ]
    lsh_rows = [
        GeneratedSiteCrawlerPayloadLshBand(
            id=801 + index,
            payload_id=701 + index,
            site_crawler_id=41,
            generated_run_id=30 + index,
            content_signature="sha256:" + ("a" * 64),
            band_index=1,
            band_hash="b" * 64,
            shingle_count=10,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix=f"sig{index}",
            band_json={"band_hash_prefix": "b" * 16},
        )
        for index in range(2)
    ]
    for index, row in enumerate(lsh_rows):
        row.created_at = datetime(2026, 5, 23, 16, index, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payloads=payload_rows,
        existing_lsh_bands=lsh_rows,
    )

    result = service.payload_lsh_similarity_verification_profile(
        db,
        limit=10,
        site_crawler_id=41,
        max_payload_bytes=128,
    )

    assert result["verified_candidate_pair_count"] == 1
    assert result["payload_read_count"] == 0
    assert result["verification_status_counts"] == {"payload_too_large": 1}
    assert result["candidate_profiles"][0]["similarity_score"] is None


def test_record_payload_lsh_similarity_verifications_writes_compact_ledger(
    monkeypatch,
) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    storage.objects = {
        "generated-site-crawler-payloads/crawler-41/aa/701.json": (
            b'{"title":"alpha","body":"shared useful topic text with enough tokens for shingles"}'
        ),
        "generated-site-crawler-payloads/crawler-41/aa/702.json": (
            b'{"title":"alpha","body":"shared useful topic text with enough tokens for shingles plus delta"}'
        ),
    }
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    payload_rows = [
        GeneratedSiteCrawlerPayload(
            id=701,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key="payload-701",
            payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/701.json",
            payload_digest="sha256:" + hashlib.sha256(storage.objects["generated-site-crawler-payloads/crawler-41/aa/701.json"]).hexdigest(),
            payload_size_bytes=len(storage.objects["generated-site-crawler-payloads/crawler-41/aa/701.json"]),
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        ),
        GeneratedSiteCrawlerPayload(
            id=702,
            site_crawler_id=41,
            generated_run_id=31,
            script_id=12,
            idempotency_key="payload-702",
            payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/702.json",
            payload_digest="sha256:" + hashlib.sha256(storage.objects["generated-site-crawler-payloads/crawler-41/aa/702.json"]).hexdigest(),
            payload_size_bytes=len(storage.objects["generated-site-crawler-payloads/crawler-41/aa/702.json"]),
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        ),
    ]
    lsh_rows = [
        GeneratedSiteCrawlerPayloadLshBand(
            id=801 + index,
            payload_id=701 + index,
            site_crawler_id=41,
            generated_run_id=30 + index,
            content_signature="sha256:" + ("a" * 64),
            band_index=1,
            band_hash="b" * 64,
            shingle_count=10,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix=f"sig{index}",
            band_json={"band_hash_prefix": "b" * 16},
        )
        for index in range(2)
    ]
    for index, row in enumerate(lsh_rows):
        row.created_at = datetime(2026, 5, 23, 17, index, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payloads=payload_rows,
        existing_lsh_bands=lsh_rows,
    )

    result = service.record_payload_lsh_similarity_verifications(db, limit=10, site_crawler_id=41)

    assert result["profile"] == "generated-site-crawler-payload-lsh-similarity-verification-ledger-v1"
    assert result["recorded_verification_count"] == 1
    assert result["already_recorded_verification_count"] == 0
    assert db.committed is True
    ledger_rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerPayloadSimilarityVerification)]
    assert len(ledger_rows) == 1
    row = ledger_rows[0]
    assert row.payload_id == 701
    assert row.candidate_payload_id == 702
    assert row.verification_status == "verified_possible_similarity"
    assert row.similarity_bucket == "gte_0_50"
    assert row.evidence_json["payload_storage_key_returned"] is False
    assert row.evidence_json["payload_body_returned"] is False
    assert result["ledger_policy"]["storage_skip_decision"] is False
    assert "not_storage_skip_decision" in result["limitations"]


def test_record_payload_lsh_similarity_verifications_is_idempotent(
    monkeypatch,
) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    storage.objects = {
        "generated-site-crawler-payloads/crawler-41/aa/701.json": b"alpha beta gamma delta epsilon",
        "generated-site-crawler-payloads/crawler-41/aa/702.json": b"alpha beta gamma delta epsilon zeta",
    }
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    payload_rows = [
        GeneratedSiteCrawlerPayload(
            id=701 + index,
            site_crawler_id=41,
            generated_run_id=30 + index,
            script_id=12,
            idempotency_key=f"payload-{701 + index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/aa/{701 + index}.json",
            payload_digest="sha256:" + hashlib.sha256(
                storage.objects[f"generated-site-crawler-payloads/crawler-41/aa/{701 + index}.json"]
            ).hexdigest(),
            payload_size_bytes=len(storage.objects[f"generated-site-crawler-payloads/crawler-41/aa/{701 + index}.json"]),
            payload_content_type="text/plain",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        )
        for index in range(2)
    ]
    lsh_rows = [
        GeneratedSiteCrawlerPayloadLshBand(
            id=801 + index,
            payload_id=701 + index,
            site_crawler_id=41,
            generated_run_id=30 + index,
            content_signature="sha256:" + ("a" * 64),
            band_index=1,
            band_hash="b" * 64,
            shingle_count=1,
            minhash_permutation_count=32,
            lsh_band_count=8,
            signature_digest_prefix=f"sig{index}",
            band_json={"band_hash_prefix": "b" * 16},
        )
        for index in range(2)
    ]
    existing = GeneratedSiteCrawlerPayloadSimilarityVerification(
        id=901,
        verification_key=generated_site_crawlers_module._similarity_verification_key(
            payload_id=701,
            candidate_payload_id=702,
            source_profile="generated-site-crawler-payload-lsh-similarity-verification-profile-v1",
            max_payload_bytes=262_144,
        ),
        payload_id=701,
        candidate_payload_id=702,
        site_crawler_id=41,
        candidate_site_crawler_id=41,
        source_profile="generated-site-crawler-payload-lsh-similarity-verification-profile-v1",
        verification_status="verified_possible_similarity",
        similarity_score=0.5,
        similarity_bucket="gte_0_50",
        shared_lsh_band_count=1,
        lsh_band_overlap_ratio=0.125,
        max_payload_bytes=262_144,
        payload_read_bytes=64,
        evidence_json={"profile": "existing"},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payloads=payload_rows,
        existing_lsh_bands=lsh_rows,
        existing_similarity_verifications=[existing],
    )

    result = service.record_payload_lsh_similarity_verifications(db, limit=10, site_crawler_id=41)

    assert result["recorded_verification_count"] == 0
    assert result["already_recorded_verification_count"] == 1
    assert not [row for row in db.added if isinstance(row, GeneratedSiteCrawlerPayloadSimilarityVerification)]


def test_payload_similarity_storage_gate_preview_recommends_high_similarity_skip_without_writing_decision() -> None:
    service = GeneratedSiteCrawlerService()
    high = GeneratedSiteCrawlerPayloadSimilarityVerification(
        id=901,
        verification_key="a" * 64,
        payload_id=701,
        candidate_payload_id=702,
        site_crawler_id=41,
        candidate_site_crawler_id=41,
        source_profile="generated-site-crawler-payload-lsh-similarity-verification-profile-v1",
        verification_status="verified_high_similarity",
        similarity_score=0.96,
        similarity_bucket="gte_0_90",
        shared_lsh_band_count=4,
        lsh_band_overlap_ratio=0.5,
        max_payload_bytes=262_144,
        payload_read_bytes=200,
        evidence_json={"profile": "evidence"},
    )
    low = GeneratedSiteCrawlerPayloadSimilarityVerification(
        id=902,
        verification_key="b" * 64,
        payload_id=703,
        candidate_payload_id=704,
        site_crawler_id=41,
        candidate_site_crawler_id=41,
        source_profile="generated-site-crawler-payload-lsh-similarity-verification-profile-v1",
        verification_status="verified_possible_similarity",
        similarity_score=0.65,
        similarity_bucket="gte_0_50",
        shared_lsh_band_count=2,
        lsh_band_overlap_ratio=0.25,
        max_payload_bytes=262_144,
        payload_read_bytes=180,
        evidence_json={"profile": "evidence"},
    )
    for index, row in enumerate((high, low)):
        row.created_at = datetime(2026, 5, 23, 18, index, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_similarity_verifications=[high, low],
    )

    result = service.payload_similarity_storage_gate_preview(db, limit=10, site_crawler_id=41)

    assert result["profile"] == "generated-site-crawler-payload-similarity-storage-gate-preview-v1"
    assert result["sampled_verification_count"] == 2
    assert result["would_skip_payload_count"] == 1
    assert result["gate_policy"]["preview_only"] is True
    assert result["gate_policy"]["storage_skip_decision"] is False
    assert result["candidate_profiles"][0]["would_skip_payload_id"] == 702
    assert result["candidate_profiles"][0]["duplicate_of_payload_id"] == 701
    assert result["candidate_profiles"][0]["storage_skip_decision_written"] is False
    assert "payload_storage_key" not in result["candidate_profiles"][0]
    assert "dry_run_only" in result["limitations"]
    assert "not_payload_writer_gate" in result["limitations"]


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


def test_payload_quality_alert_notification_enqueue_writes_low_cardinality_queue_row() -> None:
    service = GeneratedSiteCrawlerService()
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
    db = _PayloadDb(crawler=crawler, run=_generated_run(), existing_payloads=[rejected])

    result = service.enqueue_payload_quality_alert_notification(
        db,
        target_key="ops-primary",
        target_endpoint_hash_prefix="a" * 16,
        limit=10,
        site_crawler_id=41,
        min_payload_count=1,
        min_status="warning",
        now=datetime(2026, 5, 24, 12, 30, tzinfo=UTC),
    )

    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-enqueue-v1"
    assert result["enqueue_result"] == "enqueued"
    assert result["target_endpoint_hash_prefix"] == "a" * 16
    assert len(db.payload_quality_alert_notifications) == 1
    row = db.payload_quality_alert_notifications[0]
    assert row.target_key == "ops-primary"
    assert row.target_endpoint_hash_prefix == "a" * 16
    assert row.payload_json["profile"] == "generated-site-crawler-payload-quality-webhook-payload-v1"
    dumped = json.dumps(row.payload_json, sort_keys=True)
    assert "generated-site-crawler-payloads/crawler-41" not in dumped
    assert "webhook_url" not in row.__dict__
    assert row.delivery_json["webhook_url_persisted"] is False
    assert "not_notification_delivery" in result["limitations"]


def _create_generated_payload_quality_sqlite_tables(connection: object) -> None:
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
                status VARCHAR(32) NOT NULL,
                deployment_status VARCHAR(64) NOT NULL,
                schedule_status VARCHAR(32) NOT NULL,
                review_status VARCHAR(32) NOT NULL,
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


def test_payload_quality_alert_notification_enqueue_skips_removed_queue_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_generated_payload_quality_sqlite_tables(connection)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v1"},
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    payload = GeneratedSiteCrawlerPayload(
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
    payload.created_at = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    try:
        db.add(crawler)
        db.add(payload)
        db.commit()

        result = service.enqueue_payload_quality_alert_notification(
            db,
            target_key="ops-primary",
            target_endpoint_hash_prefix="a" * 16,
            limit=10,
            site_crawler_id=41,
            min_payload_count=1,
            min_status="warning",
            now=datetime(2026, 5, 24, 12, 30, tzinfo=UTC),
        )

        assert result["enqueue_result"] == "skipped_removed_queue"
        assert result["enqueued_notification_count"] == 0
        assert result["notification_required"] is True
        assert result["queue_table"] is None
        assert result["removed_table"] == "generated_site_crawler_payload_quality_alert_notifications"
        assert result["removed_queue_table_query"] is False
        assert result["execution_policy"]["durable_notification_queue"] is False
        assert result["execution_policy"]["removed_queue_table_query"] is False
        assert "payload_quality_alert_notification_queue_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_payload_quality_alert_notification_queue_profile_summarizes_without_webhook_url() -> None:
    service = GeneratedSiteCrawlerService()
    due_row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=761,
        notification_key="payload-quality-alert:due",
        target_key="ops-primary",
        target_endpoint_hash_prefix="b" * 16,
        notification_kind="generated_site_crawler_payload_quality",
        status="pending",
        min_status="warning",
        alert_status="critical",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        last_http_status=503,
        last_error_kind="HTTPStatusError",
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={"webhook_url_persisted": False},
    )
    due_row.created_at = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    delayed_row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=762,
        notification_key="payload-quality-alert:delayed",
        target_key="ops-primary",
        notification_kind="generated_site_crawler_payload_quality",
        status="pending",
        min_status="warning",
        alert_status="warning",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 10, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={},
    )
    claimed_expired_row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=763,
        notification_key="payload-quality-alert:claimed-expired",
        target_key="ops-primary",
        notification_kind="generated_site_crawler_payload_quality",
        status="claimed",
        min_status="warning",
        alert_status="critical",
        attempt_count=0,
        max_attempts=3,
        claimed_by_hash_prefix="a" * 16,
        claim_token_hash_prefix="c" * 16,
        lease_expires_at=datetime(2026, 5, 24, 13, 2, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={},
    )
    sent_row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=764,
        notification_key="payload-quality-alert:sent",
        target_key="ops-primary",
        notification_kind="generated_site_crawler_payload_quality",
        status="sent",
        min_status="warning",
        alert_status="warning",
        attempt_count=1,
        max_attempts=3,
        last_http_status=202,
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={},
    )
    crawler = _active_payload_crawler()
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[due_row, delayed_row, claimed_expired_row, sent_row],
    )

    result = service.payload_quality_alert_notification_queue_profile(
        db,
        limit=10,
        target_key="ops-primary",
        now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
    )

    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-queue-profile-v1"
    assert result["source"] == "generated_site_crawler_payload_quality_alert_notifications"
    assert result["notification_count"] == 4
    assert result["status_counts"] == {"claimed": 1, "pending": 2, "sent": 1}
    assert result["alert_status_counts"] == {"critical": 2, "warning": 2}
    assert result["error_kind_counts"] == {"HTTPStatusError": 1}
    assert result["http_status_counts"] == {"202": 1, "503": 1}
    assert result["delivery_summary"] == {
        "pending_due_count": 1,
        "pending_delayed_count": 1,
        "retry_pending_count": 1,
        "claimed_active_count": 0,
        "claimed_expired_count": 1,
        "sent_count": 1,
        "failed_count": 0,
        "oldest_due_age_seconds": 300,
        "oldest_expired_claim_age_seconds": 180,
    }
    assert result["notifications"][0]["target_endpoint_hash_prefix"] == "b" * 16
    assert result["notifications"][0]["raw_webhook_url_returned"] is False
    assert result["notifications"][0]["webhook_url_returned"] is False
    assert result["notifications"][0]["claim_token_returned"] is False
    assert result["notifications"][0]["payload_body_returned"] is False
    assert result["notifications"][0]["due_lag_seconds"] == 300
    assert result["profile_policy"]["bounded_lag_summary"] is True
    assert "raw_webhook_urls_not_returned" in result["limitations"]
    assert "metadata_only_notification_lag_summary" in result["limitations"]


def test_payload_quality_alert_notification_queue_profile_skips_removed_queue_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = service.payload_quality_alert_notification_queue_profile(
            db,
            target_key="ops-primary",
            now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
        )

        assert result["queue_table"] is None
        assert result["removed_table"] == "generated_site_crawler_payload_quality_alert_notifications"
        assert result["removed_queue_table_query"] is False
        assert result["queue_status"] == "skipped_removed_queue"
        assert result["notification_count"] == 0
        assert result["status_counts"] == {"skipped_removed_queue": 1}
        assert result["profile_policy"]["removed_queue_table_query"] is False
        assert "payload_quality_alert_notification_queue_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_payload_quality_alert_notification_queue_alert_profile_summarizes_thresholds_without_raw_fields() -> None:
    service = GeneratedSiteCrawlerService()
    due_row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=765,
        notification_key="payload-quality-alert:due-alert",
        target_key="ops-primary",
        target_endpoint_hash_prefix="d" * 16,
        notification_kind="generated_site_crawler_payload_quality",
        status="pending",
        min_status="warning",
        alert_status="critical",
        attempt_count=2,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        last_http_status=503,
        last_error_kind="HTTPStatusError",
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={"webhook_url_persisted": False},
    )
    claimed_expired_row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=766,
        notification_key="payload-quality-alert:claimed-expired-alert",
        target_key="ops-primary",
        notification_kind="generated_site_crawler_payload_quality",
        status="claimed",
        min_status="warning",
        alert_status="warning",
        attempt_count=0,
        max_attempts=3,
        lease_expires_at=datetime(2026, 5, 24, 13, 2, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={},
    )
    failed_row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=767,
        notification_key="payload-quality-alert:failed-alert",
        target_key="ops-primary",
        notification_kind="generated_site_crawler_payload_quality",
        status="failed",
        min_status="warning",
        alert_status="critical",
        attempt_count=3,
        max_attempts=3,
        last_http_status=500,
        last_error_kind="HTTPStatusError",
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[due_row, claimed_expired_row, failed_row],
    )

    result = service.payload_quality_alert_notification_queue_alert_profile(
        db,
        limit=10,
        target_key="ops-primary",
        pending_due_warning_threshold=1,
        pending_due_critical_threshold=2,
        oldest_due_age_warning_seconds=60,
        oldest_due_age_critical_seconds=240,
        retry_pending_warning_threshold=1,
        retry_pending_critical_threshold=2,
        claimed_expired_warning_threshold=1,
        claimed_expired_critical_threshold=2,
        failed_warning_threshold=1,
        failed_critical_threshold=1,
        now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
    )

    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-queue-alert-profile-v1"
    assert result["alert_status"] == "critical"
    assert result["alert_counts"] == {"ok": 0, "warning": 3, "critical": 2}
    alerts = {alert["alert_name"]: alert for alert in result["alerts"]}
    assert alerts["pending_due_notifications"]["severity"] == "warning"
    assert alerts["oldest_due_age_seconds"]["observed_value"] == 300
    assert alerts["oldest_due_age_seconds"]["severity"] == "critical"
    assert alerts["retry_pending_notifications"]["severity"] == "warning"
    assert alerts["claimed_expired_notifications"]["severity"] == "warning"
    assert alerts["failed_notifications"]["severity"] == "critical"
    assert result["delivery_summary"]["failed_count"] == 1
    assert result["http_status_counts"] == {"500": 1, "503": 1}
    assert result["execution_policy"]["derived_from_queue_profile"] is True
    assert result["execution_policy"]["webhook_url_returned"] is False
    assert result["execution_policy"]["claim_token_returned"] is False
    assert "raw_webhook_urls_not_returned" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert "https://" not in dumped
    assert "claim_token_hash_prefix" not in dumped
    assert "payload_storage_key" not in dumped


def test_payload_quality_alert_notification_queue_alert_profile_rejects_invalid_threshold_order() -> None:
    service = GeneratedSiteCrawlerService()
    db = _PayloadDb(crawler=_active_payload_crawler(), run=_generated_run())

    with pytest.raises(ValueError, match="pending_due_warning_threshold must be <= pending_due_critical_threshold"):
        service.payload_quality_alert_notification_queue_alert_profile(
            db,
            pending_due_warning_threshold=2,
            pending_due_critical_threshold=1,
        )


def test_payload_quality_alert_notification_claim_next_returns_token_once_without_webhook_url() -> None:
    service = GeneratedSiteCrawlerService()
    row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=770,
        notification_key="payload-quality-alert:claim",
        target_key="ops-primary",
        target_endpoint_hash_prefix="c" * 16,
        notification_kind="generated_site_crawler_payload_quality",
        status="pending",
        min_status="warning",
        alert_status="critical",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        payload_json={
            "profile": "generated-site-crawler-payload-quality-webhook-payload-v1",
            "alert_status": "critical",
        },
        delivery_json={"webhook_url_persisted": False},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[row],
    )

    result = service.claim_next_payload_quality_alert_notification(
        db,
        worker_id="payload-quality-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
    )

    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-claim-next-v1"
    assert result["claim_next_result"] == "claimed"
    assert isinstance(result["claim_token"], str)
    assert result["claim_token_returned_once"] is True
    assert row.status == "claimed"
    assert row.claim_token_hash != result["claim_token"]
    assert row.claim_token_hash_prefix == result["claim_token_hash_prefix"]
    assert row.lease_expires_at == datetime(2026, 5, 24, 13, 7, tzinfo=UTC)
    assert row.delivery_json["active_claim"]["raw_webhook_url_recorded"] is False
    assert result["execution_policy"]["raw_webhook_url_returned"] is False
    assert "not_webhook_sender" in result["limitations"]


def test_payload_quality_alert_notification_claim_next_skips_removed_queue_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = service.claim_next_payload_quality_alert_notification(
            db,
            worker_id="payload-quality-notifier-a",
            target_key="ops-primary",
            now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
        )

        assert result["claim_next_result"] == "skipped_removed_queue"
        assert result["removed_table"] == "generated_site_crawler_payload_quality_alert_notifications"
        assert result["removed_queue_table_query"] is False
        assert result["notification"] is None
        assert result["claim_token"] is None
        assert result["execution_policy"]["notification_claim_next"] is False
        assert result["execution_policy"]["removed_queue_table_query"] is False
    finally:
        db.close()
        engine.dispose()


def test_payload_quality_alert_notification_reclaim_expired_claims_requeues_without_token() -> None:
    service = GeneratedSiteCrawlerService()
    row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=774,
        notification_key="payload-quality-alert:expired",
        target_key="ops-primary",
        target_endpoint_hash_prefix="f" * 16,
        notification_kind="generated_site_crawler_payload_quality",
        status="claimed",
        min_status="warning",
        alert_status="critical",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        claimed_by="payload-quality-notifier-a",
        claimed_by_hash_prefix="a" * 16,
        claim_token_hash="b" * 64,
        claim_token_hash_prefix="b" * 16,
        claimed_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        lease_expires_at=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={"claim_attempt_count": 1, "webhook_url_persisted": False},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[row],
    )

    result = service.reclaim_expired_payload_quality_alert_notification_claims(
        db,
        limit=10,
        retry_delay_seconds=120,
        now=datetime(2026, 5, 24, 13, 6, tzinfo=UTC),
    )

    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-expired-claim-reclaim-v1"
    assert result["reclaimed_count"] == 1
    assert result["failed_count"] == 0
    assert row.status == "pending"
    assert row.next_attempt_at == datetime(2026, 5, 24, 13, 8, tzinfo=UTC)
    assert row.claim_token_hash is None
    assert row.claimed_by_hash_prefix is None
    assert row.delivery_json["last_expired_claim_reclaim"]["raw_webhook_url_recorded"] is False
    assert result["execution_policy"]["notification_delivery_performed"] is False


def test_payload_quality_alert_notification_reclaim_expired_claims_skips_removed_queue_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = service.reclaim_expired_payload_quality_alert_notification_claims(
            db,
            now=datetime(2026, 5, 24, 13, 6, tzinfo=UTC),
        )

        assert result["queue_table"] is None
        assert result["removed_table"] == "generated_site_crawler_payload_quality_alert_notifications"
        assert result["removed_queue_table_query"] is False
        assert result["queue_status"] == "skipped_removed_queue"
        assert result["processed_count"] == 0
        assert result["reclaimed_count"] == 0
        assert result["execution_policy"]["expired_claim_reclaim"] is False
        assert result["execution_policy"]["removed_queue_table_query"] is False
    finally:
        db.close()
        engine.dispose()


def test_payload_quality_alert_notification_reclaim_expired_claims_marks_failed_after_max_claims() -> None:
    service = GeneratedSiteCrawlerService()
    row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=775,
        notification_key="payload-quality-alert:expired-max",
        target_key="ops-primary",
        target_endpoint_hash_prefix="f" * 16,
        notification_kind="generated_site_crawler_payload_quality",
        status="claimed",
        min_status="warning",
        alert_status="critical",
        attempt_count=0,
        max_attempts=1,
        next_attempt_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        claimed_by="payload-quality-notifier-a",
        claimed_by_hash_prefix="a" * 16,
        claim_token_hash="b" * 64,
        claim_token_hash_prefix="b" * 16,
        claimed_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        lease_expires_at=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={"claim_attempt_count": 1},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[row],
    )

    result = service.reclaim_expired_payload_quality_alert_notification_claims(
        db,
        now=datetime(2026, 5, 24, 13, 6, tzinfo=UTC),
    )

    assert result["reclaimed_count"] == 0
    assert result["failed_count"] == 1
    assert row.status == "failed"
    assert row.next_attempt_at is None
    assert row.last_error_kind == "claim_lease_expired"
    assert row.claim_token_hash is None


def test_payload_quality_alert_notification_delivery_result_records_sent_without_sending() -> None:
    service = GeneratedSiteCrawlerService()
    row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=771,
        notification_key="payload-quality-alert:sent",
        target_key="ops-primary",
        target_endpoint_hash_prefix="c" * 16,
        notification_kind="generated_site_crawler_payload_quality",
        status="pending",
        min_status="warning",
        alert_status="critical",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={"webhook_url_persisted": False},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[row],
    )

    result = service.record_payload_quality_alert_notification_delivery_result(
        db,
        notification_id=771,
        delivery_result="sent",
        http_status=202,
        now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
    )

    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-delivery-record-v1"
    assert result["delivery_result"] == "sent"
    assert row.status == "sent"
    assert row.attempt_count == 1
    assert row.last_http_status == 202
    assert row.delivered_at == datetime(2026, 5, 24, 13, 5, tzinfo=UTC)
    assert row.next_attempt_at is None
    assert row.delivery_json["last_delivery_result"]["notification_delivery_performed_by_endpoint"] is False
    assert result["execution_policy"]["raw_webhook_url_recorded"] is False
    assert "not_webhook_sender" in result["limitations"]


def test_payload_quality_alert_notification_delivery_result_reports_removed_queue_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        with pytest.raises(ValueError, match="notification queue table has been removed"):
            service.record_payload_quality_alert_notification_delivery_result(
                db,
                notification_id=771,
                delivery_result="sent",
                now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
            )
    finally:
        db.close()
        engine.dispose()


def test_payload_quality_alert_notification_delivery_result_requires_claim_token_for_claimed_row() -> None:
    service = GeneratedSiteCrawlerService()
    row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=773,
        notification_key="payload-quality-alert:claimed",
        target_key="ops-primary",
        target_endpoint_hash_prefix="e" * 16,
        notification_kind="generated_site_crawler_payload_quality",
        status="pending",
        min_status="warning",
        alert_status="critical",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[row],
    )
    claim = service.claim_next_payload_quality_alert_notification(
        db,
        worker_id="payload-quality-notifier-a",
        now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
    )

    try:
        service.record_payload_quality_alert_notification_delivery_result(
            db,
            notification_id=773,
            delivery_result="sent",
            worker_id="payload-quality-notifier-a",
            claim_token="wrong-token",
            now=datetime(2026, 5, 24, 13, 6, tzinfo=UTC),
        )
    except ValueError as exc:
        assert str(exc) == "claim_token does not match claimed notification"
    else:
        raise AssertionError("expected claim token mismatch")

    result = service.record_payload_quality_alert_notification_delivery_result(
        db,
        notification_id=773,
        delivery_result="sent",
        worker_id="payload-quality-notifier-a",
        claim_token=str(claim["claim_token"]),
        now=datetime(2026, 5, 24, 13, 6, tzinfo=UTC),
    )

    assert result["delivery_result"] == "sent"
    assert row.status == "sent"
    assert row.claim_token_hash is None
    assert row.claimed_by_hash_prefix is None
    assert row.lease_expires_at is None


def test_payload_quality_alert_notification_delivery_result_schedules_retry() -> None:
    service = GeneratedSiteCrawlerService()
    row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=772,
        notification_key="payload-quality-alert:retry",
        target_key="ops-primary",
        target_endpoint_hash_prefix="d" * 16,
        notification_kind="generated_site_crawler_payload_quality",
        status="pending",
        min_status="warning",
        alert_status="critical",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[row],
    )

    result = service.record_payload_quality_alert_notification_delivery_result(
        db,
        notification_id=772,
        delivery_result="retry_scheduled",
        http_status=503,
        error_kind="HTTPError",
        retry_delay_seconds=120,
        now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
    )

    assert result["delivery_result"] == "retry_scheduled"
    assert row.status == "pending"
    assert row.attempt_count == 2
    assert row.last_error_kind == "HTTPError"
    assert row.next_attempt_at == datetime(2026, 5, 24, 13, 7, tzinfo=UTC)


def test_payload_quality_alert_notification_worker_tick_claims_and_records_dry_run_retry() -> None:
    service = GeneratedSiteCrawlerService()
    row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=776,
        notification_key="payload-quality-alert:worker",
        target_key="ops-primary",
        target_endpoint_hash_prefix="e" * 16,
        notification_kind="generated_site_crawler_payload_quality",
        status="pending",
        min_status="warning",
        alert_status="critical",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 0, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={"webhook_url_persisted": False},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[row],
    )

    result = service.payload_quality_alert_notification_worker_tick(
        db,
        worker_id="payload-quality-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
    )

    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-worker-tick-v1"
    assert result["worker_tick_result"] == "dry_run_retry_scheduled"
    assert result["delivery_result"] == "retry_scheduled"
    assert row.status == "pending"
    assert row.attempt_count == 1
    assert row.next_attempt_at == datetime(2026, 5, 24, 13, 5, 45, tzinfo=UTC)
    assert row.last_error_kind == "dry_run_notification_delivery_not_sent"
    assert row.claim_token_hash is None
    assert "claim_token" not in result["notification_claim"]
    assert result["notification_claim"]["claim_token_returned_once"] is False
    assert result["notification_claim"]["execution_policy"]["raw_claim_token_returned_once"] is False
    assert result["delivery_record"]["execution_policy"]["notification_delivery_performed_by_endpoint"] is False
    assert result["execution_policy"]["notification_delivery_performed"] is False
    assert "not_webhook_sender" in result["limitations"]


def test_payload_quality_alert_notification_worker_tick_idles_without_pending_notification() -> None:
    service = GeneratedSiteCrawlerService()
    row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
        id=777,
        notification_key="payload-quality-alert:future",
        target_key="ops-primary",
        notification_kind="generated_site_crawler_payload_quality",
        status="pending",
        min_status="warning",
        alert_status="critical",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 13, 10, tzinfo=UTC),
        payload_json={"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
        delivery_json={},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payload_quality_alert_notifications=[row],
    )

    result = service.payload_quality_alert_notification_worker_tick(
        db,
        worker_id="payload-quality-notifier-a",
        target_key="ops-primary",
        now=datetime(2026, 5, 24, 13, 5, tzinfo=UTC),
    )

    assert result["worker_tick_result"] == "no_pending_notification"
    assert result["delivery_result"] == "idle"
    assert result["delivery_record"] is None
    assert row.status == "pending"
    assert row.claim_token_hash is None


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


def test_record_selector_drift_candidate_selector_trials_writes_compact_idempotent_ledger(monkeypatch) -> None:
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
    second = service.record_selector_drift_candidate_selector_trials(
        db,
        request_id=755,
        limit=10,
        max_source_bytes=4096,
        max_candidate_selectors=8,
        min_candidate_success_rate=0.5,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-candidate-selector-trial-ledger-v1"
    assert result["recorded_trial_count"] == 1
    assert result["already_recorded_trial_count"] == 0
    assert second["recorded_trial_count"] == 0
    assert second["already_recorded_trial_count"] == 1
    assert db.committed is True
    ledger_rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorRepairTrial)]
    assert len(ledger_rows) == 1
    row = ledger_rows[0]
    assert row.request_id == 755
    assert row.site_crawler_id == 41
    assert row.generated_run_id == 30
    assert row.script_id == 12
    assert row.trial_status == "candidate_selector_trial_passed"
    assert row.evidence_json["raw_selector_returned"] is False
    assert row.evidence_json["raw_dom_returned"] is False
    assert result["ledger_policy"]["selector_update"] is False
    dumped = json.dumps({"result": result, "row": row.evidence_json})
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


def test_approve_selector_drift_candidate_selector_trial_records_compact_gate() -> None:
    service = GeneratedSiteCrawlerService()
    trial = GeneratedSiteCrawlerSelectorRepairTrial(
        id=901,
        trial_key="t" * 64,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        source_profile="generated-site-crawler-selector-drift-candidate-selector-trial-profile-v1",
        trial_status="candidate_selector_trial_passed",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        candidate_strategy="semantic_main_fallback",
        candidate_success_rate=0.9,
        sampled_source_count=10,
        source_artifact_read_count=10,
        source_bytes_read=4096,
        max_source_bytes=262_144,
        max_candidate_selectors=8,
        min_candidate_success_rate=0.8,
        evidence_json={"raw_selector_returned": False, "raw_dom_returned": False},
    )
    trial.created_at = datetime(2026, 5, 24, 15, 0, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_repair_trials=[trial],
    )

    result = service.approve_selector_drift_candidate_selector_trial(
        db,
        trial_id=901,
        decision="approve",
        reviewer_id="selector-reviewer@example.test",
        review_note="safe to propose selector update",
    )
    second = service.approve_selector_drift_candidate_selector_trial(
        db,
        trial_id=901,
        decision="approve",
        reviewer_id="selector-reviewer@example.test",
        review_note="safe to propose selector update",
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-candidate-selector-trial-approval-v1"
    assert result["approval_status"] == "approved_for_selector_update_proposal"
    assert result["selector_update_proposal_allowed"] is True
    assert result["recorded_approval_count"] == 1
    assert second["recorded_approval_count"] == 0
    assert second["already_recorded_approval_count"] == 1
    approval_rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorRepairApproval)]
    assert len(approval_rows) == 1
    row = approval_rows[0]
    assert row.trial_id == 901
    assert row.request_id == 755
    assert row.reviewer_id_hash_prefix
    assert row.approval_status == "approved_for_selector_update_proposal"
    assert row.evidence_json["selector_update_written"] is False
    assert row.evidence_json["review_note_returned"] is False
    dumped = json.dumps({"result": result, "evidence": row.evidence_json})
    assert "selector-reviewer@example.test" not in dumped
    assert "safe to propose" not in dumped
    assert "raw_selector" not in dumped or "raw_selector_returned" in dumped
    assert result["approval_policy"]["selector_update"] is False


def test_approve_selector_drift_candidate_selector_trial_blocks_failed_trial() -> None:
    service = GeneratedSiteCrawlerService()
    trial = GeneratedSiteCrawlerSelectorRepairTrial(
        id=902,
        trial_key="u" * 64,
        request_id=756,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        source_profile="generated-site-crawler-selector-drift-candidate-selector-trial-profile-v1",
        trial_status="candidate_selector_trial_failed",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        candidate_strategy="semantic_main_fallback",
        candidate_success_rate=0.2,
        sampled_source_count=10,
        source_artifact_read_count=10,
        source_bytes_read=4096,
        max_source_bytes=262_144,
        max_candidate_selectors=8,
        min_candidate_success_rate=0.8,
        evidence_json={"raw_selector_returned": False},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_repair_trials=[trial],
    )

    result = service.approve_selector_drift_candidate_selector_trial(
        db,
        trial_id=902,
        decision="approve",
        reviewer_id="selector-reviewer@example.test",
    )

    assert result["approval_status"] == "blocked_trial_not_passed"
    assert result["selector_update_proposal_allowed"] is False
    approval_rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorRepairApproval)]
    assert approval_rows[0].approval_status == "blocked_trial_not_passed"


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


def test_record_selector_drift_selector_update_proposal_writes_hash_only_proposal() -> None:
    service = GeneratedSiteCrawlerService()
    approval = GeneratedSiteCrawlerSelectorRepairApproval(
        id=950,
        approval_key="a" * 64,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        reviewer_id_hash_prefix="b" * 16,
        decision="approve",
        approval_status="approved_for_selector_update_proposal",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        candidate_success_rate=0.9,
        min_candidate_success_rate=0.8,
        evidence_json={
            "candidate_strategy": "semantic_main_fallback",
            "raw_selector_returned": False,
            "raw_dom_returned": False,
        },
    )
    approval.created_at = datetime(2026, 5, 24, 16, 0, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_repair_approvals=[approval],
    )

    result = service.record_selector_drift_selector_update_proposal(db, approval_id=950)
    second = service.record_selector_drift_selector_update_proposal(db, approval_id=950)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-update-proposal-v1"
    assert result["proposal_status"] == "pending_selector_materialization"
    assert result["recorded_proposal_count"] == 1
    assert second["recorded_proposal_count"] == 0
    assert second["already_recorded_proposal_count"] == 1
    rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorUpdateProposal)]
    assert len(rows) == 1
    row = rows[0]
    assert row.approval_id == 950
    assert row.trial_id == 901
    assert row.proposal_status == "pending_selector_materialization"
    assert row.proposal_json["selector_materialization_required"] is True
    assert row.proposal_json["selector_update_written"] is False
    dumped = json.dumps({"result": result, "proposal": row.proposal_json})
    assert "semantic_main_fallback" in dumped
    assert "main>" not in dumped
    assert "raw_selector" not in dumped or "raw_selector_returned" in dumped
    assert result["proposal_policy"]["selector_update_written"] is False


def test_record_selector_drift_selector_update_proposal_blocks_unapproved_approval() -> None:
    service = GeneratedSiteCrawlerService()
    approval = GeneratedSiteCrawlerSelectorRepairApproval(
        id=951,
        approval_key="c" * 64,
        trial_id=902,
        request_id=756,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        reviewer_id_hash_prefix="d" * 16,
        decision="approve",
        approval_status="blocked_trial_not_passed",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        candidate_success_rate=0.2,
        min_candidate_success_rate=0.8,
        evidence_json={"candidate_strategy": "semantic_main_fallback"},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_repair_approvals=[approval],
    )

    result = service.record_selector_drift_selector_update_proposal(db, approval_id=951)

    assert result["proposal_status"] == "blocked_approval_not_approved"
    rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorUpdateProposal)]
    assert rows[0].proposal_status == "blocked_approval_not_approved"


def test_record_selector_drift_selector_materialization_request_enqueues_pending_request() -> None:
    service = GeneratedSiteCrawlerService()
    proposal = GeneratedSiteCrawlerSelectorUpdateProposal(
        id=980,
        proposal_key="p" * 64,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        proposal_status="pending_selector_materialization",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        candidate_strategy="semantic_main_fallback",
        candidate_success_rate=0.9,
        min_candidate_success_rate=0.8,
        proposal_json={"raw_selector_returned": False},
    )
    proposal.created_at = datetime(2026, 5, 24, 17, 0, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_update_proposals=[proposal],
    )

    result = service.record_selector_drift_selector_materialization_request(db, proposal_id=980)
    second = service.record_selector_drift_selector_materialization_request(db, proposal_id=980)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-materialization-request-v1"
    assert result["materialization_status"] == "pending"
    assert result["recorded_materialization_request_count"] == 1
    assert second["recorded_materialization_request_count"] == 0
    assert second["already_recorded_materialization_request_count"] == 1
    rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorMaterializationRequest)]
    assert len(rows) == 1
    row = rows[0]
    assert row.proposal_id == 980
    assert row.materialization_kind == "generated_spec_selector_materialization"
    assert row.materialization_status == "pending"
    assert row.request_json["selector_materialized"] is False
    assert row.request_json["selector_update_written"] is False
    dumped = json.dumps({"result": result, "request": row.request_json})
    assert "main>" not in dumped
    assert "raw_selector" not in dumped or "raw_selector_returned" in dumped
    assert result["request_policy"]["work_queue_enqueue_only"] is True


def test_record_selector_drift_selector_materialization_request_blocks_non_pending_proposal() -> None:
    service = GeneratedSiteCrawlerService()
    proposal = GeneratedSiteCrawlerSelectorUpdateProposal(
        id=981,
        proposal_key="q" * 64,
        approval_id=951,
        trial_id=902,
        request_id=756,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        proposal_status="blocked_approval_not_approved",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        candidate_strategy="semantic_main_fallback",
        candidate_success_rate=0.2,
        min_candidate_success_rate=0.8,
        proposal_json={},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_update_proposals=[proposal],
    )

    result = service.record_selector_drift_selector_materialization_request(
        db,
        proposal_id=981,
        materialization_kind="manual_selector_materialization",
    )

    assert result["materialization_status"] == "blocked_proposal_not_pending_materialization"
    rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorMaterializationRequest)]
    assert rows[0].materialization_kind == "manual_selector_materialization"
    assert rows[0].materialization_status == "blocked_proposal_not_pending_materialization"


def test_process_selector_drift_selector_materialization_request_records_plan() -> None:
    service = GeneratedSiteCrawlerService()
    request = GeneratedSiteCrawlerSelectorMaterializationRequest(
        id=990,
        request_key="r" * 64,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        materialization_kind="generated_spec_selector_materialization",
        materialization_status="pending",
        attempt_count=0,
        max_attempts=3,
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        request_json={
            "candidate_strategy": "semantic_main_fallback",
            "candidate_success_rate": 0.9,
            "min_candidate_success_rate": 0.8,
            "raw_selector_returned": False,
        },
    )
    request.created_at = datetime(2026, 5, 24, 17, 30, tzinfo=UTC)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_materialization_requests=[request],
    )

    result = service.process_selector_drift_selector_materialization_request(db, materialization_request_id=990)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-materialization-plan-v1"
    assert result["previous_materialization_status"] == "pending"
    assert result["materialization_status"] == "materialization_plan_recorded"
    assert result["materialization_plan_recorded_count"] == 1
    assert request.materialization_status == "materialization_plan_recorded"
    assert request.attempt_count == 1
    plan = result["materialization_plan"]
    assert plan["selector_patch_artifact_status"] == "planned_selector_patch_artifact_pending_materialization"
    assert plan["raw_selector_patch_artifact_stored"] is False
    assert plan["selector_update_written"] is False
    assert plan["crawler_updated"] is False
    dumped = json.dumps({"result": result, "request": request.request_json})
    assert "main>" not in dumped
    assert "raw_selector" not in dumped or "raw_selector_returned" in dumped


def test_process_selector_drift_selector_materialization_request_skips_non_pending_request() -> None:
    service = GeneratedSiteCrawlerService()
    request = GeneratedSiteCrawlerSelectorMaterializationRequest(
        id=991,
        request_key="s" * 64,
        proposal_id=981,
        approval_id=951,
        trial_id=902,
        request_id=756,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        materialization_kind="manual_selector_materialization",
        materialization_status="blocked_proposal_not_pending_materialization",
        attempt_count=0,
        max_attempts=3,
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        request_json={"candidate_strategy": "semantic_main_fallback"},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_materialization_requests=[request],
    )

    result = service.process_selector_drift_selector_materialization_request(db, materialization_request_id=991)

    assert result["materialization_status"] == "blocked_proposal_not_pending_materialization"
    assert result["materialization_plan_recorded_count"] == 0
    assert result["materialization_plan_skipped_count"] == 1
    assert request.attempt_count == 0


def test_materialize_selector_drift_deterministic_patch_artifact_writes_private_patch(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    source_key = "get-artifacts/aa/materialize-source.html"
    storage.objects[source_key] = b"<html><body><main>Recovered body text</main></body></html>"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article.body"}],
        },
    )
    repair_request = GeneratedCrawlerAutomationRequest(
        id=755,
        run_key="selector-drift-materialize",
        script_id=12,
        latest_run_id=30,
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        deployment_status="deployed",
        trigger="generated_site_crawler_payload_selector_drift",
        request_status="completed",
        requested_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        request_json={
            "crawler": {"id": 41, "script_id": 12, "latest_run_id": 30},
            "repair_candidate": {
                "field_name": "body",
                "field_name_hash_prefix": field_hash,
                "selector_hash_prefix": hashlib.sha256(b"article.body").hexdigest()[:16],
            },
        },
    )
    request = GeneratedSiteCrawlerSelectorMaterializationRequest(
        id=990,
        request_key="r" * 64,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        materialization_kind="generated_spec_selector_materialization",
        materialization_status="materialization_plan_recorded",
        attempt_count=1,
        max_attempts=3,
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        request_json={
            "candidate_strategy": "semantic_main_selector",
            "candidate_success_rate": 1.0,
            "min_candidate_success_rate": 0.8,
            "raw_selector_returned": False,
        },
    )
    payload = GeneratedSiteCrawlerPayload(
        id=781,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        source_capture_kind="get",
        source_capture_id=9104,
        idempotency_key="selector-materialize-ledger",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/materialize.json",
        payload_digest="sha256:" + ("b" * 64),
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
    payload.created_at = datetime(2026, 5, 24, 18, 0, tzinfo=UTC)
    source_artifact = GetArtifact(
        id=9104,
        storage_path=source_key,
        content_hash=hashlib.sha256(storage.objects[source_key]).hexdigest(),
        size_bytes=len(storage.objects[source_key]),
        is_deleted=False,
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=[payload],
        existing_requests=[repair_request],
        existing_selector_materialization_requests=[request],
        get_artifacts=[source_artifact],
    )

    result = service.materialize_selector_drift_deterministic_patch_artifact(
        db,
        materialization_request_id=990,
        limit=10,
        max_source_bytes=4096,
        max_candidate_selectors=8,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-materialization-patch-artifact-v1"
    assert result["materialization_status"] == "selector_patch_artifact_materialized"
    assert result["recorded_patch_artifact_count"] == 1
    assert request.materialization_status == "selector_patch_artifact_recorded"
    rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorPatchArtifact)]
    assert len(rows) == 1
    row = rows[0]
    assert row.patch_status == "selector_patch_artifact_recorded"
    assert row.field_name_hash_prefix == field_hash
    assert row.selector_hash_prefix == selector_hash
    patch_keys = [key for key in storage.objects if key.startswith("selector-patches/")]
    assert len(patch_keys) == 1
    stored_patch = json.loads(storage.objects[patch_keys[0]].decode("utf-8"))
    assert stored_patch["operations"][0]["selector"] == "main"
    dumped = json.dumps(result)
    assert "Recovered body text" not in dumped
    assert "materialize-source.html" not in dumped
    assert '"selector": "main"' not in dumped
    assert result["materialization_policy"]["patch_content_returned"] is False
    assert result["materialization_policy"]["raw_selector_returned"] is False


def test_materialize_selector_drift_deterministic_patch_artifact_blocks_hash_mismatch(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    request = GeneratedSiteCrawlerSelectorMaterializationRequest(
        id=991,
        request_key="s" * 64,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        materialization_kind="generated_spec_selector_materialization",
        materialization_status="materialization_plan_recorded",
        attempt_count=1,
        max_attempts=3,
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=hashlib.sha256(b".not-a-candidate").hexdigest()[:16],
        request_json={"min_candidate_success_rate": 0.8},
    )
    repair_request = GeneratedCrawlerAutomationRequest(
        id=755,
        run_key="selector-drift-materialize-blocked",
        script_id=12,
        latest_run_id=30,
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        deployment_status="deployed",
        trigger="generated_site_crawler_payload_selector_drift",
        request_status="completed",
        requested_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        request_json={
            "crawler": {"id": 41, "script_id": 12, "latest_run_id": 30},
            "repair_candidate": {"field_name": "body", "field_name_hash_prefix": field_hash},
        },
    )
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article.body"}],
        },
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_requests=[repair_request],
        existing_selector_materialization_requests=[request],
    )

    result = service.materialize_selector_drift_deterministic_patch_artifact(
        db,
        materialization_request_id=991,
        limit=10,
        max_source_bytes=4096,
        max_candidate_selectors=8,
    )

    assert result["materialization_status"] == "blocked_deterministic_selector_patch_materialization"
    assert "matching_deterministic_selector_candidate_not_found" in result["materialization"]["findings"]
    assert result["recorded_patch_artifact_count"] == 0
    assert storage.put_calls == []
    assert request.materialization_status == "materialization_plan_recorded"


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


def test_record_selector_drift_selector_patch_artifact_records_private_artifact_metadata() -> None:
    service = GeneratedSiteCrawlerService()
    request = GeneratedSiteCrawlerSelectorMaterializationRequest(
        id=992,
        request_key="t" * 64,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        materialization_kind="generated_spec_selector_materialization",
        materialization_status="materialization_plan_recorded",
        attempt_count=1,
        max_attempts=3,
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        request_json={"selector_materialization_plan": {"raw_selector_returned": False}},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_materialization_requests=[request],
    )

    result = service.record_selector_drift_selector_patch_artifact(
        db,
        materialization_request_id=992,
        patch_storage_key="selector-patches/crawler-41/request-992/patch.json",
        patch_digest="sha256:" + ("a" * 64),
        patch_size_bytes=512,
    )
    second = service.record_selector_drift_selector_patch_artifact(
        db,
        materialization_request_id=992,
        patch_storage_key="selector-patches/crawler-41/request-992/patch.json",
        patch_digest="sha256:" + ("a" * 64),
        patch_size_bytes=512,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-artifact-v1"
    assert result["patch_status"] == "selector_patch_artifact_recorded"
    assert result["recorded_patch_artifact_count"] == 1
    assert second["recorded_patch_artifact_count"] == 0
    assert second["already_recorded_patch_artifact_count"] == 1
    assert request.materialization_status == "selector_patch_artifact_recorded"
    rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorPatchArtifact)]
    assert len(rows) == 1
    row = rows[0]
    assert row.patch_storage_key == "selector-patches/crawler-41/request-992/patch.json"
    assert row.patch_status == "selector_patch_artifact_recorded"
    assert result["patch_artifact_profile"]["patch_storage_key_hash_prefix"]
    assert "patch_storage_key" not in result["patch_artifact_profile"]
    dumped = json.dumps(result)
    assert "selector-patches/crawler-41/request-992/patch.json" not in dumped
    assert "main>" not in dumped
    assert result["artifact_policy"]["patch_storage_key_returned"] is False


def test_record_selector_drift_selector_patch_artifact_blocks_non_planned_request() -> None:
    service = GeneratedSiteCrawlerService()
    request = GeneratedSiteCrawlerSelectorMaterializationRequest(
        id=993,
        request_key="u" * 64,
        proposal_id=981,
        approval_id=951,
        trial_id=902,
        request_id=756,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        materialization_kind="manual_selector_materialization",
        materialization_status="pending",
        attempt_count=0,
        max_attempts=3,
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        request_json={},
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_materialization_requests=[request],
    )

    result = service.record_selector_drift_selector_patch_artifact(
        db,
        materialization_request_id=993,
        patch_storage_key="selector-patches/crawler-41/request-993/patch.json",
        patch_digest="sha256:" + ("b" * 64),
        patch_size_bytes=256,
    )

    assert result["patch_status"] == "blocked_materialization_plan_not_recorded"
    assert request.materialization_status == "pending"
    rows = [row for row in db.added if isinstance(row, GeneratedSiteCrawlerSelectorPatchArtifact)]
    assert rows[0].patch_status == "blocked_materialization_plan_not_recorded"


def test_verify_selector_drift_selector_patch_artifact_reads_and_verifies_private_patch(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    patch_payload = {
        "profile": "generated-site-crawler-selector-patch-v1",
        "field_name_hash_prefix": field_hash,
        "selector_hash_prefix": selector_hash,
        "operations": [
            {
                "op": "replace_selector",
                "field_name_hash_prefix": field_hash,
                "selector_hash_prefix": selector_hash,
                "selector": "main.article > p",
            }
        ],
    }
    patch_bytes = json.dumps(patch_payload, sort_keys=True).encode("utf-8")
    storage = _FakePayloadStorage()
    storage.objects["selector-patches/crawler-41/request-992/patch.json"] = patch_bytes
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=994,
        patch_artifact_key="v" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_artifact_recorded",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-992/patch.json",
        patch_digest="sha256:" + hashlib.sha256(patch_bytes).hexdigest(),
        patch_size_bytes=len(patch_bytes),
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={"patch_storage_key_returned": False},
        verification_status="unverified",
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.verify_selector_drift_selector_patch_artifact(db, patch_artifact_id=994, max_patch_bytes=4096)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-artifact-verification-v1"
    assert result["verification_status"] == "verified_selector_patch_artifact"
    assert result["verification"]["digest_verified"] is True
    assert result["verification"]["size_verified"] is True
    assert result["verification"]["schema_verified"] is True
    assert result["verification"]["field_selector_hash_verified"] is True
    assert artifact.patch_status == "selector_patch_artifact_verified"
    assert artifact.verification_status == "verified_selector_patch_artifact"
    assert artifact.verification_json["patch_operation_count"] == 1
    dumped = json.dumps(result)
    assert "selector-patches/crawler-41/request-992/patch.json" not in dumped
    assert "main.article > p" not in dumped
    assert result["verification_policy"]["raw_selector_patch_artifact_returned"] is False


def test_verify_selector_drift_selector_patch_artifact_blocks_digest_mismatch(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    patch_bytes = json.dumps(
        {
            "profile": "generated-site-crawler-selector-patch-v1",
            "field_name_hash_prefix": field_hash,
            "selector_hash_prefix": selector_hash,
        }
    ).encode("utf-8")
    storage = _FakePayloadStorage()
    storage.objects["selector-patches/crawler-41/request-995/patch.json"] = patch_bytes
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=995,
        patch_artifact_key="w" * 64,
        materialization_request_id=993,
        proposal_id=981,
        approval_id=951,
        trial_id=902,
        request_id=756,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_artifact_recorded",
        materialization_kind="manual_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-995/patch.json",
        patch_digest="sha256:" + ("0" * 64),
        patch_size_bytes=len(patch_bytes),
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="unverified",
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.verify_selector_drift_selector_patch_artifact(db, patch_artifact_id=995, max_patch_bytes=4096)

    assert result["verification_status"] == "blocked_selector_patch_artifact_verification_failed"
    assert result["verification"]["digest_verified"] is False
    assert "patch_digest_mismatch" in result["verification"]["findings"]
    assert artifact.patch_status == "selector_patch_artifact_recorded"


def test_apply_selector_drift_selector_patch_artifact_updates_crawler_schema(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    patch_payload = {
        "profile": "generated-site-crawler-selector-patch-v1",
        "field_name_hash_prefix": field_hash,
        "selector_hash_prefix": selector_hash,
        "selector_version": "selector-v3",
        "operations": [
            {
                "op": "replace_selector",
                "field_name": "body",
                "field_name_hash_prefix": field_hash,
                "selector_hash_prefix": selector_hash,
                "selector": "main.article > p",
            }
        ],
    }
    patch_bytes = json.dumps(patch_payload, sort_keys=True).encode("utf-8")
    storage = _FakePayloadStorage()
    storage.objects["selector-patches/crawler-41/request-996/patch.json"] = patch_bytes
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article"}],
            "selectors": {"body": "article"},
        }
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=996,
        patch_artifact_key="x" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_artifact_verified",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-996/patch.json",
        patch_digest="sha256:" + hashlib.sha256(patch_bytes).hexdigest(),
        patch_size_bytes=len(patch_bytes),
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.apply_selector_drift_selector_patch_artifact(db, patch_artifact_id=996, max_patch_bytes=4096)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-apply-v1"
    assert result["application_status"] == "applied_selector_patch_to_crawler_schema"
    assert result["application"]["applied_operation_count"] == 1
    assert artifact.patch_status == "selector_patch_applied_to_crawler_schema"
    assert artifact.application_status == "applied_selector_patch_to_crawler_schema"
    assert crawler.field_schema_json["selectors"]["body"] == "main.article > p"
    assert crawler.field_schema_json["fields"][0]["selector"] == "main.article > p"
    assert crawler.field_schema_json["selector_version"] == "selector-v3"
    dumped = json.dumps(result)
    assert "main.article > p" not in dumped
    assert "selector-patches/crawler-41/request-996/patch.json" not in dumped
    assert result["application_policy"]["crawler_field_schema_updated"] is True


def test_apply_selector_drift_selector_patch_artifact_blocks_unverified_patch(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    storage = _FakePayloadStorage()
    storage.objects["selector-patches/crawler-41/request-997/patch.json"] = b"{}"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article"}],
            "selectors": {"body": "article"},
        }
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=997,
        patch_artifact_key="y" * 64,
        materialization_request_id=993,
        proposal_id=981,
        approval_id=951,
        trial_id=902,
        request_id=756,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_artifact_recorded",
        materialization_kind="manual_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-997/patch.json",
        patch_digest="sha256:" + hashlib.sha256(b"{}").hexdigest(),
        patch_size_bytes=2,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="unverified",
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.apply_selector_drift_selector_patch_artifact(db, patch_artifact_id=997, max_patch_bytes=4096)

    assert result["application_status"] == "blocked_selector_patch_artifact_not_verified"
    assert crawler.field_schema_json["selectors"]["body"] == "article"
    assert artifact.patch_status == "selector_patch_artifact_recorded"


def test_rollback_selector_drift_selector_patch_artifact_restores_previous_schema(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    patch_payload = {
        "profile": "generated-site-crawler-selector-patch-v1",
        "field_name_hash_prefix": field_hash,
        "selector_hash_prefix": selector_hash,
        "selector_version": "selector-v3",
        "operations": [
            {
                "op": "replace_selector",
                "field_name": "body",
                "field_name_hash_prefix": field_hash,
                "selector_hash_prefix": selector_hash,
                "selector": "main.article > p",
            }
        ],
    }
    patch_bytes = json.dumps(patch_payload, sort_keys=True).encode("utf-8")
    storage = _FakePayloadStorage()
    storage.objects["selector-patches/crawler-41/request-1006/patch.json"] = patch_bytes
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v1",
            "fields": [{"name": "body", "selector": "article"}],
            "selectors": {"body": "article"},
        }
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1006,
        patch_artifact_key="8" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_artifact_verified",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1006/patch.json",
        patch_digest="sha256:" + hashlib.sha256(patch_bytes).hexdigest(),
        patch_size_bytes=len(patch_bytes),
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    apply_result = service.apply_selector_drift_selector_patch_artifact(db, patch_artifact_id=1006, max_patch_bytes=4096)
    assert apply_result["application_status"] == "applied_selector_patch_to_crawler_schema"
    assert "rollback_private_json" in artifact.application_json
    assert "rollback_private_json" not in apply_result["application"]

    result = service.rollback_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=1006,
        reviewer_id="selector-reviewer@example.test",
        rollback_reason="post promotion regression",
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-rollback-v1"
    assert result["rollback_status"] == "rolled_back_selector_patch"
    assert artifact.patch_status == "selector_patch_rolled_back"
    assert artifact.rollback_status == "rolled_back_selector_patch"
    assert crawler.field_schema_json["selectors"]["body"] == "article"
    assert crawler.field_schema_json["selector_version"] == "selector-v1"
    dumped = json.dumps(result)
    assert "main.article > p" not in dumped
    assert "article" not in dumped
    assert "selector-reviewer@example.test" not in dumped
    assert "post promotion regression" not in dumped
    assert result["rollback_policy"]["crawler_field_schema_restored"] is True


def test_rollback_selector_drift_selector_patch_artifact_blocks_schema_hash_mismatch() -> None:
    service = GeneratedSiteCrawlerService()
    previous_schema = {
        "schema_version": "schema-v2",
        "selector_version": "selector-v1",
        "fields": [{"name": "body", "selector": "article"}],
        "selectors": {"body": "article"},
    }
    applied_schema = {
        **previous_schema,
        "selector_version": "selector-v3",
        "selectors": {"body": "main.article > p"},
        "fields": [{"name": "body", "selector": "main.article > p"}],
    }
    crawler = _active_payload_crawler(
        field_schema_json={
            **applied_schema,
            "selector_version": "manual-edit-after-patch",
        }
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1007,
        patch_artifact_key="9" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1007/patch.json",
        patch_digest="sha256:" + ("2" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        application_json={
            "application_status": "applied_selector_patch_to_crawler_schema",
            "updated_schema_hash_prefix": generated_site_crawlers_module._schema_hash_prefix(applied_schema),
            "rollback_private_json": {
                "previous_field_schema_json": previous_schema,
                "previous_schema_hash_prefix": generated_site_crawlers_module._schema_hash_prefix(previous_schema),
            },
        },
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.rollback_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=1007,
        reviewer_id="selector-reviewer@example.test",
    )

    assert result["rollback_status"] == "blocked_selector_patch_rollback"
    assert "current_schema_hash_mismatch" in result["rollback"]["findings"]
    assert artifact.patch_status == "selector_patch_promoted"
    assert crawler.field_schema_json["selector_version"] == "manual-edit-after-patch"


def test_rollback_selector_drift_selector_patch_artifact_blocks_missing_private_snapshot() -> None:
    service = GeneratedSiteCrawlerService()
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v3",
            "fields": [{"name": "body", "selector": "main.article > p"}],
            "selectors": {"body": "main.article > p"},
        }
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1008,
        patch_artifact_key="a" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1008/patch.json",
        patch_digest="sha256:" + ("3" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        application_json={
            "application_status": "applied_selector_patch_to_crawler_schema",
            "updated_schema_hash_prefix": generated_site_crawlers_module._schema_hash_prefix(crawler.field_schema_json),
        },
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.rollback_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=1008,
        reviewer_id="selector-reviewer@example.test",
    )

    assert result["rollback_status"] == "blocked_selector_patch_rollback"
    assert "private_previous_schema_snapshot_missing" in result["rollback"]["findings"]
    assert artifact.patch_status == "selector_patch_applied_to_crawler_schema"
    assert crawler.field_schema_json["selector_version"] == "selector-v3"


def test_selector_patch_health_rollback_controller_recommends_on_critical_quality_alert() -> None:
    service = GeneratedSiteCrawlerService()
    previous_schema = {
        "schema_version": "schema-v2",
        "selector_version": "selector-v1",
        "fields": [{"name": "body", "selector": "article"}],
        "selectors": {"body": "article"},
    }
    applied_schema = {
        "schema_version": "schema-v2",
        "selector_version": "selector-v3",
        "fields": [{"name": "body", "selector": "main.article > p"}],
        "selectors": {"body": "main.article > p"},
    }
    crawler = _active_payload_crawler(
        field_schema_json=applied_schema,
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1009,
        patch_artifact_key="b" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1009/patch.json",
        patch_digest="sha256:" + ("4" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        application_json={
            "application_status": "applied_selector_patch_to_crawler_schema",
            "updated_schema_hash_prefix": generated_site_crawlers_module._schema_hash_prefix(applied_schema),
            "rollback_private_json": {
                "previous_field_schema_json": previous_schema,
                "previous_schema_hash_prefix": generated_site_crawlers_module._schema_hash_prefix(previous_schema),
            },
        },
    )
    rejected_payloads = []
    for index in range(3):
        row = GeneratedSiteCrawlerPayload(
            id=730 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"health-rollback-rejected-{index}",
            payload_storage_key=None,
            payload_digest="sha256:" + (str(index + 4) * 64),
            payload_size_bytes=120,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="rejected",
            decision_reason="payload_size_exceeds_policy",
            template_noise_ratio=0.6,
            schema_version="schema-v1",
            selector_version=None,
            storage_policy_json=crawler.storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 10, index, tzinfo=UTC)
        rejected_payloads.append(row)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=rejected_payloads,
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_health_rollback_controller(
        db,
        crawler_id=41,
        apply=False,
        limit=10,
        min_payload_count=3,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-health-rollback-controller-v1"
    assert result["quality_alert_status"] == "critical"
    assert result["controller_decision"] == "rollback_recommended"
    assert artifact.patch_status == "selector_patch_promoted"
    assert crawler.field_schema_json["selector_version"] == "selector-v3"
    dumped = json.dumps(result)
    assert "main.article > p" not in dumped
    assert "article" not in dumped
    assert "selector-patches/crawler-41/request-1009/patch.json" not in dumped
    assert result["controller_policy"]["explicit_apply_required"] is True


def test_selector_patch_health_rollback_controller_applies_hash_guarded_rollback() -> None:
    service = GeneratedSiteCrawlerService()
    previous_schema = {
        "schema_version": "schema-v2",
        "selector_version": "selector-v1",
        "fields": [{"name": "body", "selector": "article"}],
        "selectors": {"body": "article"},
    }
    applied_schema = {
        "schema_version": "schema-v2",
        "selector_version": "selector-v3",
        "fields": [{"name": "body", "selector": "main.article > p"}],
        "selectors": {"body": "main.article > p"},
    }
    crawler = _active_payload_crawler(
        field_schema_json=applied_schema,
        quality_slo_json={"max_template_noise_ratio": 0.25},
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1010,
        patch_artifact_key="c" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1010/patch.json",
        patch_digest="sha256:" + ("5" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        application_json={
            "application_status": "applied_selector_patch_to_crawler_schema",
            "updated_schema_hash_prefix": generated_site_crawlers_module._schema_hash_prefix(applied_schema),
            "rollback_private_json": {
                "previous_field_schema_json": previous_schema,
                "previous_schema_hash_prefix": generated_site_crawlers_module._schema_hash_prefix(previous_schema),
            },
        },
    )
    rejected_payloads = []
    for index in range(3):
        row = GeneratedSiteCrawlerPayload(
            id=740 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"health-rollback-apply-{index}",
            payload_storage_key=None,
            payload_digest="sha256:" + (str(index + 6) * 64),
            payload_size_bytes=120,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="rejected",
            decision_reason="payload_size_exceeds_policy",
            template_noise_ratio=0.6,
            schema_version="schema-v1",
            selector_version=None,
            storage_policy_json=crawler.storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 11, index, tzinfo=UTC)
        rejected_payloads.append(row)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=rejected_payloads,
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_health_rollback_controller(
        db,
        crawler_id=41,
        apply=True,
        limit=10,
        min_payload_count=3,
    )

    assert result["controller_decision"] == "rollback_applied"
    assert result["rollback"]["rollback_status"] == "rolled_back_selector_patch"
    assert artifact.patch_status == "selector_patch_rolled_back"
    assert artifact.rollback_status == "rolled_back_selector_patch"
    assert crawler.field_schema_json["selector_version"] == "selector-v1"
    assert crawler.field_schema_json["selectors"]["body"] == "article"
    dumped = json.dumps(result)
    assert "main.article > p" not in dumped
    assert "selector-patches/crawler-41/request-1010/patch.json" not in dumped
    assert result["controller_policy"]["crawler_field_schema_restored"] is True


def test_post_apply_trial_selector_drift_selector_patch_artifact_passes_schema_trial(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    patch_payload = {
        "profile": "generated-site-crawler-selector-patch-v1",
        "field_name_hash_prefix": field_hash,
        "selector_hash_prefix": selector_hash,
        "operations": [
            {
                "op": "replace_selector",
                "field_name": "body",
                "field_name_hash_prefix": field_hash,
                "selector": "main.article > p",
            }
        ],
    }
    patch_bytes = json.dumps(patch_payload, sort_keys=True).encode("utf-8")
    storage = _FakePayloadStorage()
    storage.objects["selector-patches/crawler-41/request-998/patch.json"] = patch_bytes
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v3",
            "fields": [{"name": "body", "selector": "main.article > p"}],
            "selectors": {"body": "main.article > p"},
        }
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=998,
        patch_artifact_key="z" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-998/patch.json",
        patch_digest="sha256:" + hashlib.sha256(patch_bytes).hexdigest(),
        patch_size_bytes=len(patch_bytes),
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.post_apply_trial_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=998,
        max_patch_bytes=4096,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-post-apply-trial-v1"
    assert result["post_apply_trial_status"] == "post_apply_schema_trial_passed"
    assert result["post_apply_trial"]["checked_operation_count"] == 1
    assert result["post_apply_trial"]["matched_operation_count"] == 1
    assert artifact.post_apply_trial_status == "post_apply_schema_trial_passed"
    dumped = json.dumps(result)
    assert "main.article > p" not in dumped
    assert "selector-patches/crawler-41/request-998/patch.json" not in dumped
    assert result["trial_policy"]["source_dom_trial_run"] is False


def test_post_apply_trial_selector_drift_selector_patch_artifact_blocks_unapplied_patch(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    storage = _FakePayloadStorage()
    storage.objects["selector-patches/crawler-41/request-999/patch.json"] = b"{}"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=999,
        patch_artifact_key="1" * 64,
        materialization_request_id=993,
        proposal_id=981,
        approval_id=951,
        trial_id=902,
        request_id=756,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_artifact_verified",
        materialization_kind="manual_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-999/patch.json",
        patch_digest="sha256:" + hashlib.sha256(b"{}").hexdigest(),
        patch_size_bytes=2,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="not_applied",
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.post_apply_trial_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=999,
        max_patch_bytes=4096,
    )

    assert result["post_apply_trial_status"] == "blocked_selector_patch_not_applied"
    assert "selector_patch_not_applied" in result["post_apply_trial"]["findings"]


def test_post_apply_source_trial_selector_drift_selector_patch_artifact_reads_source_dom(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_text = "main.article"
    selector_hash = hashlib.sha256(selector_text.encode("utf-8")).hexdigest()[:16]
    patch_payload = {
        "profile": "generated-site-crawler-selector-patch-v1",
        "field_name_hash_prefix": field_hash,
        "selector_hash_prefix": selector_hash,
        "operations": [
            {
                "op": "replace_selector",
                "field_name": "body",
                "field_name_hash_prefix": field_hash,
                "selector": selector_text,
            }
        ],
    }
    patch_bytes = json.dumps(patch_payload, sort_keys=True).encode("utf-8")
    source_bytes = b"<html><body><main class=\"article\"><p>Useful body text.</p></main></body></html>"
    storage = _FakePayloadStorage()
    storage.objects["selector-patches/crawler-41/request-1000/patch.json"] = patch_bytes
    storage.objects["get-artifacts/selector-source.html"] = source_bytes
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v3",
            "fields": [{"name": "body", "selector": selector_text}],
            "selectors": {"body": selector_text},
        }
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1000,
        patch_artifact_key="2" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1000/patch.json",
        patch_digest="sha256:" + hashlib.sha256(patch_bytes).hexdigest(),
        patch_size_bytes=len(patch_bytes),
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_trial_status="post_apply_schema_trial_passed",
    )
    payload = GeneratedSiteCrawlerPayload(
        id=722,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="source-trial-one",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/source-trial.json",
        payload_digest="sha256:" + ("a" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        source_capture_kind="get",
        source_capture_id=9101,
        storage_policy_json=crawler.storage_policy_json,
    )
    source_artifact = GetArtifact(
        id=9101,
        storage_path="get-artifacts/selector-source.html",
        content_hash=hashlib.sha256(source_bytes).hexdigest(),
        size_bytes=len(source_bytes),
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=[payload],
        existing_selector_patch_artifacts=[artifact],
        get_artifacts=[source_artifact],
    )

    result = service.post_apply_source_trial_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=1000,
        limit=5,
        max_source_bytes=4096,
        max_patch_bytes=4096,
        min_success_rate=0.8,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-post-apply-source-trial-v1"
    assert result["post_apply_source_trial_status"] == "post_apply_source_dom_trial_passed"
    assert result["post_apply_source_trial"]["source_evidence"]["source_artifact_read_count"] == 1
    assert result["post_apply_source_trial"]["candidate_profiles"][0]["candidate_success_rate"] == 1.0
    assert artifact.post_apply_source_trial_status == "post_apply_source_dom_trial_passed"
    dumped = json.dumps(result)
    assert selector_text not in dumped
    assert "Useful body text" not in dumped
    assert "get-artifacts/selector-source.html" not in dumped
    assert result["trial_policy"]["source_dom_trial_run"] is True
    assert result["trial_policy"]["live_payload_trial_run"] is False


def test_post_apply_source_trial_selector_drift_selector_patch_artifact_blocks_schema_trial_failure(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    storage = _FakePayloadStorage()
    storage.objects["selector-patches/crawler-41/request-1001/patch.json"] = b"{}"
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1001,
        patch_artifact_key="3" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1001/patch.json",
        patch_digest="sha256:" + hashlib.sha256(b"{}").hexdigest(),
        patch_size_bytes=2,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_trial_status="post_apply_schema_trial_failed",
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.post_apply_source_trial_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=1001,
        max_source_bytes=4096,
        max_patch_bytes=4096,
    )

    assert result["post_apply_source_trial_status"] == "blocked_schema_post_apply_trial_not_passed"
    assert "schema_post_apply_trial_not_passed" in result["post_apply_source_trial"]["findings"]
    assert artifact.post_apply_source_trial_status == "blocked_schema_post_apply_trial_not_passed"


def test_post_apply_live_payload_trial_selector_drift_selector_patch_artifact_dry_runs_extraction(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    source_bytes = (
        b"<html><body><article>"
        b"<h1 class=\"headline\">Schema title</h1>"
        b"<p data-role=\"summary\">Precise summary text.</p>"
        b"</article></body></html>"
    )
    storage = _FakePayloadStorage()
    storage.objects["get-artifacts/live-payload-source.html"] = source_bytes
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    crawler = _active_payload_crawler(
        field_schema_json={
            "schema_version": "schema-v2",
            "selector_version": "selector-v3",
            "fields": [
                {"name": "title", "selector": "h1.headline"},
                {"name": "summary", "selector": "p[data-role=summary]"},
            ],
        }
    )
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1002,
        patch_artifact_key="4" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1002/patch.json",
        patch_digest="sha256:" + ("c" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_trial_status="post_apply_schema_trial_passed",
        post_apply_source_trial_status="post_apply_source_dom_trial_passed",
    )
    payload = GeneratedSiteCrawlerPayload(
        id=723,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        idempotency_key="live-trial-one",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/live-trial.json",
        payload_digest="sha256:" + ("d" * 64),
        payload_size_bytes=100,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        payload_storage_backend="artifact_storage",
        payload_hash_algorithm="sha256",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        source_capture_kind="get",
        source_capture_id=9102,
        storage_policy_json=crawler.storage_policy_json,
    )
    source_artifact = GetArtifact(
        id=9102,
        storage_path="get-artifacts/live-payload-source.html",
        content_hash=hashlib.sha256(source_bytes).hexdigest(),
        size_bytes=len(source_bytes),
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_payloads=[payload],
        existing_selector_patch_artifacts=[artifact],
        get_artifacts=[source_artifact],
    )

    result = service.post_apply_live_payload_trial_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=1002,
        limit=5,
        max_source_bytes=4096,
        max_text_chars=2048,
        min_field_coverage_ratio=0.8,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-post-apply-live-payload-trial-v1"
    assert result["post_apply_live_trial_status"] == "post_apply_live_payload_trial_passed"
    trial = result["post_apply_live_trial"]
    assert trial["source_artifact_read_count"] == 1
    assert trial["extracted_payload_count"] == 1
    assert trial["field_count_total"] == 2
    assert trial["matched_field_count_total"] == 2
    assert trial["min_field_coverage_ratio_observed"] == 1.0
    assert trial["payload_writer_called"] is False
    assert artifact.post_apply_live_trial_status == "post_apply_live_payload_trial_passed"
    dumped = json.dumps(result)
    assert "Schema title" not in dumped
    assert "Precise summary text." not in dumped
    assert "h1.headline" not in dumped
    assert "get-artifacts/live-payload-source.html" not in dumped
    assert result["trial_policy"]["payload_writer_called"] is False


def test_post_apply_live_payload_trial_selector_drift_selector_patch_artifact_blocks_source_trial_failure() -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1003,
        patch_artifact_key="5" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1003/patch.json",
        patch_digest="sha256:" + ("e" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_trial_status="post_apply_schema_trial_passed",
        post_apply_source_trial_status="post_apply_source_dom_trial_failed",
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.post_apply_live_payload_trial_selector_drift_selector_patch_artifact(
        db,
        patch_artifact_id=1003,
        max_source_bytes=4096,
        max_text_chars=2048,
    )

    assert result["post_apply_live_trial_status"] == "blocked_source_dom_post_apply_trial_not_passed"
    assert "source_dom_post_apply_trial_not_passed" in result["post_apply_live_trial"]["findings"]
    assert artifact.post_apply_live_trial_status == "blocked_source_dom_post_apply_trial_not_passed"


def test_review_selector_drift_selector_patch_promotion_approves_after_live_trial() -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1004,
        patch_artifact_key="6" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1004/patch.json",
        patch_digest="sha256:" + ("f" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_trial_status="post_apply_schema_trial_passed",
        post_apply_source_trial_status="post_apply_source_dom_trial_passed",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.review_selector_drift_selector_patch_promotion(
        db,
        patch_artifact_id=1004,
        decision="approve",
        reviewer_id="selector-reviewer@example.test",
        review_note="safe to promote selector patch",
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-promotion-review-v1"
    assert result["promotion_status"] == "approved_for_selector_patch_promotion"
    assert artifact.patch_status == "selector_patch_promoted"
    assert artifact.promotion_status == "approved_for_selector_patch_promotion"
    assert artifact.promotion_json["selector_patch_promoted"] is True
    dumped = json.dumps(result)
    assert "selector-reviewer@example.test" not in dumped
    assert "safe to promote" not in dumped
    assert result["promotion_policy"]["reviewer_id_returned"] is False
    assert result["promotion_policy"]["review_note_returned"] is False


def test_review_selector_drift_selector_patch_promotion_blocks_without_live_trial() -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1005,
        patch_artifact_key="7" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1005/patch.json",
        patch_digest="sha256:" + ("1" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_failed",
    )
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.review_selector_drift_selector_patch_promotion(
        db,
        patch_artifact_id=1005,
        decision="approve",
        reviewer_id="selector-reviewer@example.test",
    )

    assert result["promotion_status"] == "blocked_live_payload_trial_not_passed"
    assert artifact.patch_status == "selector_patch_applied_to_crawler_schema"
    assert "live_payload_trial_not_passed" in result["promotion"]["findings"]


def test_selector_patch_post_apply_promotion_and_rollback_skip_removed_ledger_for_real_session(monkeypatch) -> None:
    service = GeneratedSiteCrawlerService()
    storage = _FakePayloadStorage()
    monkeypatch.setattr(generated_site_crawlers_module, "build_artifact_storage", lambda: storage)
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        schema_trial = service.post_apply_trial_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=998,
            max_patch_bytes=4096,
        )

        assert schema_trial["post_apply_trial_status"] == "skipped_removed_ledger"
        assert schema_trial["ledger_table"] is None
        assert schema_trial["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert schema_trial["removed_ledger_table_query"] is False
        assert schema_trial["trial_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in schema_trial["limitations"]

        source_trial = service.post_apply_source_trial_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=999,
            limit=10,
            max_source_bytes=4096,
            max_patch_bytes=4096,
            min_success_rate=0.5,
        )

        assert source_trial["post_apply_source_trial_status"] == "skipped_removed_ledger"
        assert source_trial["ledger_table"] is None
        assert source_trial["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert source_trial["removed_ledger_table_query"] is False
        assert source_trial["trial_policy"]["source_capture_bytes_read"] is False
        assert source_trial["trial_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in source_trial["limitations"]

        live_trial = service.post_apply_live_payload_trial_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=1001,
            limit=10,
            max_source_bytes=4096,
            max_text_chars=2048,
            min_field_coverage_ratio=0.5,
        )

        assert live_trial["post_apply_live_trial_status"] == "skipped_removed_ledger"
        assert live_trial["ledger_table"] is None
        assert live_trial["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert live_trial["removed_ledger_table_query"] is False
        assert live_trial["trial_policy"]["payload_writer_called"] is False
        assert live_trial["trial_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in live_trial["limitations"]

        promotion = service.review_selector_drift_selector_patch_promotion(
            db,
            patch_artifact_id=1004,
            decision="approve",
            reviewer_id="selector-reviewer@example.test",
            review_note="promote after live trial",
        )

        assert promotion["promotion_status"] == "not_persisted_removed_ledger"
        assert promotion["ledger_table"] is None
        assert promotion["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert promotion["removed_ledger_table_query"] is False
        assert promotion["promotion_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in promotion["limitations"]
        dumped_promotion = json.dumps(promotion, sort_keys=True)
        assert "selector-reviewer@example.test" not in dumped_promotion
        assert "promote after live trial" not in dumped_promotion

        rollback = service.rollback_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=1006,
            reviewer_id="selector-reviewer@example.test",
            rollback_reason="post promotion regression",
        )

        assert rollback["rollback_status"] == "skipped_removed_ledger"
        assert rollback["ledger_table"] is None
        assert rollback["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert rollback["removed_ledger_table_query"] is False
        assert rollback["rollback_policy"]["crawler_field_schema_restored"] is False
        assert rollback["rollback_policy"]["removed_ledger_table_query"] is False
        assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in rollback["limitations"]
        dumped_rollback = json.dumps(rollback, sort_keys=True)
        assert "selector-reviewer@example.test" not in dumped_rollback
        assert "post promotion regression" not in dumped_rollback
        assert storage.objects == {}
        assert storage.put_calls == []
    finally:
        db.close()
        engine.dispose()


def test_selector_patch_holdout_profile_reports_ready_without_leaking_private_fields() -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    applied_at = datetime(2026, 5, 24, 10, 0, tzinfo=UTC)
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1007,
        patch_artifact_key="8" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1007/patch.json",
        patch_digest="sha256:" + ("2" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        applied_at=applied_at,
        post_apply_trial_status="post_apply_schema_trial_passed",
        post_apply_source_trial_status="post_apply_source_dom_trial_passed",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
    )
    payloads = []
    for index in range(3):
        row = GeneratedSiteCrawlerPayload(
            id=800 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"holdout-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/private-{index}.json",
            payload_digest="sha256:" + hashlib.sha256(f"payload-{index}".encode()).hexdigest(),
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            source_capture_kind="get",
            source_capture_id=9100 + index,
            schema_version="schema-v2",
            selector_version="selector-v2",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 11 + index, 0, tzinfo=UTC)
        payloads.append(row)
    db = _PayloadDb(
        crawler=_active_payload_crawler(
            field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"}
        ),
        run=_generated_run(),
        existing_payloads=payloads,
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_holdout_profile(
        db,
        crawler_id=41,
        limit=10,
        min_holdout_payload_count=3,
        max_rejected_payload_rate=0.2,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-holdout-profile-v1"
    assert result["holdout_status"] == "holdout_ready_for_promotion_review"
    assert result["holdout_status_counts"]["holdout_ready_for_promotion_review"] == 1
    patch_profile = result["patch_profiles"][0]
    assert patch_profile["holdout_payload_count"] == 3
    assert patch_profile["storage_decision_counts"] == {"stored": 3}
    assert patch_profile["raw_selector_returned"] is False
    assert result["experiment_policy"]["automatic_promotion"] is False
    dumped = json.dumps(result)
    assert "selector-patches/crawler-41/request-1007/patch.json" not in dumped
    assert "generated-site-crawler-payloads/crawler-41/private" not in dumped


def test_selector_patch_holdout_profile_flags_regression_risk() -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1008,
        patch_artifact_key="9" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1008/patch.json",
        patch_digest="sha256:" + ("3" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        applied_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC),
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
    )
    payloads = []
    for index, decision in enumerate(("stored", "rejected", "rejected")):
        row = GeneratedSiteCrawlerPayload(
            id=820 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"holdout-risk-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/risk-{index}.json",
            payload_digest="sha256:" + hashlib.sha256(f"risk-{index}".encode()).hexdigest(),
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision=decision,
            decision_reason="selector_mismatch" if decision == "rejected" else "stored_single_primary_payload",
            source_capture_kind="get",
            source_capture_id=9200 + index,
            schema_version="schema-v2",
            selector_version="selector-v2",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 11 + index, 0, tzinfo=UTC)
        payloads.append(row)
    db = _PayloadDb(
        crawler=_active_payload_crawler(),
        run=_generated_run(),
        existing_payloads=payloads,
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_holdout_profile(
        db,
        crawler_id=41,
        limit=10,
        min_holdout_payload_count=3,
        max_rejected_payload_rate=0.2,
    )

    assert result["holdout_status"] == "holdout_regression_risk"
    patch_profile = result["patch_profiles"][0]
    assert patch_profile["holdout_status"] == "holdout_regression_risk"
    assert patch_profile["selector_issue_count"] == 2
    assert "rejected_payload_rate_above_threshold" in patch_profile["findings"]


def test_selector_patch_auto_promotion_controller_dry_run_recommends_without_mutation() -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1009,
        patch_artifact_key="a" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1009/patch.json",
        patch_digest="sha256:" + ("4" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        applied_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC),
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
    )
    payloads = []
    for index in range(3):
        row = GeneratedSiteCrawlerPayload(
            id=840 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"auto-promote-dry-run-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/auto-dry-{index}.json",
            payload_digest="sha256:" + hashlib.sha256(f"auto-dry-{index}".encode()).hexdigest(),
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            schema_version="schema-v2",
            selector_version="selector-v2",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 11 + index, 0, tzinfo=UTC)
        payloads.append(row)
    db = _PayloadDb(
        crawler=_active_payload_crawler(
            field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"}
        ),
        run=_generated_run(),
        existing_payloads=payloads,
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_auto_promotion_controller(
        db,
        crawler_id=41,
        apply=False,
        limit=10,
        min_holdout_payload_count=3,
    )

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-auto-promotion-controller-v1"
    assert result["controller_decision"] == "promotion_recommended"
    assert result["promoted_patch_artifact_count"] == 0
    assert result["candidate_patch_profile"]["patch_artifact_id"] == 1009
    assert artifact.patch_status == "selector_patch_applied_to_crawler_schema"
    assert artifact.promotion_status is None
    dumped = json.dumps(result)
    assert "selector-patches/crawler-41/request-1009/patch.json" not in dumped
    assert "generated-site-crawler-payloads/crawler-41/auto-dry" not in dumped


def test_selector_patch_auto_promotion_controller_apply_promotes_ready_patch() -> None:
    service = GeneratedSiteCrawlerService()
    field_hash = hashlib.sha256(b"body").hexdigest()[:16]
    selector_hash = hashlib.sha256(b"main").hexdigest()[:16]
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1010,
        patch_artifact_key="b" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1010/patch.json",
        patch_digest="sha256:" + ("5" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=field_hash,
        selector_hash_prefix=selector_hash,
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        applied_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC),
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
    )
    payloads = []
    for index in range(3):
        row = GeneratedSiteCrawlerPayload(
            id=860 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"auto-promote-apply-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/auto-apply-{index}.json",
            payload_digest="sha256:" + hashlib.sha256(f"auto-apply-{index}".encode()).hexdigest(),
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision="stored",
            decision_reason="stored_single_primary_payload",
            schema_version="schema-v2",
            selector_version="selector-v2",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 11 + index, 0, tzinfo=UTC)
        payloads.append(row)
    db = _PayloadDb(
        crawler=_active_payload_crawler(
            field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"}
        ),
        run=_generated_run(),
        existing_payloads=payloads,
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_auto_promotion_controller(
        db,
        crawler_id=41,
        apply=True,
        limit=10,
        min_holdout_payload_count=3,
    )

    assert result["controller_decision"] == "promotion_applied"
    assert result["promoted_patch_artifact_count"] == 1
    assert artifact.patch_status == "selector_patch_promoted"
    assert artifact.promotion_status == "approved_for_selector_patch_promotion"
    assert artifact.promotion_json["auto_promotion_controller"] is True
    dumped = json.dumps(result)
    assert "holdout profile met auto promotion policy" not in dumped
    assert result["promotion_policy"]["explicit_apply_required"] is True


def test_selector_patch_auto_promotion_controller_blocks_regression_risk() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1011,
        patch_artifact_key="c" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1011/patch.json",
        patch_digest="sha256:" + ("6" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        applied_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC),
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
    )
    payloads = []
    for index, decision in enumerate(("stored", "rejected", "rejected")):
        row = GeneratedSiteCrawlerPayload(
            id=880 + index,
            site_crawler_id=41,
            generated_run_id=30,
            script_id=12,
            idempotency_key=f"auto-promote-risk-{index}",
            payload_storage_key=f"generated-site-crawler-payloads/crawler-41/auto-risk-{index}.json",
            payload_digest="sha256:" + hashlib.sha256(f"auto-risk-{index}".encode()).hexdigest(),
            payload_size_bytes=100,
            payload_content_type="application/json",
            payload_kind="ai_useful_payload",
            payload_role="primary",
            payload_storage_backend="artifact_storage",
            payload_hash_algorithm="sha256",
            storage_decision=decision,
            decision_reason="selector_mismatch" if decision == "rejected" else "stored_single_primary_payload",
            schema_version="schema-v2",
            selector_version="selector-v2",
            storage_policy_json=_active_payload_crawler().storage_policy_json,
        )
        row.created_at = datetime(2026, 5, 24, 11 + index, 0, tzinfo=UTC)
        payloads.append(row)
    db = _PayloadDb(
        crawler=_active_payload_crawler(
            field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"}
        ),
        run=_generated_run(),
        existing_payloads=payloads,
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_auto_promotion_controller(
        db,
        crawler_id=41,
        apply=True,
        limit=10,
        min_holdout_payload_count=3,
    )

    assert result["controller_decision"] == "no_promotable_selector_patch"
    assert result["promoted_patch_artifact_count"] == 0
    assert artifact.patch_status == "selector_patch_applied_to_crawler_schema"
    assert artifact.promotion_status is None


def test_selector_patch_registry_promotion_controller_dry_run_recommends_without_metadata_write() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1012,
        patch_artifact_key="d" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1012/patch.json",
        patch_digest="sha256:" + ("7" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={"owner_note": "keep"},
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=False)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-registry-promotion-controller-v1"
    assert result["controller_decision"] == "registry_promotion_recommended"
    assert result["registry_updated_count"] == 0
    assert crawler.metadata_json == {"owner_note": "keep"}
    assert "selector_patch_last_promoted" not in crawler.field_schema_json
    dumped = json.dumps(result)
    assert "selector-patches/crawler-41/request-1012/patch.json" not in dumped
    assert result["registry_promotion_policy"]["updates_script_registry"] is False


def test_selector_patch_registry_promotion_controller_apply_writes_metadata_checkpoint() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1013,
        patch_artifact_key="e" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1013/patch.json",
        patch_digest="sha256:" + ("8" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={"owner_note": "keep"},
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)

    assert result["controller_decision"] == "registry_promotion_applied"
    assert result["registry_updated_count"] == 1
    assert crawler.metadata_json["owner_note"] == "keep"
    registry_record = crawler.metadata_json["selector_patch_registry_promotion"]
    assert registry_record["registry_metadata_written"] is True
    assert registry_record["patch_digest_prefix"] == "8888888888888888"
    assert crawler.field_schema_json["selector_patch_last_promoted"]["patch_digest_prefix"] == "8888888888888888"
    assert crawler.field_schema_json["selector_patch_last_promoted"]["raw_selector_returned"] is False
    assert db.committed is True
    dumped = json.dumps({"result": result, "metadata": crawler.metadata_json, "schema": crawler.field_schema_json})
    assert "selector-patches/crawler-41/request-1013/patch.json" not in dumped
    assert "main.article" not in dumped


def test_selector_patch_registry_promotion_controller_blocks_unpromoted_patch() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1014,
        patch_artifact_key="f" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_applied_to_crawler_schema",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1014/patch.json",
        patch_digest="sha256:" + ("9" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="not_reviewed",
    )
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
    )

    result = service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)

    assert result["controller_decision"] == "no_promoted_selector_patch"
    assert result["registry_updated_count"] == 0
    assert "selector_patch_registry_promotion" not in crawler.metadata_json
    assert "selector_patch_last_promoted" not in crawler.field_schema_json


def test_selector_patch_script_registry_activation_controller_dry_run_recommends_without_mutation() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1015,
        patch_artifact_key="a" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1015/patch.json",
        patch_digest="sha256:" + ("a" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.TRIAL, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)
    db.committed = False

    result = service.selector_patch_script_registry_activation_controller(db, crawler_id=41, apply=False)

    assert result["profile"] == (
        "generated-site-crawler-selector-drift-selector-patch-script-registry-activation-controller-v1"
    )
    assert result["controller_decision"] == "script_registry_activation_recommended"
    assert result["script_registry_updated_count"] == 0
    assert script.status == ScriptStatus.TRIAL
    assert script.reviewed_at is None
    assert db.committed is False
    dumped = json.dumps(result)
    assert "/private/generated.py" not in dumped
    assert "selector-patches/crawler-41/request-1015/patch.json" not in dumped


def test_selector_patch_script_registry_activation_controller_apply_activates_script_registry() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1016,
        patch_artifact_key="b" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1016/patch.json",
        patch_digest="sha256:" + ("b" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.VALIDATED, is_active=False)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)
    db.committed = False

    result = service.selector_patch_script_registry_activation_controller(db, crawler_id=41, apply=True)

    assert result["controller_decision"] == "script_registry_activation_applied"
    assert result["script_registry_updated_count"] == 1
    assert script.status == ScriptStatus.ACTIVE
    assert script.is_active is True
    assert script.reviewed_at is not None
    assert script.review_note == "selector_patch_script_registry_activation:bbbbbbbbbbbbbbbb"
    assert result["script_registry_activation_policy"]["updates_script_registry"] is True
    assert result["script_registry_activation_policy"]["updates_script_source"] is False
    assert result["script_registry_activation_policy"]["changes_crawler_deployment_status"] is False
    assert db.committed is True
    dumped = json.dumps(result)
    assert "/private/generated.py" not in dumped
    assert "selector-patches/crawler-41/request-1016/patch.json" not in dumped


def test_selector_patch_script_registry_activation_controller_requires_registry_checkpoint() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1017,
        patch_artifact_key="c" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1017/patch.json",
        patch_digest="sha256:" + ("c" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.VALIDATED, is_active=False)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )

    result = service.selector_patch_script_registry_activation_controller(db, crawler_id=41, apply=True)

    assert result["controller_decision"] == "registry_checkpoint_required"
    assert result["registry_checkpoint_match"] is False
    assert result["script_registry_updated_count"] == 0
    assert script.status == ScriptStatus.VALIDATED
    assert script.reviewed_at is None


def test_selector_patch_deployment_rollout_controller_dry_run_recommends_without_mutation() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1018,
        patch_artifact_key="d" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1018/patch.json",
        patch_digest="sha256:" + ("d" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        deployment_status="not_deployed",
        schedule_status="inactive",
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.ACTIVE, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)
    db.committed = False

    result = service.selector_patch_deployment_rollout_controller(db, crawler_id=41, apply=False)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-deployment-rollout-controller-v1"
    assert result["controller_decision"] == "deployment_rollout_recommended"
    assert result["deployment_updated_count"] == 0
    assert crawler.deployment_status == "not_deployed"
    assert crawler.schedule_status == "inactive"
    assert db.committed is False
    dumped = json.dumps(result)
    assert "/private/generated.py" not in dumped
    assert "selector-patches/crawler-41/request-1018/patch.json" not in dumped


def test_selector_patch_deployment_rollout_controller_apply_updates_deployment_status_only() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1019,
        patch_artifact_key="1" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1019/patch.json",
        patch_digest="sha256:" + ("1" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        deployment_status="not_deployed",
        schedule_status="inactive",
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.ACTIVE, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)
    db.committed = False

    result = service.selector_patch_deployment_rollout_controller(db, crawler_id=41, apply=True)

    assert result["controller_decision"] == "deployment_rollout_applied"
    assert result["deployment_updated_count"] == 1
    assert crawler.deployment_status == "deployed"
    assert crawler.schedule_status == "inactive"
    assert crawler.metadata_json["selector_patch_deployment_rollout"]["patch_digest_prefix"] == "1111111111111111"
    assert result["deployment_rollout_policy"]["changes_crawler_deployment_status"] is True
    assert result["deployment_rollout_policy"]["changes_crawler_schedule_status"] is False
    assert result["deployment_rollout_policy"]["starts_worker_process"] is False
    assert db.committed is True
    dumped = json.dumps({"result": result, "metadata": crawler.metadata_json})
    assert "/private/generated.py" not in dumped
    assert "selector-patches/crawler-41/request-1019/patch.json" not in dumped


def test_selector_patch_deployment_rollout_controller_requires_active_script_registry() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1020,
        patch_artifact_key="2" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1020/patch.json",
        patch_digest="sha256:" + ("2" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        deployment_status="not_deployed",
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.VALIDATED, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)

    result = service.selector_patch_deployment_rollout_controller(db, crawler_id=41, apply=True)

    assert result["controller_decision"] == "script_registry_activation_required"
    assert result["deployment_updated_count"] == 0
    assert crawler.deployment_status == "not_deployed"


def test_selector_patch_schedule_activation_controller_dry_run_recommends_without_mutation() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1021,
        patch_artifact_key="3" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1021/patch.json",
        patch_digest="sha256:" + ("3" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        deployment_status="deployed",
        schedule_status="inactive",
        next_due_at=None,
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.ACTIVE, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)
    db.committed = False

    result = service.selector_patch_schedule_activation_controller(db, crawler_id=41, apply=False)

    assert result["profile"] == "generated-site-crawler-selector-drift-selector-patch-schedule-activation-controller-v1"
    assert result["controller_decision"] == "schedule_activation_recommended"
    assert result["schedule_updated_count"] == 0
    assert crawler.schedule_status == "inactive"
    assert crawler.next_due_at is None
    assert db.committed is False
    dumped = json.dumps(result)
    assert "/private/generated.py" not in dumped
    assert "selector-patches/crawler-41/request-1021/patch.json" not in dumped


def test_selector_patch_schedule_activation_controller_apply_updates_schedule_status_only() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1022,
        patch_artifact_key="4" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1022/patch.json",
        patch_digest="sha256:" + ("4" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        deployment_status="deployed",
        schedule_status="inactive",
        next_due_at=None,
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.ACTIVE, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)
    db.committed = False

    result = service.selector_patch_schedule_activation_controller(db, crawler_id=41, apply=True)

    assert result["controller_decision"] == "schedule_activation_applied"
    assert result["schedule_updated_count"] == 1
    assert crawler.schedule_status == "active"
    assert crawler.deployment_status == "deployed"
    assert crawler.next_due_at is not None
    assert crawler.metadata_json["selector_patch_schedule_activation"]["patch_digest_prefix"] == "4444444444444444"
    assert crawler.metadata_json["selector_patch_schedule_activation"]["schedule_request_enqueued"] is False
    assert result["schedule_activation_policy"]["enqueues_schedule_request"] is False
    assert result["schedule_activation_policy"]["executes_crawler"] is False
    assert result["schedule_activation_policy"]["starts_worker_process"] is False
    assert db.committed is True
    dumped = json.dumps({"result": result, "metadata": crawler.metadata_json})
    assert "/private/generated.py" not in dumped
    assert "selector-patches/crawler-41/request-1022/patch.json" not in dumped


def test_selector_patch_schedule_activation_controller_requires_deployment_rollout() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1023,
        patch_artifact_key="5" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1023/patch.json",
        patch_digest="sha256:" + ("5" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        deployment_status="not_deployed",
        schedule_status="inactive",
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.ACTIVE, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)

    result = service.selector_patch_schedule_activation_controller(db, crawler_id=41, apply=True)

    assert result["controller_decision"] == "deployment_rollout_required"
    assert result["schedule_updated_count"] == 0
    assert crawler.schedule_status == "inactive"


def test_selector_patch_schedule_request_enqueue_controller_dry_run_recommends_without_insert() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1024,
        patch_artifact_key="6" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1024/patch.json",
        patch_digest="sha256:" + ("6" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        deployment_status="deployed",
        schedule_status="active",
        next_due_at=datetime(2026, 5, 23, 10, 0, tzinfo=UTC),
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.ACTIVE, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)
    db.committed = False

    result = service.selector_patch_schedule_request_enqueue_controller(
        db,
        crawler_id=41,
        apply=False,
        now=datetime(2026, 5, 23, 11, 0, tzinfo=UTC),
    )

    assert result["profile"] == (
        "generated-site-crawler-selector-drift-selector-patch-schedule-request-enqueue-controller-v1"
    )
    assert result["controller_decision"] == "schedule_request_enqueue_recommended"
    assert result["inserted_request_count"] == 0
    assert len(db.requests) == 0
    assert db.committed is False
    assert result["request"]["request_status"] == "would_insert"
    dumped = json.dumps(result)
    assert "/private/generated.py" not in dumped
    assert "selector-patches/crawler-41/request-1024/patch.json" not in dumped


def test_selector_patch_schedule_request_enqueue_controller_apply_inserts_pending_request() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1025,
        patch_artifact_key="7" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1025/patch.json",
        patch_digest="sha256:" + ("7" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        deployment_status="deployed",
        schedule_status="active",
        next_due_at=datetime(2026, 5, 23, 10, 0, tzinfo=UTC),
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.ACTIVE, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)
    db.committed = False

    result = service.selector_patch_schedule_request_enqueue_controller(
        db,
        crawler_id=41,
        apply=True,
        now=datetime(2026, 5, 23, 11, 0, tzinfo=UTC),
    )

    assert result["controller_decision"] == "schedule_request_enqueued"
    assert result["inserted_request_count"] == 1
    assert len(db.requests) == 1
    request = db.requests[0]
    assert request.automation_kind == "schedule"
    assert request.automation_status == "site_crawler_schedule_due"
    assert request.request_status == "pending"
    assert request.trigger == "selector_patch_schedule_activation_next_due_at"
    assert request.request_json["execution_policy"]["launch_crawler"] is False
    assert result["schedule_request_enqueue_policy"]["claims_worker_request"] is False
    assert result["schedule_request_enqueue_policy"]["executes_crawler"] is False
    assert db.committed is True
    dumped = json.dumps(result)
    assert "/private/generated.py" not in dumped
    assert "selector-patches/crawler-41/request-1025/patch.json" not in dumped


def test_selector_patch_schedule_request_enqueue_controller_blocks_not_due() -> None:
    service = GeneratedSiteCrawlerService()
    artifact = GeneratedSiteCrawlerSelectorPatchArtifact(
        id=1026,
        patch_artifact_key="8" * 64,
        materialization_request_id=992,
        proposal_id=980,
        approval_id=950,
        trial_id=901,
        request_id=755,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        patch_status="selector_patch_promoted",
        materialization_kind="generated_spec_selector_materialization",
        patch_storage_key="selector-patches/crawler-41/request-1026/patch.json",
        patch_digest="sha256:" + ("8" * 64),
        patch_size_bytes=128,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
        field_name_hash_prefix=hashlib.sha256(b"body").hexdigest()[:16],
        selector_hash_prefix=hashlib.sha256(b"main").hexdigest()[:16],
        patch_json={},
        verification_status="verified_selector_patch_artifact",
        application_status="applied_selector_patch_to_crawler_schema",
        post_apply_live_trial_status="post_apply_live_payload_trial_passed",
        promotion_status="approved_for_selector_patch_promotion",
    )
    crawler = _active_payload_crawler(
        deployment_status="deployed",
        schedule_status="active",
        next_due_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC),
        field_schema_json={"schema_version": "schema-v2", "selector_version": "selector-v2"},
        metadata_json={},
    )
    script = CrawlerScript(id=12, script_path="/private/generated.py", status=ScriptStatus.ACTIVE, is_active=True)
    db = _PayloadDb(
        crawler=crawler,
        run=_generated_run(),
        existing_selector_patch_artifacts=[artifact],
        script=script,
    )
    service.selector_patch_registry_promotion_controller(db, crawler_id=41, apply=True)

    result = service.selector_patch_schedule_request_enqueue_controller(
        db,
        crawler_id=41,
        apply=True,
        now=datetime(2026, 5, 23, 11, 0, tzinfo=UTC),
    )

    assert result["controller_decision"] == "schedule_request_enqueue_blocked"
    assert "next_due_at_not_due" in result["blockers"]
    assert len(db.requests) == 0


def test_selector_patch_profile_and_rollout_controllers_skip_removed_ledger_for_real_session() -> None:
    service = GeneratedSiteCrawlerService()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        holdout = service.selector_patch_holdout_profile(
            db,
            crawler_id=41,
            limit=10,
            min_holdout_payload_count=3,
            max_rejected_payload_rate=0.2,
            generated_run_id=30,
        )

        assert holdout["holdout_status"] == "skipped_removed_ledger"
        assert holdout["ledger_table"] is None
        assert holdout["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert holdout["removed_ledger_table_query"] is False
        assert holdout["patch_artifact_count"] == 0
        assert holdout["experiment_policy"]["removed_ledger_table_query"] is False

        auto_promotion = service.selector_patch_auto_promotion_controller(
            db,
            crawler_id=41,
            apply=True,
            limit=10,
            min_holdout_payload_count=3,
            max_rejected_payload_rate=0.2,
            generated_run_id=30,
        )

        assert auto_promotion["controller_decision"] == "skipped_removed_ledger"
        assert auto_promotion["promoted_patch_artifact_count"] == 0
        assert auto_promotion["ledger_table"] is None
        assert auto_promotion["removed_ledger_table_query"] is False
        assert auto_promotion["promotion_policy"]["removed_ledger_table_query"] is False

        registry = service.selector_patch_registry_promotion_controller(
            db,
            crawler_id=41,
            apply=True,
            patch_artifact_id=1007,
            limit=10,
        )

        assert registry["controller_decision"] == "skipped_removed_ledger"
        assert registry["registry_updated_count"] == 0
        assert registry["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
        assert registry["removed_ledger_table_query"] is False
        assert registry["registry_promotion_policy"]["removed_ledger_table_query"] is False

        script_activation = service.selector_patch_script_registry_activation_controller(
            db,
            crawler_id=41,
            apply=True,
            patch_artifact_id=1007,
            limit=10,
        )

        assert script_activation["controller_decision"] == "skipped_removed_ledger"
        assert script_activation["script_registry_updated_count"] == 0
        assert script_activation["removed_ledger_table_query"] is False
        assert script_activation["script_registry_activation_policy"]["removed_ledger_table_query"] is False

        rollout = service.selector_patch_deployment_rollout_controller(
            db,
            crawler_id=41,
            apply=True,
            patch_artifact_id=1007,
            limit=10,
        )

        assert rollout["controller_decision"] == "skipped_removed_ledger"
        assert rollout["deployment_updated_count"] == 0
        assert rollout["removed_ledger_table_query"] is False
        assert rollout["deployment_rollout_policy"]["removed_ledger_table_query"] is False

        schedule_activation = service.selector_patch_schedule_activation_controller(
            db,
            crawler_id=41,
            apply=True,
            patch_artifact_id=1007,
            limit=10,
        )

        assert schedule_activation["controller_decision"] == "skipped_removed_ledger"
        assert schedule_activation["schedule_updated_count"] == 0
        assert schedule_activation["removed_ledger_table_query"] is False
        assert schedule_activation["schedule_activation_policy"]["removed_ledger_table_query"] is False

        schedule_request = service.selector_patch_schedule_request_enqueue_controller(
            db,
            crawler_id=41,
            apply=True,
            patch_artifact_id=1007,
            limit=10,
            now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        )

        assert schedule_request["controller_decision"] == "skipped_removed_ledger"
        assert schedule_request["inserted_request_count"] == 0
        assert schedule_request["removed_ledger_table_query"] is False
        assert schedule_request["schedule_request_enqueue_policy"]["removed_ledger_table_query"] is False
        assert "selector_patch_artifact_ledger_removed" in schedule_request["blockers"]

        health = service.selector_patch_health_rollback_controller(
            db,
            crawler_id=41,
            apply=True,
            limit=10,
            min_payload_count=3,
            generated_run_id=30,
        )

        assert health["controller_decision"] == "skipped_removed_ledger"
        assert health["rollback_applied_count"] == 0
        assert health["removed_ledger_table_query"] is False
        assert health["controller_policy"]["crawler_field_schema_restored"] is False
        assert health["controller_policy"]["removed_ledger_table_query"] is False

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
            assert result["ledger_table"] is None
            assert result["removed_table"] == "generated_site_crawler_selector_patch_artifacts"
            assert "generated_site_crawler_selector_patch_artifact_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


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
