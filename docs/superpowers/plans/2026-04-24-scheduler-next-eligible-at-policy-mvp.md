# Scheduler Next-Eligible-At Policy MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Compute `next_eligible_at` from scheduler policy for all blocked candidates so they expose the earliest re-entry time, covering cooldown, quota, and combined cases.

**Architecture:** Add a `_domain_next_eligible_at` helper to `FrontierRunner` that computes the release time from cooldown and quota window sources, then use it in `_build_projection`. The helper returns the computed time and a combined reason tag. Update `_build_projection` to use it instead of the current partial logic.

**Tech Stack:** Python 3.12, SQLAlchemy ORM, pytest

---

## File Structure

### Modified files

- `src/webarchiver/frontier_runner.py`
  - add `_domain_next_eligible_at` helper
  - refactor `_build_projection` to use it for `next_eligible_at` and reason tags
- `tests/unit/test_frontier_runner.py`
  - add tests for cooldown-only, quota-only, combined, and eligible cases
  - update existing test for cooldown-blocked item to verify `next_eligible_at`

### Files inspected during implementation

- `docs/superpowers/specs/2026-04-24-scheduler-next-eligible-at-policy-mvp-design.md`
- `src/webarchiver/frontier_runner.py` (lines 19-21: `_DOMAIN_QUOTA_WINDOW`, `_DOMAIN_QUOTA_LIMIT`)
- `tests/unit/test_frontier_diagnostics.py` (existing diagnostics tests that expose `next_eligible_at`)

---

## Task 1: Add failing test for quota-only next_eligible_at

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`

- [ ] **Step 1: Write the failing test**

Add the import at the top of `tests/unit/test_frontier_runner.py`:

```python
from webarchiver.frontier_runner import FrontierRunner, _DOMAIN_QUOTA_WINDOW
```

Then add the test:

```python
def test_project_frontier_quota_blocked_item_has_next_eligible_at_set_to_earliest_window_release() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime.now(UTC)
    apex = ApexDomain(id=10, apex_hostname="quota.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=10, apex_domain_id=10, subdomain=None)
    recent_one = _url(
        url_id=300,
        original_url="https://quota.example/page/one",
        path="/page/one",
        last_attempted_at=now - timedelta(minutes=1),
    )
    recent_two = _url(
        url_id=301,
        original_url="https://quota.example/page/two",
        path="/page/two",
        last_attempted_at=now - timedelta(minutes=2),
    )
    db.query.return_value = _query_with_rows([(recent_one, full, apex), (recent_two, full, apex)])

    with patch("webarchiver.frontier_runner.evaluate_path_heuristics", return_value=_hints(priority=50, should_render=False)):
        projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 2
    for item in projected:
        assert item.status == "blocked"
        assert item.next_eligible_at is not None
        assert item.next_eligible_at > now - timedelta(minutes=3)
        assert item.next_eligible_at == recent_two.last_attempted_at + _DOMAIN_QUOTA_WINDOW
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_runner.py::test_project_frontier_quota_blocked_item_has_next_eligible_at_set_to_earliest_window_release -v
```

Expected: FAIL because quota-blocked items currently have `next_eligible_at=None` (see `frontier_runner.py:191`).

- [ ] **Step 3: No implementation yet — this task only adds the failing test**

- [ ] **Step 4: Commit the failing test**

```bash
git add tests/unit/test_frontier_runner.py
git commit -m "test: add failing test for quota next_eligible_at"
```

## Task 2: Implement _domain_next_eligible_at helper

**Files:**
- Modify: `src/webarchiver/frontier_runner.py`

- [ ] **Step 1: Write the failing test for the helper directly**

Add to `tests/unit/test_frontier_runner.py`:

```python
def test_domain_next_eligible_at_returns_none_when_eligible() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    result = runner._domain_next_eligible_at(
        cooldown_until=None,
        over_quota=False,
        oldest_attempt_in_window=None,
        now=now,
    )
    assert result is None


def test_domain_next_eligible_at_returns_cooldown_when_only_cooldown_applies() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    result = runner._domain_next_eligible_at(
        cooldown_until=cooldown,
        over_quota=False,
        oldest_attempt_in_window=None,
        now=now,
    )
    assert result == cooldown


def test_domain_next_eligible_at_returns_quota_release_when_only_quota_applies() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    oldest_attempt = now - timedelta(minutes=2)
    result = runner._domain_next_eligible_at(
        cooldown_until=None,
        over_quota=True,
        oldest_attempt_in_window=oldest_attempt,
        now=now,
    )
    assert result == oldest_attempt + _DOMAIN_QUOTA_WINDOW


def test_domain_next_eligible_at_returns_later_of_cooldown_and_quota_when_both_apply() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    oldest_attempt = now - timedelta(minutes=1)
    quota_release = oldest_attempt + _DOMAIN_QUOTA_WINDOW
    result = runner._domain_next_eligible_at(
        cooldown_until=cooldown,
        over_quota=True,
        oldest_attempt_in_window=oldest_attempt,
        now=now,
    )
    assert result == max(cooldown, quota_release)


def test_domain_next_eligible_at_picks_cooldown_when_cooldown_is_later() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    oldest_attempt = now - timedelta(minutes=4)
    result = runner._domain_next_eligible_at(
        cooldown_until=cooldown,
        over_quota=True,
        oldest_attempt_in_window=oldest_attempt,
        now=now,
    )
    assert result == cooldown
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_returns_none_when_eligible tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_returns_cooldown_when_only_cooldown_applies tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_returns_quota_release_when_only_quota_applies tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_returns_later_of_cooldown_and_quota_when_both_apply tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_picks_cooldown_when_cooldown_is_later -v
```

Expected: FAIL with `AttributeError: 'FrontierRunner' object has no attribute '_domain_next_eligible_at'`.

- [ ] **Step 3: Implement the helper**

Add to `FrontierRunner` in `src/webarchiver/frontier_runner.py` (after `_domain_is_over_quota`):

```python
    def _domain_next_eligible_at(
        self,
        *,
        cooldown_until: datetime | None,
        over_quota: bool,
        oldest_attempt_in_window: datetime | None,
        now: datetime,
    ) -> datetime | None:
        if not over_quota and (cooldown_until is None or cooldown_until <= now):
            return None
        candidates: list[datetime] = []
        if cooldown_until is not None and cooldown_until > now:
            candidates.append(cooldown_until)
        if over_quota and oldest_attempt_in_window is not None:
            candidates.append(oldest_attempt_in_window + _DOMAIN_QUOTA_WINDOW)
        return max(candidates) if candidates else None
```

- [ ] **Step 4: Run tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_returns_none_when_eligible tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_returns_cooldown_when_only_cooldown_applies tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_returns_quota_release_when_only_quota_applies tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_returns_later_of_cooldown_and_quota_when_both_apply tests/unit/test_frontier_runner.py::test_domain_next_eligible_at_picks_cooldown_when_cooldown_is_later -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/frontier_runner.py tests/unit/test_frontier_runner.py
git commit -m "feat: add _domain_next_eligible_at helper"
```

## Task 3: Compute oldest_attempt_in_window per domain and wire into _build_projection

**Files:**
- Modify: `src/webarchiver/frontier_runner.py`
- Modify: `tests/unit/test_frontier_runner.py`

- [ ] **Step 1: Write the failing integration test for combined cooldown+quota**

Add to `tests/unit/test_frontier_runner.py`:

```python
def test_project_frontier_combined_cooldown_and_quota_picks_later_release_time() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime.now(UTC)
    cooldown_time = now + timedelta(minutes=10)
    apex = ApexDomain(id=20, apex_hostname="both.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=cooldown_time)
    full = FullDomain(id=20, apex_domain_id=20, subdomain=None)
    recent_one = _url(
        url_id=400,
        original_url="https://both.example/page/one",
        path="/page/one",
        last_attempted_at=now - timedelta(minutes=1),
    )
    recent_two = _url(
        url_id=401,
        original_url="https://both.example/page/two",
        path="/page/two",
        last_attempted_at=now - timedelta(minutes=2),
    )
    db.query.return_value = _query_with_rows([(recent_one, full, apex), (recent_two, full, apex)])

    with patch("webarchiver.frontier_runner.evaluate_path_heuristics", return_value=_hints(priority=50, should_render=False)):
        projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 2
    for item in projected:
        assert item.status == "blocked"
        assert item.next_eligible_at is not None
        quota_release = recent_two.last_attempted_at + _DOMAIN_QUOTA_WINDOW
        assert item.next_eligible_at == max(cooldown_time, quota_release)
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_runner.py::test_project_frontier_combined_cooldown_and_quota_picks_later_release_time -v
```

Expected: FAIL because `_build_projection` does not yet use `_domain_next_eligible_at` for combined cases.

- [ ] **Step 3: Compute oldest_attempt_in_window per domain and refactor _build_projection**

In `src/webarchiver/frontier_runner.py`, replace `_recent_domain_attempt_counts` with a method that also tracks the oldest attempt per domain:

```python
    def _recent_domain_attempt_info(
        self,
        rows: list[tuple[Url, FullDomain, ApexDomain]],
        *,
        now: datetime,
    ) -> dict[int, tuple[int, datetime | None]]:
        info: dict[int, tuple[int, datetime | None]] = {}
        for url_row, _full_domain, apex_domain in rows:
            if url_row.last_attempted_at is None:
                continue
            if now - url_row.last_attempted_at > _DOMAIN_QUOTA_WINDOW:
                continue
            count, oldest = info.get(apex_domain.id, (0, None))
            if oldest is None or url_row.last_attempted_at < oldest:
                oldest = url_row.last_attempted_at
            info[apex_domain.id] = (count + 1, oldest)
        return info
```

Update `project_frontier` to use `_recent_domain_attempt_info`:

```python
    def project_frontier(
        self,
        db: Session,
        *,
        limit: int | None = 500,
        include_suppressed: bool = False,
    ) -> list[RuntimeFrontierItem]:
        now = datetime.now(UTC)
        rows = self._candidate_rows(db)
        attempt_info = self._recent_domain_attempt_info(rows, now=now)
        projected = [
            item
            for item in (
                self._build_projection(
                    url_row,
                    full_domain,
                    apex_domain,
                    now=now,
                    recent_domain_attempt_count=attempt_info.get(apex_domain.id, (0, None))[0],
                    oldest_attempt_in_window=attempt_info.get(apex_domain.id, (0, None))[1],
                )
                for url_row, full_domain, apex_domain in rows
            )
            if include_suppressed or item.status != "suppressed"
        ]
        projected.sort(key=self._projection_sort_key)
        return projected[:limit] if limit is not None else projected
```

Update `get_frontier_item` similarly:

```python
    def get_frontier_item(self, db: Session, frontier_id: int) -> RuntimeFrontierItem | None:
        now = datetime.now(UTC)
        all_rows = self._candidate_rows(db)
        attempt_info = self._recent_domain_attempt_info(all_rows, now=now)
        row = (
            db.query(Url, FullDomain, ApexDomain)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(Url.id == frontier_id, Url.is_deleted.is_(False))
            .one_or_none()
        )
        if row is None:
            return None
        url_row, full_domain, apex_domain = row
        count, oldest = attempt_info.get(apex_domain.id, (0, None))
        return self._build_projection(
            url_row,
            full_domain,
            apex_domain,
            now=now,
            recent_domain_attempt_count=count,
            oldest_attempt_in_window=oldest,
        )
```

Update `_build_projection` signature and body to accept `oldest_attempt_in_window` and use `_domain_next_eligible_at`:

```python
    def _build_projection(
        self,
        url_row: Url,
        full_domain: FullDomain,
        apex_domain: ApexDomain,
        *,
        now: datetime,
        recent_domain_attempt_count: int,
        oldest_attempt_in_window: datetime | None,
    ) -> RuntimeFrontierItem:
        latest_state = LatestUrlState(
            last_attempted_at=url_row.last_attempted_at,
            last_success_at=url_row.last_success_at,
            last_capture_id=url_row.last_capture_id,
            last_http_status=url_row.last_http_status,
            last_error_kind=url_row.last_error_kind,
            consecutive_failures=url_row.consecutive_failures,
        )
        hints = evaluate_path_heuristics(url_row.original_url, latest_state=latest_state)
        over_quota = self._domain_is_over_quota(recent_domain_attempt_count=recent_domain_attempt_count)
        if over_quota:
            reason_tags = tuple(dict.fromkeys((*hints.reason_tags, "domain-quota-window")))
            hints = PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=hints.priority_hint,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint="domain-quota-window",
                should_render_hint=hints.should_render_hint,
                reason_tags=reason_tags,
            )
        eligible_by_domain = not over_quota and (apex_domain.cooldown_until is None or apex_domain.cooldown_until <= now)
        next_eligible = self._domain_next_eligible_at(
            cooldown_until=apex_domain.cooldown_until,
            over_quota=over_quota,
            oldest_attempt_in_window=oldest_attempt_in_window,
            now=now,
        )
        return RuntimeFrontierItem(
            frontier_id=url_row.id,
            url=url_row,
            full_domain=full_domain,
            apex_domain=apex_domain,
            hints=hints,
            status=self._projected_status(latest_state, hints, eligible_by_domain),
            eligible_by_domain=eligible_by_domain,
            next_eligible_at=next_eligible,
            attempt_count=url_row.consecutive_failures,
        )
```

Remove the now-unused `_recent_domain_attempt_counts` method.

- [ ] **Step 4: Run the combined test and the quota next_eligible test together**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_runner.py::test_project_frontier_quota_blocked_item_has_next_eligible_at_set_to_earliest_window_release tests/unit/test_frontier_runner.py::test_project_frontier_combined_cooldown_and_quota_picks_later_release_time -v
```

Expected: PASS.

- [ ] **Step 5: Run the full frontier runner test suite**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_runner.py -v
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/webarchiver/frontier_runner.py tests/unit/test_frontier_runner.py
git commit -m "feat: compute next_eligible_at from cooldown and quota policy"
```

## Task 4: Verify diagnostics expose the computed next_eligible_at

**Files:**
- Modify: `tests/unit/test_frontier_diagnostics.py`

- [ ] **Step 1: Write the failing diagnostics test for quota-blocked next_eligible_at**

Add to `tests/unit/test_frontier_diagnostics.py`:

```python
def test_diagnose_quota_blocked_item_exposes_next_eligible_at() -> None:
    db = MagicMock()
    now = datetime.now(UTC)
    quota_release = now + timedelta(minutes=3)
    apex = SimpleNamespace(
        id=5,
        apex_hostname="quota.example",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
    )
    projected = SimpleNamespace(
        frontier_id=5,
        url=SimpleNamespace(id=5, original_url="https://quota.example/page"),
        status="blocked",
        eligible_by_domain=False,
        next_eligible_at=quota_release,
        apex_domain=apex,
        full_domain=SimpleNamespace(id=5, subdomain=None),
        hints=SimpleNamespace(
            priority_hint=50,
            reason_tags=("domain-quota-window",),
            should_render_hint=False,
            suppression_hint="domain-quota-window",
            attempt_count=0,
        ),
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=5):
        result = diagnose_frontier(5, db=db)

    assert result["item"]["next_eligible_at"] == quota_release.isoformat()
    assert result["item"]["suppression_hint"] == "domain-quota-window"
```

- [ ] **Step 2: Run test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_diagnostics.py::test_diagnose_quota_blocked_item_exposes_next_eligible_at -v
```

Expected: PASS (the route already serializes `next_eligible_at` from the projected item — this test locks that contract).

- [ ] **Step 3: Commit**

```bash
git add tests/unit/test_frontier_diagnostics.py
git commit -m "test: lock quota-blocked diagnostics next_eligible_at contract"
```

## Task 5: Run full regression

**Files:**
- Modify: none

- [ ] **Step 1: Run the full frontier runner and diagnostics test suites**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_runner.py tests/unit/test_frontier_diagnostics.py tests/unit/test_readiness.py -v
```

Expected: PASS.

- [ ] **Step 2: Run the full unit suite**

Run:

```bash
python3 -m pytest tests/unit -v
```

Expected: PASS.

- [ ] **Step 3: Commit the plan**

```bash
git add docs/superpowers/plans/2026-04-24-scheduler-next-eligible-at-policy-mvp.md
git commit -m "docs: record next-eligible-at policy implementation plan"
```
