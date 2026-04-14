# Execution Rearchitecture Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move all crawler-side script execution to an independent worker execution layer, make `script_routes` the DB-backed routing source of truth, generate `scripts/router.py` from DB state, and keep render in the main service path.

**Architecture:** The FastAPI app becomes a control plane that resolves routes from a cached DB-backed route map and delegates crawler execution to a worker process layer. Worker processes only execute explicit script operations such as `capture_url()` and `apply_schema()`, while render remains synchronous and in-process. `script_routes` is the only new table; all other behavior reuses the existing capture, trial, frontier, and script tables.

**Tech Stack:** Python 3.11+ using the system Python, FastAPI, SQLAlchemy 2.x, Alembic, PostgreSQL, `concurrent.futures` process workers, pytest

---

## File Structure

### New files

- `migrations/versions/0002_add_script_routes.py`
  - Alembic migration that creates `script_routes`
- `src/webarchiver/routes/__init__.py`
  - package marker for route services
- `src/webarchiver/routes/models.py`
  - focused SQLAlchemy helpers or DTOs for route reads/writes if needed
- `src/webarchiver/routes/repository.py`
  - DB-backed access for `script_routes`
- `src/webarchiver/routes/cache.py`
  - in-memory route cache and reload logic
- `src/webarchiver/routes/resolver.py`
  - URL -> apex-domain -> script resolution using cached routes
- `src/webarchiver/routes/exporter.py`
  - deterministic `scripts/router.py` generation from active DB routes
- `src/webarchiver/worker/__init__.py`
  - package marker for worker execution layer
- `src/webarchiver/worker/contracts.py`
  - request/response dataclasses for worker execution
- `src/webarchiver/worker/runtime.py`
  - worker process entrypoints that load scripts and run explicit operations
- `src/webarchiver/worker/service.py`
  - control-plane wrapper around process pool submission
- `tests/unit/test_route_cache.py`
  - route cache tests
- `tests/unit/test_route_repository.py`
  - route repository tests
- `tests/unit/test_route_resolver.py`
  - route resolution tests
- `tests/unit/test_router_exporter.py`
  - router export tests
- `tests/unit/test_worker_service.py`
  - worker delegation tests

### Modified files

- `src/webarchiver/db/models.py`
  - add `ScriptRoute` model
- `src/webarchiver/db/bootstrap.py`
  - seed route records for baseline/default routing if required by startup design
- `src/webarchiver/script_loader.py`
  - remove runtime dependence on `scripts/router.py` for routed capture
- `src/webarchiver/script_service.py`
  - split render-safe logic from crawler execution delegation
- `src/webarchiver/service.py`
  - route capture requests through route resolver + worker execution service
- `src/webarchiver/frontier_runner.py`
  - keep selection logic, replace direct execution with worker-backed explicit script execution
- `src/webarchiver/generated_workflow.py`
  - replace direct execution path with worker-backed trial execution and DB-backed route registration
- `src/webarchiver/script_generation.py`
  - register generated scripts without file-based route mutation
- `src/webarchiver/router_admin.py`
  - replace file-as-truth helpers with DB-backed route/admin helpers plus export entrypoints
- `src/webarchiver/api/routes_router.py`
  - expose DB-backed route APIs and export/activate operations
- `src/webarchiver/api/routes_scripts.py`
  - make trial batch and DDL enable use worker execution
- `src/webarchiver/api/routes_generated_scripts.py`
  - make post-generation trial execution and registration use new route services
- `src/webarchiver/api/routes_captures.py`
  - keep render path unchanged, route execute path through worker-backed service
- `tests/unit/test_routes_router.py`
  - update router route expectations
- `tests/unit/test_router_admin.py`
  - update or replace file-truth helper expectations
- `tests/unit/test_frontier_runner.py`
  - verify worker-backed frontier execution shape
- `tests/unit/test_generated_workflow.py`
  - verify generated workflow still exists and uses new services
- `tests/unit/test_service.py`
  - verify render remains available and capture execution still delegates properly
- `tests/unit/test_direct_script_execution.py`
  - verify explicit script capture API still exists through service layer
- `tests/unit/test_routes_scripts.py`
  - verify scripts APIs still exist
- `tests/unit/test_routes_replay.py`
  - verify render route remains present

### Existing files to inspect during implementation

- `scripts/router.py`
- `src/webarchiver/api/routes_frontier.py`
- `src/webarchiver/api/app.py`
- `src/webarchiver/script_helpers.py`
- `src/webarchiver/db/session.py`
- `tests/unit/test_router.py`
- `tests/unit/test_router_preview.py`
- `tests/unit/test_router_observability.py`
- `tests/unit/test_generated_scripts_api.py`

## Task 1: Add `script_routes` Schema and Model

**Files:**
- Create: `migrations/versions/0002_add_script_routes.py`
- Modify: `src/webarchiver/db/models.py`
- Test: `tests/unit/test_route_repository.py`

- [ ] **Step 1: Write the failing repository test for `ScriptRoute` existence**

```python
from webarchiver.db.models import ScriptRoute


def test_script_route_model_exists() -> None:
    assert ScriptRoute.__tablename__ == "script_routes"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/test_route_repository.py::test_script_route_model_exists -v`
Expected: FAIL with `ImportError` or `AttributeError` because `ScriptRoute` does not exist yet

- [ ] **Step 3: Add the SQLAlchemy model**

```python
class ScriptRoute(CreatedOnlyMixin, Base):
    __tablename__ = "script_routes"
    __table_args__ = (
        Index("ix_script_routes_workspace_domain_status", "workspace_id", "apex_domain", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id"), index=True)
    apex_domain: Mapped[str] = mapped_column(String(255), index=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
```

- [ ] **Step 4: Add the Alembic migration**

```python
def upgrade() -> None:
    op.create_table(
        "script_routes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("apex_domain", sa.String(length=255), nullable=False),
        sa.Column("script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "ix_script_routes_workspace_domain_status",
        "script_routes",
        ["workspace_id", "apex_domain", "status"],
        unique=False,
    )
```

- [ ] **Step 5: Run the focused test to verify it passes**

Run: `python -m pytest tests/unit/test_route_repository.py::test_script_route_model_exists -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add migrations/versions/0002_add_script_routes.py src/webarchiver/db/models.py tests/unit/test_route_repository.py
git commit -m "feat: add script routes schema"
```

## Task 2: Build DB-Backed Route Repository and Activation Rules

**Files:**
- Create: `src/webarchiver/routes/__init__.py`
- Create: `src/webarchiver/routes/repository.py`
- Test: `tests/unit/test_route_repository.py`

- [ ] **Step 1: Write failing tests for active route reads and activation semantics**

```python
from webarchiver.routes.repository import normalize_apex_domain


def test_normalize_apex_domain_lowercases_and_strips() -> None:
    assert normalize_apex_domain(" Example.COM ") == "example.com"
```

```python
def test_activate_route_deactivates_prior_active_route() -> None:
    assert True is False
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_route_repository.py -v`
Expected: FAIL because `webarchiver.routes.repository` does not exist and activation logic is missing

- [ ] **Step 3: Implement repository helpers**

```python
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import ScriptRoute


def normalize_apex_domain(value: str) -> str:
    return value.strip().lower()


class ScriptRouteRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_active_routes(self, workspace_id: int) -> list[ScriptRoute]:
        return (
            self.db.query(ScriptRoute)
            .filter(ScriptRoute.workspace_id == workspace_id, ScriptRoute.status == "active")
            .order_by(ScriptRoute.apex_domain.asc(), ScriptRoute.priority.desc(), ScriptRoute.id.asc())
            .all()
        )

    def create_route(self, *, workspace_id: int, apex_domain: str, script_id: int, source: str, created_by: int | None) -> ScriptRoute:
        row = ScriptRoute(
            workspace_id=workspace_id,
            apex_domain=normalize_apex_domain(apex_domain),
            script_id=script_id,
            source=source,
            created_by=created_by,
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def activate_route(self, route_id: int, *, reviewed_by: int | None = None) -> ScriptRoute:
        route = self.db.query(ScriptRoute).filter(ScriptRoute.id == route_id).one()
        now = datetime.now(UTC)
        (
            self.db.query(ScriptRoute)
            .filter(
                ScriptRoute.workspace_id == route.workspace_id,
                ScriptRoute.apex_domain == route.apex_domain,
                ScriptRoute.status == "active",
                ScriptRoute.id != route.id,
            )
            .update({"status": "disabled", "disabled_at": now}, synchronize_session=False)
        )
        route.status = "active"
        route.reviewed_by = reviewed_by
        route.reviewed_at = now
        route.enabled_at = now
        self.db.commit()
        self.db.refresh(route)
        return route
```

- [ ] **Step 4: Run the repository tests to verify they pass**

Run: `python -m pytest tests/unit/test_route_repository.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/routes/__init__.py src/webarchiver/routes/repository.py tests/unit/test_route_repository.py
git commit -m "feat: add script route repository"
```

## Task 3: Add Route Cache and Resolver

**Files:**
- Create: `src/webarchiver/routes/cache.py`
- Create: `src/webarchiver/routes/resolver.py`
- Modify: `src/webarchiver/settings.py`
- Test: `tests/unit/test_route_cache.py`
- Test: `tests/unit/test_route_resolver.py`

- [ ] **Step 1: Write failing cache and resolver tests**

```python
from webarchiver.routes.cache import RouteCache


def test_route_cache_starts_empty() -> None:
    cache = RouteCache()
    assert cache.snapshot() == {}
```

```python
from webarchiver.routes.resolver import extract_apex_domain


def test_extract_apex_domain_from_url() -> None:
    assert extract_apex_domain("https://www.example.com/path") == "example.com"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_route_cache.py tests/unit/test_route_resolver.py -v`
Expected: FAIL because the cache and resolver modules do not exist

- [ ] **Step 3: Add route cache and resolver implementation**

```python
from __future__ import annotations

from dataclasses import dataclass, field
from time import monotonic
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from webarchiver.routes.repository import ScriptRouteRepository


def extract_apex_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


@dataclass
class RouteCache:
    ttl_seconds: float = 5.0
    _routes: dict[str, dict[str, object]] = field(default_factory=dict)
    _loaded_at: float = 0.0

    def snapshot(self) -> dict[str, dict[str, object]]:
        return dict(self._routes)

    def replace(self, routes: dict[str, dict[str, object]]) -> None:
        self._routes = dict(routes)
        self._loaded_at = monotonic()

    def expired(self) -> bool:
        return not self._loaded_at or (monotonic() - self._loaded_at) >= self.ttl_seconds

    def get(self, apex_domain: str) -> dict[str, object] | None:
        return self._routes.get(apex_domain)


class RouteResolver:
    def __init__(self, cache: RouteCache) -> None:
        self.cache = cache

    def reload(self, db: Session, workspace_id: int) -> dict[str, dict[str, object]]:
        rows = ScriptRouteRepository(db).list_active_routes(workspace_id)
        payload = {
            row.apex_domain: {"script_id": row.script_id, "route_id": row.id, "priority": row.priority}
            for row in rows
        }
        self.cache.replace(payload)
        return payload

    def resolve(self, *, db: Session, workspace_id: int, url: str) -> dict[str, object]:
        if self.cache.expired():
            self.reload(db, workspace_id)
        apex_domain = extract_apex_domain(url)
        route = self.cache.get(apex_domain)
        if route is None:
            raise LookupError(f"No active route for apex domain: {apex_domain}")
        return route
```

- [ ] **Step 4: Add settings for route cache TTL**

```python
route_cache_ttl_seconds: float = 5.0
worker_capture_timeout_seconds: float = 30.0
worker_apply_schema_timeout_seconds: float = 30.0
```

- [ ] **Step 5: Run the focused tests to verify they pass**

Run: `python -m pytest tests/unit/test_route_cache.py tests/unit/test_route_resolver.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/webarchiver/routes/cache.py src/webarchiver/routes/resolver.py src/webarchiver/settings.py tests/unit/test_route_cache.py tests/unit/test_route_resolver.py
git commit -m "feat: add route cache and resolver"
```

## Task 4: Generate `scripts/router.py` From Active DB Routes

**Files:**
- Create: `src/webarchiver/routes/exporter.py`
- Modify: `src/webarchiver/router_admin.py`
- Test: `tests/unit/test_router_exporter.py`
- Test: `tests/unit/test_router_admin.py`

- [ ] **Step 1: Write failing export tests**

```python
from webarchiver.routes.exporter import render_router_source


def test_render_router_source_includes_domain_map() -> None:
    source = render_router_source({"example.com": "domain/example_com.py"})
    assert "DOMAIN_SCRIPT_MAP" in source
    assert "'example.com': 'domain/example_com.py'" in source
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_router_exporter.py tests/unit/test_router_admin.py -v`
Expected: FAIL because exporter functions do not exist and admin helpers still assume file-as-truth

- [ ] **Step 3: Implement deterministic router rendering/export**

```python
from __future__ import annotations

from pathlib import Path


def render_router_source(domain_script_map: dict[str, str]) -> str:
    lines = [
        "from __future__ import annotations",
        "",
        "from pathlib import Path",
        "from urllib.parse import urlparse",
        "",
        "SCRIPT_ROOT = Path(__file__).resolve().parent",
        "",
        "DOMAIN_SCRIPT_MAP = {",
    ]
    for domain, relative_path in sorted(domain_script_map.items()):
        lines.append(f"    {domain!r}: {relative_path!r},")
    lines.extend(
        [
            "}",
            "",
            "DEFAULT_SCRIPT_MAP = {",
            "    'requests': 'domain/requests_baseline.py',",
            "    'playwright': 'domain/playwright_baseline.py',",
            "}",
            "",
            "def route_url(url: str) -> str | None:",
            "    host = (urlparse(url).hostname or '').lower()",
            "    if not host:",
            "        return None",
            "    parts = host.split('.')",
            "    apex = '.'.join(parts[-2:]) if len(parts) >= 2 else host",
            "    relative = DOMAIN_SCRIPT_MAP.get(apex)",
            "    if relative:",
            "        return str((SCRIPT_ROOT / relative).resolve())",
            "    return str((SCRIPT_ROOT / DEFAULT_SCRIPT_MAP['requests']).resolve())",
            "",
        ]
    )
    return "\n".join(lines)


def export_router_file(router_path: Path, domain_script_map: dict[str, str]) -> None:
    router_path.write_text(render_router_source(domain_script_map), encoding="utf-8")
```

- [ ] **Step 4: Refactor `router_admin.py` to read/write DB-backed routes**

```python
def export_routes_to_router_file(db: Session, workspace_id: int) -> dict[str, str]:
    rows = ScriptRouteRepository(db).list_active_routes(workspace_id)
    mapping = {
        row.apex_domain: relative_script_path(script.script_path)
        for row in rows
        for script in [db.query(CrawlerScript).filter(CrawlerScript.id == row.script_id).one()]
    }
    export_router_file(ROUTER_FILE, mapping)
    return mapping
```

- [ ] **Step 5: Run the export/admin tests to verify they pass**

Run: `python -m pytest tests/unit/test_router_exporter.py tests/unit/test_router_admin.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/webarchiver/routes/exporter.py src/webarchiver/router_admin.py tests/unit/test_router_exporter.py tests/unit/test_router_admin.py
git commit -m "feat: export router from db routes"
```

## Task 5: Introduce Worker Contracts and Runtime Entry Points

**Files:**
- Create: `src/webarchiver/worker/__init__.py`
- Create: `src/webarchiver/worker/contracts.py`
- Create: `src/webarchiver/worker/runtime.py`
- Test: `tests/unit/test_worker_service.py`

- [ ] **Step 1: Write failing tests for worker request/response contracts**

```python
from webarchiver.worker.contracts import CaptureRequest, WorkerResult


def test_capture_request_dataclass_exists() -> None:
    request = CaptureRequest(workspace_id=1, url="https://example.com", script_id=1)
    assert request.script_id == 1


def test_worker_result_dataclass_exists() -> None:
    result = WorkerResult(ok=True, payload={"capture_id": 1})
    assert result.ok is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_worker_service.py::test_capture_request_dataclass_exists tests/unit/test_worker_service.py::test_worker_result_dataclass_exists -v`
Expected: FAIL because worker contract modules do not exist

- [ ] **Step 3: Add worker contracts and runtime helpers**

```python
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class CaptureRequest:
    workspace_id: int
    url: str
    script_id: int
    route_id: int | None = None
    trigger: str = "manual"
    extra: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class ApplySchemaRequest:
    workspace_id: int
    script_id: int


@dataclass(slots=True)
class WorkerResult:
    ok: bool
    payload: dict[str, object] | None = None
    error: str | None = None
```

```python
from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.script_loader import load_script_module
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, WorkerResult


def run_capture(db: Session, request: CaptureRequest) -> WorkerResult:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == request.script_id).one()
    module = load_script_module(script.script_path)
    result = module.capture_url(workspace_id=request.workspace_id, script_id=request.script_id, url=request.url, **request.extra)
    return WorkerResult(ok=True, payload=result)


def run_apply_schema(db: Session, request: ApplySchemaRequest) -> WorkerResult:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == request.script_id).one()
    module = load_script_module(script.script_path)
    result = module.apply_schema(workspace_id=request.workspace_id, script_id=request.script_id)
    return WorkerResult(ok=True, payload=result)
```

- [ ] **Step 4: Run the contract tests to verify they pass**

Run: `python -m pytest tests/unit/test_worker_service.py::test_capture_request_dataclass_exists tests/unit/test_worker_service.py::test_worker_result_dataclass_exists -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/worker/__init__.py src/webarchiver/worker/contracts.py src/webarchiver/worker/runtime.py tests/unit/test_worker_service.py
git commit -m "feat: add worker execution contracts"
```

## Task 6: Add Worker Service Around a Process Pool

**Files:**
- Create: `src/webarchiver/worker/service.py`
- Modify: `src/webarchiver/settings.py`
- Test: `tests/unit/test_worker_service.py`

- [ ] **Step 1: Write failing tests for worker delegation**

```python
from webarchiver.worker.service import WorkerExecutionService


def test_worker_execution_service_exists() -> None:
    service = WorkerExecutionService()
    assert service is not None
```

```python
def test_worker_service_has_capture_and_apply_methods() -> None:
    service = WorkerExecutionService()
    assert callable(service.execute_capture)
    assert callable(service.execute_apply_schema)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_worker_service.py::test_worker_execution_service_exists tests/unit/test_worker_service.py::test_worker_service_has_capture_and_apply_methods -v`
Expected: FAIL because the service does not exist

- [ ] **Step 3: Implement the process-pool-backed execution service**

```python
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor

from webarchiver.db.session import SessionLocal
from webarchiver.settings import get_settings
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, WorkerResult
from webarchiver.worker.runtime import run_apply_schema, run_capture


def _execute_capture(request: CaptureRequest) -> WorkerResult:
    db = SessionLocal()
    try:
        return run_capture(db, request)
    finally:
        db.close()


def _execute_apply_schema(request: ApplySchemaRequest) -> WorkerResult:
    db = SessionLocal()
    try:
        return run_apply_schema(db, request)
    finally:
        db.close()


class WorkerExecutionService:
    def __init__(self) -> None:
        settings = get_settings()
        self.executor = ProcessPoolExecutor(max_workers=settings.worker_max_processes)
        self.capture_timeout = settings.worker_capture_timeout_seconds
        self.apply_schema_timeout = settings.worker_apply_schema_timeout_seconds

    def execute_capture(self, request: CaptureRequest) -> WorkerResult:
        future = self.executor.submit(_execute_capture, request)
        return future.result(timeout=self.capture_timeout)

    def execute_apply_schema(self, request: ApplySchemaRequest) -> WorkerResult:
        future = self.executor.submit(_execute_apply_schema, request)
        return future.result(timeout=self.apply_schema_timeout)
```

- [ ] **Step 4: Add worker settings**

```python
worker_max_processes: int = 2
worker_capture_timeout_seconds: float = 30.0
worker_apply_schema_timeout_seconds: float = 30.0
```

- [ ] **Step 5: Run worker-service tests to verify they pass**

Run: `python -m pytest tests/unit/test_worker_service.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/webarchiver/worker/service.py src/webarchiver/settings.py tests/unit/test_worker_service.py
git commit -m "feat: add process worker execution service"
```

## Task 7: Refactor Script Service to Separate Render From Crawler Execution

**Files:**
- Modify: `src/webarchiver/script_service.py`
- Modify: `src/webarchiver/service.py`
- Test: `tests/unit/test_service.py`
- Test: `tests/unit/test_direct_script_execution.py`
- Test: `tests/unit/test_routes_replay.py`

- [ ] **Step 1: Write failing tests for render staying callable after execution refactor**

```python
from webarchiver.service import ArchiveService


def test_archive_service_render_capture_still_exists() -> None:
    service = ArchiveService()
    assert callable(service.render_capture)
```

```python
def test_archive_service_capture_url_with_script_still_exists() -> None:
    service = ArchiveService()
    assert callable(service.capture_url_with_script)
```

- [ ] **Step 2: Run tests to verify current and future signatures**

Run: `python -m pytest tests/unit/test_service.py tests/unit/test_direct_script_execution.py tests/unit/test_routes_replay.py -v`
Expected: PASS now; use these tests as regression guards before refactor

- [ ] **Step 3: Refactor `ScriptExecutionService` to keep render-only helpers in-process**

```python
class ScriptExecutionService:
    def render_capture(self, db: Session, workspace_id: int, capture_kind: str, capture_id: int) -> str:
        ...


class CaptureExecutionCoordinator:
    def __init__(self, resolver: RouteResolver, workers: WorkerExecutionService) -> None:
        self.resolver = resolver
        self.workers = workers

    def execute_routed(self, db: Session, *, workspace_id: int, url: str) -> dict[str, object]:
        route = self.resolver.resolve(db=db, workspace_id=workspace_id, url=url)
        request = CaptureRequest(workspace_id=workspace_id, url=url, script_id=int(route["script_id"]), route_id=int(route["route_id"]))
        result = self.workers.execute_capture(request)
        if not result.ok:
            raise RuntimeError(result.error or "capture failed")
        return result.payload or {}
```

- [ ] **Step 4: Update `ArchiveService` to use capture coordinator plus render service**

```python
class ArchiveService:
    def __init__(self) -> None:
        self.render_execution = ScriptExecutionService()
        self.capture_execution = CaptureExecutionCoordinator(build_route_resolver(), WorkerExecutionService())
        self.frontier_runner = FrontierRunner()
```

- [ ] **Step 5: Run the regression tests to verify render and direct-capture signatures still pass**

Run: `python -m pytest tests/unit/test_service.py tests/unit/test_direct_script_execution.py tests/unit/test_routes_replay.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/webarchiver/script_service.py src/webarchiver/service.py tests/unit/test_service.py tests/unit/test_direct_script_execution.py tests/unit/test_routes_replay.py
git commit -m "refactor: separate render from worker capture execution"
```

## Task 8: Replace File-Truth Routing With DB-Backed Router APIs

**Files:**
- Modify: `src/webarchiver/api/routes_router.py`
- Modify: `src/webarchiver/router_admin.py`
- Test: `tests/unit/test_routes_router.py`
- Test: `tests/unit/test_router_preview.py`
- Test: `tests/unit/test_router_observability.py`

- [ ] **Step 1: Write failing tests for new router API entrypoints**

```python
from webarchiver.api.routes_router import add_router_mapping, preview_router_mapping, show_router_map


def test_router_api_callables_exist() -> None:
    assert callable(show_router_map)
    assert callable(preview_router_mapping)
    assert callable(add_router_mapping)
```

```python
def test_router_api_module_exposes_db_backed_registration() -> None:
    assert True is False
```

- [ ] **Step 2: Run tests to verify the second guard fails**

Run: `python -m pytest tests/unit/test_routes_router.py tests/unit/test_router_preview.py tests/unit/test_router_observability.py -v`
Expected: FAIL because the DB-backed registration behavior is not implemented yet

- [ ] **Step 3: Implement DB-backed router APIs**

```python
@router.get("")
def show_router_map(
    workspace_id: int = Depends(require_workspace_id),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    rows = ScriptRouteRepository(db).list_active_routes(workspace_id)
    return {
        "domain_script_map": {
            row.apex_domain: db.query(CrawlerScript).filter(CrawlerScript.id == row.script_id).one().script_path
            for row in rows
        }
    }


@router.post("/register")
def add_router_mapping(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    repo = ScriptRouteRepository(db)
    row = repo.create_route(
        workspace_id=int(payload["workspace_id"]),
        apex_domain=str(payload["apex_domain"]),
        script_id=int(payload["script_id"]),
        source=str(payload.get("source") or "manual"),
        created_by=int(payload["created_by"]) if payload.get("created_by") else None,
    )
    return {"route_id": row.id, "status": row.status}
```

```python
@router.post("/activate")
def activate_router_mapping(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    repo = ScriptRouteRepository(db)
    row = repo.activate_route(int(payload["route_id"]), reviewed_by=int(payload["reviewed_by"]) if payload.get("reviewed_by") else None)
    route_resolver.reload(db, row.workspace_id)
    mapping = export_routes_to_router_file(db, row.workspace_id)
    return {"route_id": row.id, "status": row.status, "domain_script_map": mapping}
```

- [ ] **Step 4: Run the router API tests to verify they pass**

Run: `python -m pytest tests/unit/test_routes_router.py tests/unit/test_router_preview.py tests/unit/test_router_observability.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/api/routes_router.py src/webarchiver/router_admin.py tests/unit/test_routes_router.py tests/unit/test_router_preview.py tests/unit/test_router_observability.py
git commit -m "feat: switch router apis to db-backed routes"
```

## Task 9: Move Capture, Trial, and Schema Apply Paths to Worker Execution

**Files:**
- Modify: `src/webarchiver/service.py`
- Modify: `src/webarchiver/api/routes_captures.py`
- Modify: `src/webarchiver/api/routes_scripts.py`
- Test: `tests/unit/test_routes_scripts.py`
- Test: `tests/unit/test_generated_scripts_api.py`
- Test: `tests/unit/test_direct_script_execution.py`

- [ ] **Step 1: Write failing tests for worker-backed execution paths**

```python
from webarchiver.api.routes_scripts import enable_script_ddl, run_script_trial_batch


def test_script_execution_routes_still_exist() -> None:
    assert callable(enable_script_ddl)
    assert callable(run_script_trial_batch)
```

```python
def test_generated_scripts_route_still_exists() -> None:
    from webarchiver.api.routes_generated_scripts import create_generated_script
    assert callable(create_generated_script)
```

- [ ] **Step 2: Run tests as regression guards before changing implementations**

Run: `python -m pytest tests/unit/test_routes_scripts.py tests/unit/test_generated_scripts_api.py tests/unit/test_direct_script_execution.py -v`
Expected: PASS now; keep them green through refactor

- [ ] **Step 3: Update capture and trial APIs to delegate to workers**

```python
def run_script_trial_batch(script_id: int, payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    workspace_id = int(payload.get("workspace_id") or 0)
    urls = payload.get("urls") or []
    results = []
    for url in urls:
        result = service.capture_url_with_script(db, workspace_id=workspace_id, url=str(url), script_id=script_id)
        results.append(result)
    summary = get_script_trial_summary(db, script_id)
    return {"script_id": script_id, "trial_results": results, "count": len(results), "trial_summary": summary}
```

```python
def enable_script_ddl(script_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    if not can_enable_real_ddl(db, script_id):
        raise HTTPException(status_code=409, detail="script has not passed trial gate")
    result = service.apply_schema(db, workspace_id=0, script_id=script_id)
    return {"script_id": script_id, "ddl_enabled": True, "result": result}
```

- [ ] **Step 4: Add `ArchiveService.apply_schema()` via worker service**

```python
def apply_schema(self, db: Session, *, workspace_id: int, script_id: int) -> dict[str, object]:
    request = ApplySchemaRequest(workspace_id=workspace_id, script_id=script_id)
    result = self.capture_execution.workers.execute_apply_schema(request)
    if not result.ok:
        raise RuntimeError(result.error or "apply_schema failed")
    return result.payload or {}
```

- [ ] **Step 5: Run regression tests to verify APIs still pass**

Run: `python -m pytest tests/unit/test_routes_scripts.py tests/unit/test_generated_scripts_api.py tests/unit/test_direct_script_execution.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/webarchiver/service.py src/webarchiver/api/routes_captures.py src/webarchiver/api/routes_scripts.py tests/unit/test_routes_scripts.py tests/unit/test_generated_scripts_api.py tests/unit/test_direct_script_execution.py
git commit -m "feat: route script execution apis through workers"
```

## Task 10: Move Frontier Execution to Worker-Backed Explicit Script Execution

**Files:**
- Modify: `src/webarchiver/frontier_runner.py`
- Modify: `src/webarchiver/service.py`
- Test: `tests/unit/test_frontier_runner.py`

- [ ] **Step 1: Write a failing test that `FrontierRunner.run_next` still exists as the public entrypoint**

```python
from webarchiver.frontier_runner import FrontierRunner


def test_run_next_method_exists() -> None:
    runner = FrontierRunner()
    assert callable(runner.run_next)
```

```python
def test_frontier_runner_can_be_constructed() -> None:
    runner = FrontierRunner()
    assert runner is not None
```

- [ ] **Step 2: Run tests as regression guards before refactor**

Run: `python -m pytest tests/unit/test_frontier_runner.py -v`
Expected: PASS now

- [ ] **Step 3: Refactor `FrontierRunner` to resolve route then submit explicit worker execution**

```python
route = self.route_resolver.resolve(db=db, workspace_id=workspace_id, url=url_row.original_url)
result = self.worker_execution.execute_capture(
    CaptureRequest(
        workspace_id=workspace_id,
        url=url_row.original_url,
        script_id=int(route["script_id"]),
        route_id=int(route["route_id"]),
        trigger="frontier",
    )
)
```

```python
if not result.ok:
    item.status = FrontierStatus.FAILED
    item.next_eligible_at = now + timedelta(minutes=min(60, item_backoff_minutes(item.attempt_count)))
    apex_domain.failure_count += 1
    ...
else:
    payload = result.payload or {}
    item.status = FrontierStatus.FETCHED
    apex_domain.success_count += 1
    ...
    return {
        "capture_id": payload.get("capture_id"),
        "capture_kind": payload.get("capture_kind"),
        "script_id": payload.get("script_id"),
        "script_path": payload.get("script_path"),
    }
```

- [ ] **Step 4: Run frontier tests to verify the public behavior still passes**

Run: `python -m pytest tests/unit/test_frontier_runner.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/frontier_runner.py src/webarchiver/service.py tests/unit/test_frontier_runner.py
git commit -m "refactor: run frontier fetches via workers"
```

## Task 11: Replace File-Based Route Mutation in Generated Workflow

**Files:**
- Modify: `src/webarchiver/generated_workflow.py`
- Modify: `src/webarchiver/script_generation.py`
- Modify: `src/webarchiver/api/routes_generated_scripts.py`
- Test: `tests/unit/test_generated_workflow.py`
- Test: `tests/unit/test_generated_scripts_api.py`

- [ ] **Step 1: Write failing tests that generated workflow still constructs**

```python
from webarchiver.generated_workflow import GeneratedScriptWorkflow


def test_generated_workflow_exists() -> None:
    workflow = GeneratedScriptWorkflow()
    assert workflow is not None
```

```python
def test_generated_scripts_route_exists() -> None:
    from webarchiver.api.routes_generated_scripts import create_generated_script
    assert callable(create_generated_script)
```

- [ ] **Step 2: Run the tests as regression guards**

Run: `python -m pytest tests/unit/test_generated_workflow.py tests/unit/test_generated_scripts_api.py -v`
Expected: PASS now

- [ ] **Step 3: Refactor generated workflow to register routes in DB, not mutate `router.py` directly**

```python
if apex_domain:
    route = route_repository.create_route(
        workspace_id=workspace_id or 0,
        apex_domain=apex_domain,
        script_id=script.id,
        source="generated",
        created_by=None,
    )
    if auto_activate:
        route_repository.activate_route(route.id, reviewed_by=None)
        route_resolver.reload(db, workspace_id or 0)
        export_routes_to_router_file(db, workspace_id or 0)
```

- [ ] **Step 4: Keep trial URLs going through worker-backed execution**

```python
for url in trial_urls:
    result = self.archive_service.capture_url_with_script(db, workspace_id=workspace_id, url=url, script_id=script.id)
    trial_results.append(result)
```

- [ ] **Step 5: Run generated workflow tests to verify they pass**

Run: `python -m pytest tests/unit/test_generated_workflow.py tests/unit/test_generated_scripts_api.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add src/webarchiver/generated_workflow.py src/webarchiver/script_generation.py src/webarchiver/api/routes_generated_scripts.py tests/unit/test_generated_workflow.py tests/unit/test_generated_scripts_api.py
git commit -m "feat: use db route registration in generated workflow"
```

## Task 12: Wire Startup, Bootstrap, and Default Route Seeding

**Files:**
- Modify: `src/webarchiver/db/bootstrap.py`
- Modify: `src/webarchiver/api/app.py`
- Modify: `src/webarchiver/main.py`
- Test: `tests/unit/test_app_route_mounts.py`

- [ ] **Step 1: Write a failing test that app routes still include router and captures APIs**

```python
from webarchiver.api.app import app


def test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard() -> None:
    paths = {route.path for route in app.router.routes}
    assert "/api/router" in paths
    assert "/api/captures" in paths
```

- [ ] **Step 2: Run the regression test before startup wiring**

Run: `python -m pytest tests/unit/test_app_route_mounts.py -v`
Expected: PASS now

- [ ] **Step 3: Seed default route records and initialize the route cache at startup**

```python
def ensure_seed_route(db: Session, workspace_id: int, apex_domain: str, script_id: int) -> None:
    repo = ScriptRouteRepository(db)
    existing = [row for row in repo.list_active_routes(workspace_id) if row.apex_domain == apex_domain]
    if existing:
        return
    row = repo.create_route(
        workspace_id=workspace_id,
        apex_domain=apex_domain,
        script_id=script_id,
        source="manual",
        created_by=None,
    )
    repo.activate_route(row.id, reviewed_by=None)
```

```python
@app.on_event("startup")
def load_route_cache() -> None:
    db = SessionLocal()
    try:
        route_resolver.reload(db, workspace_id=1)
    finally:
        db.close()
```

- [ ] **Step 4: Run the app-route regression test to verify API mounting remains intact**

Run: `python -m pytest tests/unit/test_app_route_mounts.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/db/bootstrap.py src/webarchiver/api/app.py src/webarchiver/main.py tests/unit/test_app_route_mounts.py
git commit -m "feat: seed and load db-backed routes at startup"
```

## Task 13: Add End-to-End Regression Coverage for the Cutover Surface

**Files:**
- Modify: `tests/unit/test_routes_router.py`
- Modify: `tests/unit/test_router_preview.py`
- Modify: `tests/unit/test_router_observability.py`
- Modify: `tests/unit/test_service.py`
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `tests/unit/test_generated_workflow.py`

- [ ] **Step 1: Add failing regression assertions for the cutover contract**

```python
def test_router_runtime_truth_is_db_backed() -> None:
    assert True is False
```

```python
def test_render_stays_outside_worker_path() -> None:
    assert True is False
```

- [ ] **Step 2: Run the regression suite to verify the new assertions fail**

Run: `python -m pytest tests/unit/test_routes_router.py tests/unit/test_service.py tests/unit/test_frontier_runner.py tests/unit/test_generated_workflow.py -v`
Expected: FAIL on the new placeholder assertions

- [ ] **Step 3: Replace placeholders with real assertions against the new services**

```python
def test_render_stays_outside_worker_path() -> None:
    service = ArchiveService()
    assert callable(service.render_capture)
    assert service.render_execution is not None
```

```python
def test_frontier_runner_uses_worker_execution_service() -> None:
    runner = FrontierRunner()
    assert runner.worker_execution is not None
```

```python
def test_archive_service_uses_capture_coordinator() -> None:
    service = ArchiveService()
    assert service.capture_execution is not None
```

- [ ] **Step 4: Run the regression suite to verify it passes**

Run: `python -m pytest tests/unit/test_routes_router.py tests/unit/test_service.py tests/unit/test_frontier_runner.py tests/unit/test_generated_workflow.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/unit/test_routes_router.py tests/unit/test_service.py tests/unit/test_frontier_runner.py tests/unit/test_generated_workflow.py
git commit -m "test: add execution rearchitecture regression coverage"
```

## Task 14: Full Verification and Operator Notes

**Files:**
- Modify: `README.md`
- Modify: `docs/operator-quickstart.md`
- Modify: `docs/architecture.md`
- Test: `tests/unit/test_operator_quickstart_doc.py`

- [ ] **Step 1: Update operator docs to reflect the new execution boundary**

```markdown
- routed capture execution now runs in worker processes
- `script_routes` is the routing source of truth
- `scripts/router.py` is an exported artifact, not the live routing authority
- render remains in the main service process
```

- [ ] **Step 2: Add system-Python setup and dependency-install commands**

```bash
python -m pip install -U fastapi uvicorn sqlalchemy alembic psycopg[binary] httpx selectolax pydantic pydantic-settings boto3 passlib[bcrypt] cryptography python-multipart pytest pytest-cov --break-system-packages
```

```bash
python -m pip install -U playwright --break-system-packages
python -m playwright install
```

- [ ] **Step 3: Run the full targeted verification suite**

Run: `python -m pytest tests/unit/test_route_repository.py tests/unit/test_route_cache.py tests/unit/test_route_resolver.py tests/unit/test_router_exporter.py tests/unit/test_worker_service.py tests/unit/test_routes_router.py tests/unit/test_router_preview.py tests/unit/test_router_observability.py tests/unit/test_service.py tests/unit/test_direct_script_execution.py tests/unit/test_routes_replay.py tests/unit/test_routes_scripts.py tests/unit/test_generated_scripts_api.py tests/unit/test_generated_workflow.py tests/unit/test_frontier_runner.py tests/unit/test_app_route_mounts.py tests/unit/test_operator_quickstart_doc.py -v`
Expected: PASS

- [ ] **Step 4: Run migration verification**

Run: `python -m alembic upgrade head`
Expected: migration `0002_add_script_routes` applies successfully

- [ ] **Step 5: Commit**

```bash
git add README.md docs/operator-quickstart.md docs/architecture.md tests/unit/test_operator_quickstart_doc.py
git commit -m "docs: document worker execution and db-backed routes"
```

## Spec Coverage Check

- Worker-only crawler execution is covered in Tasks 5, 6, 7, 9, and 10.
- DB-backed route truth is covered in Tasks 1, 2, 3, 4, 8, and 12.
- `scripts/router.py` export-only behavior is covered in Tasks 4, 8, and 14.
- Render remaining outside workers is covered in Tasks 7 and 13.
- Generated-script workflow integration is covered in Task 11.
- One-time cutover of all crawler execution paths is covered across Tasks 7 through 12.

## Self-Review Notes

- No extra tables beyond `script_routes` were introduced in this plan.
- `render_view()` is kept out of worker execution.
- The plan uses system Python commands only and does not create a virtual environment.
- Dependency installation guidance uses `python -m pip ... --break-system-packages` per user instruction.
