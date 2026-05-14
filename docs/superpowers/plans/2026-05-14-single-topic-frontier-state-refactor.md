# Single-Topic Frontier State Refactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a dedicated persistent frontier-state layer for the current single-topic frontier so URL identity stays in `urls`, host health stays in domain tables, and scheduler-specific scoring/suppression/retry state moves into a focused frontier table without introducing a heavyweight durable queue.

**Architecture:** Keep `urls` as the durable URL identity and latest capture summary, keep `apex_domains` as the host-budget and host-health surface, and introduce a new `topic_frontier_states` table keyed by `url_id` for single-topic scheduler state. Continue computing actual dequeue ordering at runtime, but compute it from persisted frontier state instead of from a thin `urls` projection; keep `frontier_leases` and `frontier_decision_audits` as attempt/audit evidence, not as queue truth.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy 2.x, Alembic, PostgreSQL JSONB, pytest

---

## Why scheduler state should not stay in `urls` / `apex_domains`

This project has already confirmed that a heavyweight persisted queue is not required yet, but the scheduler still needs its own durable state surface. The reason is responsibility separation, not fashion:

- `urls` should answer stable identity questions:
  - what canonical URL is this
  - when was it first/last seen
  - what was the last capture result
- `apex_domains` should answer host-level policy questions:
  - is this host paused/banned
  - when is the next host cooldown release
  - what is the recent host success/failure picture
- the frontier needs to answer process questions that are neither identity nor host truth:
  - why is this URL currently suppressed
  - what depth/source discovered it
  - what is its topic score right now
  - when should it retry or revisit
  - what render mode was last chosen
  - how many times has it been selected vs succeeded
  - what content signature or duplicate marker is currently suppressing it

If these scheduler-only fields stay in `urls`, that table becomes an unstable mixture of URL identity, latest capture summary, and current scheduler projection. That makes indexing, reasoning, and future multi-worker recovery worse. The same applies to `apex_domains`: it should not accumulate per-URL frontier details.

## Scope and constraints

- This plan serves the **current single-topic frontier only**.
- Do **not** introduce a generic multi-topic or multi-job frontier key yet.
- Do **not** reintroduce a persisted queue ordering table.
- Do **not** remove `frontier_leases` or `frontier_decision_audits`.
- Do **not** remove current latest-capture summary fields from `urls`.
- Do add a focused frontier-state table keyed by `url_id`.

## File Map

### New files

- `migrations/versions/0024_add_topic_frontier_state_table.py`
  - Create the single-topic frontier state table and its indexes.
- `tests/unit/test_topic_frontier_state.py`
  - Focused unit tests for frontier-state initialization and state transitions.

### Existing files to modify

- `src/webarchiver/db/models.py`
  - Add `TopicFrontierState` ORM model.
- `docs/schema.md`
  - Document the new table and clarify the revised scheduler truth model.
- `docs/requirements-and-framework.md`
  - Update the frontier section so `urls` stays the URL truth while frontier state is persisted separately.
- `docs/architecture.md`
  - Update frontier consumption and scheduler component descriptions.
- `docs/external-project-research/webarchiver-evolution-roadmap.md`
  - Reference the implementation outcome once done.
- `src/webarchiver/application/frontier.py`
  - Read/write `TopicFrontierState` instead of deriving everything from `urls` fields alone.
- `scripts/system/baseline_script_base.py`
  - Initialize or refresh frontier-state rows when new URLs are discovered.
- `src/webarchiver/topic_review.py`
  - Optionally consume frontier-state score and suppression fields for operator views.
- `src/webarchiver/api/routes_frontier.py`
  - Expose persisted frontier-state details in list/diagnose responses.
- `tests/unit/test_db_models.py`
  - Register the new ORM model.
- `tests/unit/test_frontier_runner.py`
  - Update runner tests for persisted frontier state.
- `tests/unit/test_frontier_diagnostics.py`
  - Update diagnostics responses to include persisted frontier fields.
- `tests/unit/test_documentation_baseline.py`
  - Update schema/requirements documentation assertions.
- `tests/unit/test_application_frontier_and_execution.py`
  - Keep DI and execution-path tests aligned with the refactor.

## Data model

### Keep in `urls`

These remain in `urls` because they describe URL identity or latest capture summary:

- `id`
- `full_domain_id`
- `scheme_code`
- `method_code`
- `path`
- `original_url`
- `first_seen_at`
- `last_seen_at`
- `last_attempted_at`
- `last_success_at`
- `last_capture_id`
- `last_http_status`
- `last_error_kind`
- `consecutive_failures`

### Keep in `apex_domains`

These remain host-level:

- `status`
- `crawl_count`
- `success_count`
- `failure_count`
- `cooldown_until`
- future host-budget fields

### Add `topic_frontier_states`

This new single-topic scheduler table should contain:

- `id`
- `url_id` (unique FK to `urls.id`)
- `discovered_at`
- `discovery_depth`
- `discovery_source_url_id`
- `discovery_source_capture_kind`
- `discovery_source_capture_id`
- `crawl_status`
  - expected values: `queued`, `retry`, `revisit`, `blocked`, `suppressed`, `retired`
- `priority_score`
- `topic_score`
- `uncertainty_score`
- `score_breakdown_json`
- `suppression_reason`
- `retry_after`
- `revisit_after`
- `last_selected_at`
- `selected_count`
- `success_count`
- `failure_count`
- `last_render_mode`
- `last_content_signature`
- `duplicate_cluster_key`
- `metadata_json`
- `created_at`
- `updated_at`

This is not a queue. It is the persisted scheduler state used to build the next runtime projection.

## Task 1: Add ORM model and migration for `topic_frontier_states`

**Files:**
- Create: `migrations/versions/0024_add_topic_frontier_state_table.py`
- Modify: `src/webarchiver/db/models.py`
- Test: `tests/unit/test_db_models.py`

- [ ] **Step 1: Write the failing tests**

```python
from webarchiver.db.models import TopicFrontierState


def test_db_models_include_topic_frontier_state_table() -> None:
    assert TopicFrontierState.__tablename__ == "topic_frontier_states"
    columns = TopicFrontierState.__table__.columns.keys()

    assert "url_id" in columns
    assert "crawl_status" in columns
    assert "priority_score" in columns
    assert "topic_score" in columns
    assert "uncertainty_score" in columns
    assert "suppression_reason" in columns
    assert "retry_after" in columns
    assert "revisit_after" in columns
    assert "last_selected_at" in columns
    assert "last_content_signature" in columns
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_db_models.py -k topic_frontier_state -v`

Expected: FAIL because `TopicFrontierState` does not exist.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/db/models.py
class TopicFrontierState(TimestampMixin, Base):
    __tablename__ = "topic_frontier_states"
    __table_args__ = (
        UniqueConstraint("url_id", name="uq_topic_frontier_states_url"),
        Index("ix_topic_frontier_states_status_priority", "crawl_status", "priority_score"),
        Index("ix_topic_frontier_states_retry_after", "retry_after"),
        Index("ix_topic_frontier_states_revisit_after", "revisit_after"),
        Index("ix_topic_frontier_states_topic_score", "topic_score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), nullable=False)
    discovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    discovery_depth: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    discovery_source_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    discovery_source_capture_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    discovery_source_capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    crawl_status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    priority_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    topic_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    uncertainty_score: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    score_breakdown_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    suppression_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revisit_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_selected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    selected_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_render_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_content_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duplicate_cluster_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
```

```python
# migrations/versions/0024_add_topic_frontier_state_table.py
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0024_add_topic_frontier_state_table"
down_revision = "0023_add_topic_frontier_review_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "topic_frontier_states",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("discovery_depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("discovery_source_url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("discovery_source_capture_kind", sa.String(length=16), nullable=True),
        sa.Column("discovery_source_capture_id", sa.Integer(), nullable=True),
        sa.Column("crawl_status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("priority_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("topic_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("uncertainty_score", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("score_breakdown_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("suppression_reason", sa.String(length=120), nullable=True),
        sa.Column("retry_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revisit_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_selected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("selected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("success_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_render_mode", sa.String(length=32), nullable=True),
        sa.Column("last_content_signature", sa.String(length=64), nullable=True),
        sa.Column("duplicate_cluster_key", sa.String(length=255), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("url_id", name="uq_topic_frontier_states_url"),
    )
    op.create_index(
        "ix_topic_frontier_states_status_priority",
        "topic_frontier_states",
        ["crawl_status", "priority_score"],
    )
    op.create_index("ix_topic_frontier_states_retry_after", "topic_frontier_states", ["retry_after"])
    op.create_index("ix_topic_frontier_states_revisit_after", "topic_frontier_states", ["revisit_after"])
    op.create_index("ix_topic_frontier_states_topic_score", "topic_frontier_states", ["topic_score"])


def downgrade() -> None:
    op.drop_index("ix_topic_frontier_states_topic_score", table_name="topic_frontier_states")
    op.drop_index("ix_topic_frontier_states_revisit_after", table_name="topic_frontier_states")
    op.drop_index("ix_topic_frontier_states_retry_after", table_name="topic_frontier_states")
    op.drop_index("ix_topic_frontier_states_status_priority", table_name="topic_frontier_states")
    op.drop_table("topic_frontier_states")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_db_models.py -k topic_frontier_state -v`

Expected: PASS with the ORM model registered.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/db/models.py migrations/versions/0024_add_topic_frontier_state_table.py tests/unit/test_db_models.py
git commit -m "feat: add single-topic frontier state table"
```

## Task 2: Initialize frontier-state rows when URLs are discovered

**Files:**
- Modify: `scripts/system/baseline_script_base.py`
- Create: `tests/unit/test_topic_frontier_state.py`

- [ ] **Step 1: Write the failing tests**

```python
from datetime import UTC, datetime

from webarchiver.db.models import TopicFrontierState


def test_discovered_url_creates_default_frontier_state(db_session) -> None:
    url = upsert_url(db_session, "https://example.com/article/1")
    state = ensure_topic_frontier_state(
        db_session,
        url_id=url.id,
        discovered_at=datetime(2026, 5, 14, tzinfo=UTC),
        discovery_depth=2,
        discovery_source_capture_kind="get",
        discovery_source_capture_id=8,
    )

    assert isinstance(state, TopicFrontierState)
    assert state.url_id == url.id
    assert state.discovery_depth == 2
    assert state.crawl_status == "queued"
    assert state.priority_score == 0
    assert state.topic_score == 0
    assert state.uncertainty_score == 100
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_topic_frontier_state.py -v`

Expected: FAIL because `ensure_topic_frontier_state` does not exist.

- [ ] **Step 3: Write the minimal implementation**

```python
# scripts/system/baseline_script_base.py
from webarchiver.db.models import TopicFrontierState


def ensure_topic_frontier_state(
    db,
    *,
    url_id: int,
    discovered_at,
    discovery_depth: int,
    discovery_source_url_id: int | None = None,
    discovery_source_capture_kind: str | None = None,
    discovery_source_capture_id: int | None = None,
):
    state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == url_id).one_or_none()
    if state is None:
        state = TopicFrontierState(
            url_id=url_id,
            discovered_at=discovered_at,
            discovery_depth=discovery_depth,
            discovery_source_url_id=discovery_source_url_id,
            discovery_source_capture_kind=discovery_source_capture_kind,
            discovery_source_capture_id=discovery_source_capture_id,
            crawl_status="queued",
            priority_score=0,
            topic_score=0,
            uncertainty_score=100,
        )
        db.add(state)
        return state

    if state.discovered_at is None or (discovered_at is not None and discovered_at < state.discovered_at):
        state.discovered_at = discovered_at
    if discovery_depth < state.discovery_depth:
        state.discovery_depth = discovery_depth
        state.discovery_source_url_id = discovery_source_url_id
        state.discovery_source_capture_kind = discovery_source_capture_kind
        state.discovery_source_capture_id = discovery_source_capture_id
    return state
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_topic_frontier_state.py -v`

Expected: PASS with state rows created for discovered URLs.

- [ ] **Step 5: Commit**

```bash
git add scripts/system/baseline_script_base.py tests/unit/test_topic_frontier_state.py
git commit -m "feat: initialize frontier state on url discovery"
```

## Task 3: Move projection state from `urls` into `topic_frontier_states`

**Files:**
- Modify: `src/webarchiver/application/frontier.py`
- Test: `tests/unit/test_frontier_runner.py`
- Test: `tests/unit/test_application_frontier_and_execution.py`

- [ ] **Step 1: Write the failing tests**

```python
from datetime import UTC, datetime, timedelta

from webarchiver.db.models import TopicFrontierState


def test_project_frontier_prefers_persisted_frontier_state_scores(db_session) -> None:
    runner = FrontierRunner(evaluate_path_heuristics_fn=lambda *_args, **_kwargs: fallback_hints())
    url = make_url(db_session, "https://example.com/article")
    attach_domain(db_session, url)
    db_session.add(
        TopicFrontierState(
            url_id=url.id,
            crawl_status="retry",
            priority_score=91,
            topic_score=88,
            uncertainty_score=17,
            suppression_reason=None,
            retry_after=datetime.now(UTC) - timedelta(minutes=1),
        )
    )
    db_session.commit()

    projected = runner.project_frontier(db_session, limit=10, include_suppressed=True)

    assert projected[0].status == "retry"
    assert projected[0].hints.priority_hint == 91
    assert projected[0].topic_hit_score == 88
    assert projected[0].topic_uncertainty_score == 17


def test_project_frontier_suppresses_url_from_persisted_suppression_reason(db_session) -> None:
    runner = FrontierRunner(evaluate_path_heuristics_fn=lambda *_args, **_kwargs: fallback_hints())
    url = make_url(db_session, "https://example.com/search?q=test")
    attach_domain(db_session, url)
    db_session.add(
        TopicFrontierState(
            url_id=url.id,
            crawl_status="suppressed",
            priority_score=1,
            topic_score=0,
            uncertainty_score=100,
            suppression_reason="calendar-trap",
        )
    )
    db_session.commit()

    projected = runner.project_frontier(db_session, limit=10, include_suppressed=True)

    assert projected[0].status == "suppressed"
    assert projected[0].hints.suppression_hint == "calendar-trap"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_application_frontier_and_execution.py -k frontier_state -v`

Expected: FAIL because the runner ignores `TopicFrontierState`.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/application/frontier.py
from webarchiver.db.models import TopicFrontierState


def _candidate_rows(self, db: Session) -> list[tuple[Url, FullDomain, ApexDomain, TopicFrontierState | None]]:
    return (
        db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
        .filter(Url.is_deleted.is_(False))
        .order_by(Url.id.asc())
        .all()
    )
```

```python
# src/webarchiver/application/frontier.py
def _build_projection(..., frontier_state: TopicFrontierState | None, ...):
    ...
    persisted_priority = frontier_state.priority_score if frontier_state is not None else hints.priority_hint
    persisted_suppression = frontier_state.suppression_reason if frontier_state is not None else hints.suppression_hint
    persisted_status = frontier_state.crawl_status if frontier_state is not None else None
    persisted_topic_score = frontier_state.topic_score if frontier_state is not None else 0
    persisted_uncertainty = frontier_state.uncertainty_score if frontier_state is not None else 100
    ...
    hints = PathHeuristicHints(
        path_class=getattr(hints, "path_class", "other"),
        priority_hint=persisted_priority,
        revisit_hint=getattr(hints, "revisit_hint", "normal"),
        suppression_hint=persisted_suppression,
        should_render_hint=hints.should_render_hint,
        reason_tags=hints.reason_tags,
    )
    ...
    status = persisted_status or self._projected_status(latest_state, hints, eligible_by_domain)
    ...
    return RuntimeFrontierItem(
        ...
        status=status,
        topic_hit_score=persisted_topic_score,
        topic_uncertainty_score=persisted_uncertainty,
        topic_breakdown=(frontier_state.score_breakdown_json if frontier_state is not None else None),
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_application_frontier_and_execution.py -k frontier_state -v`

Expected: PASS with projection driven by persisted frontier state.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/application/frontier.py tests/unit/test_frontier_runner.py tests/unit/test_application_frontier_and_execution.py
git commit -m "feat: project frontier from persisted single-topic state"
```

## Task 4: Update frontier-state transitions on success, failure, retry, revisit, and selection

**Files:**
- Modify: `src/webarchiver/application/frontier.py`
- Test: `tests/unit/test_frontier_runner.py`
- Test: `tests/unit/test_topic_frontier_state.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_run_next_updates_frontier_state_on_success(db_session) -> None:
    runner = runner_with_successful_capture()
    state = seeded_frontier_state(db_session, crawl_status="queued", selected_count=0, success_count=0)

    runner.run_next(db_session)
    db_session.refresh(state)

    assert state.last_selected_at is not None
    assert state.selected_count == 1
    assert state.success_count == 1
    assert state.failure_count == 0
    assert state.crawl_status == "revisit"
    assert state.revisit_after is not None


def test_run_next_updates_frontier_state_on_failure(db_session) -> None:
    runner = runner_with_failing_capture()
    state = seeded_frontier_state(db_session, crawl_status="queued", selected_count=0, failure_count=0)

    with pytest.raises(RuntimeError):
        runner.run_next(db_session)
    db_session.refresh(state)

    assert state.selected_count == 1
    assert state.failure_count == 1
    assert state.crawl_status == "retry"
    assert state.retry_after is not None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_topic_frontier_state.py -k "frontier_state and (success or failure)" -v`

Expected: FAIL because `TopicFrontierState` is not updated in `run_next()`.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/application/frontier.py
def _mark_selected(self, state: TopicFrontierState, *, now: datetime) -> None:
    state.last_selected_at = now
    state.selected_count += 1


def _mark_capture_success(self, state: TopicFrontierState, *, now: datetime) -> None:
    state.success_count += 1
    state.crawl_status = "revisit"
    state.retry_after = None
    state.revisit_after = now + timedelta(days=7)


def _mark_capture_failure(self, state: TopicFrontierState, *, now: datetime) -> None:
    state.failure_count += 1
    state.crawl_status = "retry"
    state.retry_after = now + timedelta(hours=1)
```

```python
# src/webarchiver/application/frontier.py inside run_next()
frontier_state = self._get_or_create_frontier_state(db, chosen.url.id, now=now)
self._mark_selected(frontier_state, now=now)
...
self._mark_capture_failure(frontier_state, now=now)
...
self._mark_capture_success(frontier_state, now=now)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_topic_frontier_state.py -k "frontier_state and (success or failure)" -v`

Expected: PASS with selection/success/failure counters and retry/revisit state persisted.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/application/frontier.py tests/unit/test_frontier_runner.py tests/unit/test_topic_frontier_state.py
git commit -m "feat: persist frontier state transitions"
```

## Task 5: Expose persisted frontier state in diagnostics and API responses

**Files:**
- Modify: `src/webarchiver/api/routes_frontier.py`
- Modify: `tests/unit/test_frontier_diagnostics.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_diagnose_frontier_returns_persisted_frontier_state_fields() -> None:
    item = projected_item_with_state(
        crawl_status="retry",
        topic_hit_score=88,
        topic_uncertainty_score=17,
        topic_breakdown={"anchor_match": 44},
        next_eligible_at=None,
        suppression_hint=None,
        retry_after_iso="2026-05-14T12:00:00+00:00",
        revisit_after_iso=None,
        selected_count=3,
    )

    with patch("webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item", return_value=item):
        response = diagnose_frontier(frontier_id=1, db=MagicMock())

    assert response["status"] == "retry"
    assert response["topic_hit_score"] == 88
    assert response["topic_uncertainty_score"] == 17
    assert response["selected_count"] == 3
    assert response["retry_after"] == "2026-05-14T12:00:00+00:00"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_frontier_diagnostics.py -v`

Expected: FAIL because diagnostics do not return the persisted frontier-state fields.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/api/routes_frontier.py
return {
    "frontier_id": item.frontier_id,
    "url_id": item.url.id,
    "status": item.status,
    "topic_hit_score": item.topic_hit_score,
    "topic_uncertainty_score": item.topic_uncertainty_score,
    "topic_breakdown": item.topic_breakdown or {},
    "retry_after": item.frontier_state.retry_after.isoformat() if item.frontier_state and item.frontier_state.retry_after else None,
    "revisit_after": item.frontier_state.revisit_after.isoformat() if item.frontier_state and item.frontier_state.revisit_after else None,
    "selected_count": item.frontier_state.selected_count if item.frontier_state else 0,
    ...
}
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_frontier_diagnostics.py -v`

Expected: PASS with diagnostics exposing persisted frontier-state details.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/api/routes_frontier.py tests/unit/test_frontier_diagnostics.py
git commit -m "feat: expose persisted frontier state in diagnostics"
```

## Task 6: Update docs to reflect the new scheduler truth model

**Files:**
- Modify: `docs/requirements-and-framework.md`
- Modify: `docs/architecture.md`
- Modify: `docs/schema.md`
- Modify: `tests/unit/test_documentation_baseline.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_requirements_docs_explain_urls_vs_frontier_state_split() -> None:
    requirements = _read("docs/requirements-and-framework.md")
    assert "urls 表保留 URL 身份与最新抓取摘要" in requirements
    assert "topic_frontier_states" in requirements


def test_schema_docs_document_topic_frontier_state_table() -> None:
    schema = _read("docs/schema.md")
    assert "topic_frontier_states" in schema
    assert "url_id" in schema
    assert "crawl_status" in schema
    assert "priority_score" in schema
    assert "suppression_reason" in schema
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_documentation_baseline.py -k frontier_state -v`

Expected: FAIL because the docs do not mention `topic_frontier_states`.

- [ ] **Step 3: Write the minimal implementation**

```markdown
<!-- docs/requirements-and-framework.md -->
调度状态不再只挤在 `urls` 表上。`urls` 保留 URL 身份与最新抓取摘要；
单 topic frontier 的调度评分、抑制、重试和重访状态持久化在 `topic_frontier_states`。
```

```markdown
<!-- docs/schema.md -->
### `topic_frontier_states`

单 topic frontier 的持久调度状态表。它不是持久队列表，而是 URL 的 frontier-state surface。
记录：

- `url_id`
- `crawl_status`
- `priority_score`
- `topic_score`
- `uncertainty_score`
- `suppression_reason`
- `retry_after`
- `revisit_after`
- `last_selected_at`
- `selected_count`
- `success_count`
- `failure_count`
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_documentation_baseline.py -k frontier_state -v`

Expected: PASS with the docs aligned to the new scheduler truth model.

- [ ] **Step 5: Commit**

```bash
git add docs/requirements-and-framework.md docs/architecture.md docs/schema.md tests/unit/test_documentation_baseline.py
git commit -m "docs: describe single-topic frontier state model"
```

## Task 7: Run focused verification

**Files:**
- Test: `tests/unit/test_db_models.py`
- Test: `tests/unit/test_topic_frontier_state.py`
- Test: `tests/unit/test_frontier_runner.py`
- Test: `tests/unit/test_frontier_diagnostics.py`
- Test: `tests/unit/test_application_frontier_and_execution.py`
- Test: `tests/unit/test_documentation_baseline.py`

- [ ] **Step 1: Run the focused test suite**

Run:

```bash
pytest \
  tests/unit/test_db_models.py \
  tests/unit/test_topic_frontier_state.py \
  tests/unit/test_frontier_runner.py \
  tests/unit/test_frontier_diagnostics.py \
  tests/unit/test_application_frontier_and_execution.py \
  tests/unit/test_documentation_baseline.py \
  -v
```

Expected: PASS with the single-topic frontier state refactor covered end-to-end.

- [ ] **Step 2: Commit the verification checkpoint**

```bash
git add tests/unit/test_db_models.py tests/unit/test_topic_frontier_state.py tests/unit/test_frontier_runner.py tests/unit/test_frontier_diagnostics.py tests/unit/test_application_frontier_and_execution.py tests/unit/test_documentation_baseline.py
git commit -m "test: verify single-topic frontier state refactor"
```

## Self-review

### Spec coverage

This plan covers:

- why scheduler state should not stay in `urls` / `apex_domains`
- the chosen single-topic scope
- introducing a scheduler-state table without a heavyweight durable queue
- preserving `urls` identity role
- preserving `frontier_leases` and `frontier_decision_audits`
- wiring discovery, projection, transition updates, API responses, and docs

### Placeholder scan

- No `TODO`
- No `TBD`
- No “write tests for the above” placeholders without concrete tests

### Type consistency

- Table name is consistently `topic_frontier_states`
- ORM model is consistently `TopicFrontierState`
- Scope is consistently single-topic and keyed by `url_id`

Plan complete and saved to `docs/superpowers/plans/2026-05-14-single-topic-frontier-state-refactor.md`. Two execution options:

1. Subagent-Driven (recommended) - I dispatch a fresh subagent per task, review between tasks, fast iteration

2. Inline Execution - Execute tasks in this session using executing-plans, batch execution with checkpoints

Which approach?
