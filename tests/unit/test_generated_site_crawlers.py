from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService
from webarchiver.db.models import GeneratedSiteCrawler


def test_list_due_schedule_crawlers_reads_due_crawlers_directly() -> None:
    now = datetime(2026, 5, 30, 12, tzinfo=UTC)
    crawler = _crawler(id=7, next_due_at=now - timedelta(minutes=1), latest_run_id=5)
    db = _Db([crawler])

    result = GeneratedSiteCrawlerService().list_due_schedule_crawlers(db, limit=10, now=now)

    assert result["source"] == "generated_site_crawlers"
    assert result["schedule_selection_policy"]["creates_automation_requests"] is False
    assert result["ready_crawler_count"] == 1
    assert result["crawlers"][0]["crawler_id"] == 7
    assert db.queries == [GeneratedSiteCrawler]


def test_schedule_worker_tick_selects_one_due_crawler_without_persisted_request() -> None:
    now = datetime(2026, 5, 30, 12, tzinfo=UTC)
    crawler = _crawler(id=9, next_due_at=now - timedelta(minutes=1), latest_run_id=5)
    db = _Db([crawler])

    result = GeneratedSiteCrawlerService().schedule_worker_tick(db, now=now)

    assert result["profile"] == "generated-site-crawler-schedule-worker-tick-v1"
    assert result["source"] == "generated_site_crawlers"
    assert result["tick_result"] == "selected"
    assert result["execution_plan"]["site_crawler_id"] == 9
    assert db.queries == [GeneratedSiteCrawler]


def test_advance_schedule_cursor_updates_crawler_due_time_directly() -> None:
    previous_due = datetime(2026, 5, 30, 12, tzinfo=UTC)
    completed_at = datetime(2026, 5, 30, 12, 5, tzinfo=UTC)
    crawler = _crawler(
        id=11,
        next_due_at=previous_due,
        schedule_json={"mode": "interval", "interval_hours": 1},
        latest_run_id=5,
    )
    db = _Db([crawler])

    result = GeneratedSiteCrawlerService().advance_schedule_cursor(
        db,
        crawler_id=11,
        completion_status="completed",
        completed_at=completed_at,
        now=completed_at,
    )

    assert result["source"] == "generated_site_crawlers"
    assert result["advancement_status"] == "advanced"
    assert crawler.last_scheduled_at == previous_due
    assert crawler.last_success_at == completed_at
    assert crawler.next_due_at == previous_due + timedelta(hours=1)
    assert db.committed is True


def _crawler(**overrides) -> GeneratedSiteCrawler:
    values = {
        "id": 1,
        "crawler_key": "example-crawler",
        "script_id": 2,
        "latest_run_id": 3,
        "status": "active",
        "deployment_status": "deployed",
        "schedule_status": "active",
        "review_status": "approved",
        "scope_json": {"allowed_domains": ["example.com"]},
        "seed_urls_json": ["https://example.com/"],
        "topic_objective_json": {"topic": "example"},
        "schedule_json": {"mode": "interval", "interval_hours": 1},
        "field_schema_json": {},
        "quality_slo_json": {},
        "storage_policy_json": {
            "profile": "generated-site-crawler-single-payload-storage-contract-v1",
            "single_primary_payload": True,
            "primary_payload_pointer_field": "payload_storage_key",
            "db_inline_primary_payload_allowed": False,
            "payload_kind": "structured_useful_payload",
            "max_payload_bytes": 262144,
            "max_template_noise_ratio": 0.2,
        },
        "next_due_at": datetime(2026, 5, 30, 12, tzinfo=UTC),
        "last_scheduled_at": None,
        "last_success_at": None,
        "last_failure_at": None,
        "reviewed_at": None,
        "reviewer": None,
        "review_note": None,
        "metadata_json": None,
        "created_at": datetime(2026, 5, 30, 10, tzinfo=UTC),
        "updated_at": datetime(2026, 5, 30, 10, tzinfo=UTC),
    }
    values.update(overrides)
    return GeneratedSiteCrawler(**values)


class _Query:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows
        self._limit: int | None = None

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def with_for_update(self, **_kwargs):
        return self

    def limit(self, limit: int):
        self._limit = limit
        return self

    def all(self):
        return self.rows[: self._limit] if self._limit is not None else list(self.rows)

    def one_or_none(self):
        return self.rows[0] if self.rows else None


class _Db:
    def __init__(self, crawlers: list[GeneratedSiteCrawler]) -> None:
        self.crawlers = crawlers
        self.queries: list[object] = []
        self.committed = False

    def query(self, model):
        self.queries.append(model)
        if model is GeneratedSiteCrawler:
            return _Query(self.crawlers)
        raise AssertionError(f"unexpected model {model!r}")

    def commit(self) -> None:
        self.committed = True

    def refresh(self, _row) -> None:
        return None
