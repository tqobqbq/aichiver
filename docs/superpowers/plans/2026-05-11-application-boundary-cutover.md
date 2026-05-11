# Application Boundary Cutover Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `webarchiver.application.*` the default internal orchestration entry point while keeping root-level imports as legacy compatibility surfaces.

**Architecture:** The application layer remains the real implementation for archive service, script execution, frontier execution, and generated workflow. API routes continue to share objects from `webarchiver.api.runtime`; root-level modules become compatibility facades that do not compose through other root-level facades.

**Tech Stack:** Python 3, FastAPI route modules, SQLAlchemy model tests, pytest, existing WebArchiver application services.

---

## File Structure

### Modified files

- `src/webarchiver/service.py` - keep `ArchiveService` compatibility import while composing directly with application-layer defaults.
- `src/webarchiver/frontier_runner.py` - keep `FrontierRunner` compatibility import while composing directly with application-layer script execution defaults.
- `src/webarchiver/generated_workflow.py` - keep `GeneratedScriptWorkflow` and `generate_extractor` compatibility while using application-layer archive service defaults.
- `tests/unit/test_application_import_boundary.py` - enforce preferred internal import direction and compatibility-module limits.
- `tests/unit/test_application_imports.py` - keep this as the small legacy compatibility test surface.
- `tests/unit/test_service.py` - migrate primary `ArchiveService` behavior tests to application-layer imports.
- `tests/unit/test_generated_workflow.py` - migrate primary workflow behavior tests to application-layer imports and explicit dependency injection.
- `tests/unit/test_generated_workflow_metadata.py` - migrate metadata workflow behavior tests to application-layer imports and explicit dependency injection.
- `tests/unit/test_script_service.py` - migrate primary `ScriptExecutionService` behavior tests to application-layer imports and constructor injection.
- `tests/unit/test_frontier_runner.py` - migrate primary `FrontierRunner` behavior tests to application-layer imports and constructor injection.
- `tests/unit/test_route_package_e2e.py` - migrate route-package script execution import to application-layer imports.
- `docs/current-state-and-architecture-debt.md` - update the phase 2 boundary debt language after code and tests are aligned.
- `docs/repository-structure.md` - clarify that root-level orchestration modules are compatibility surfaces, not primary implementation locations.

### Files that should not change

- Do not edit migration files.
- Do not remove `src/webarchiver/routes/` or `script_routes`.
- Do not remove `scripts/router.py`.
- Do not add route package manifest files.

---

## Task 1: Add Failing Boundary Tests

**Files:**
- Modify: `tests/unit/test_application_import_boundary.py`

- [ ] **Step 1: Write the failing boundary tests**

Add these imports and helper data near the top of `tests/unit/test_application_import_boundary.py`:

```python
PRIMARY_ORCHESTRATION_TESTS = {
    "tests/unit/test_service.py": "from webarchiver.application.archive_service import ArchiveService",
    "tests/unit/test_script_service.py": "from webarchiver.application.script_execution import ScriptExecutionService",
    "tests/unit/test_frontier_runner.py": "from webarchiver.application.frontier import FrontierRunner",
    "tests/unit/test_generated_workflow.py": "from webarchiver.application.generated_workflow import GeneratedScriptWorkflow",
    "tests/unit/test_generated_workflow_metadata.py": "from webarchiver.application.generated_workflow import GeneratedScriptWorkflow",
    "tests/unit/test_route_package_e2e.py": "from webarchiver.application.script_execution import ScriptExecutionService",
}

FORBIDDEN_PRIMARY_TEST_IMPORTS = (
    "from webarchiver.service import ArchiveService",
    "from webarchiver.script_service import ScriptExecutionService",
    "from webarchiver.frontier_runner import FrontierRunner",
    "from webarchiver.generated_workflow import GeneratedScriptWorkflow",
)
```

Add these test functions after `test_api_route_modules_prefer_shared_api_runtime_and_readiness_uses_application_frontier`:

```python
def test_primary_orchestration_tests_use_application_imports() -> None:
    for relative_path, expected_import in PRIMARY_ORCHESTRATION_TESTS.items():
        source = _read(relative_path)
        assert expected_import in source
        for forbidden_import in FORBIDDEN_PRIMARY_TEST_IMPORTS:
            assert forbidden_import not in source


def test_application_modules_do_not_import_root_compatibility_orchestration() -> None:
    application_files = [
        "src/webarchiver/application/archive_service.py",
        "src/webarchiver/application/script_execution.py",
        "src/webarchiver/application/frontier.py",
        "src/webarchiver/application/generated_workflow.py",
    ]
    forbidden_imports = (
        "from webarchiver.service import",
        "from webarchiver.script_service import",
        "from webarchiver.frontier_runner import",
        "from webarchiver.generated_workflow import",
    )
    for relative_path in application_files:
        source = _read(relative_path)
        for forbidden_import in forbidden_imports:
            assert forbidden_import not in source


def test_root_compatibility_modules_do_not_compose_through_other_root_facades() -> None:
    forbidden_by_file = {
        "src/webarchiver/service.py": (
            "from webarchiver.frontier_runner import",
            "from webarchiver.script_service import",
        ),
        "src/webarchiver/frontier_runner.py": (
            "from webarchiver.script_service import",
        ),
        "src/webarchiver/generated_workflow.py": (
            "from webarchiver.service import",
        ),
    }
    for relative_path, forbidden_imports in forbidden_by_file.items():
        source = _read(relative_path)
        for forbidden_import in forbidden_imports:
            assert forbidden_import not in source
```

- [ ] **Step 2: Run boundary tests and verify they fail**

Run:

```bash
pytest tests/unit/test_application_import_boundary.py -q
```

Expected: FAIL. Failures should point to current root-level imports in primary tests and root compatibility modules.

- [ ] **Step 3: Commit the failing boundary tests**

Run:

```bash
git add tests/unit/test_application_import_boundary.py
git commit -m "test: enforce application orchestration imports"
```

Expected: Commit includes only `tests/unit/test_application_import_boundary.py`.

---

## Task 2: Thin Root-Level Compatibility Composition

**Files:**
- Modify: `src/webarchiver/service.py`
- Modify: `src/webarchiver/frontier_runner.py`
- Modify: `src/webarchiver/generated_workflow.py`
- Test: `tests/unit/test_application_imports.py`
- Test: `tests/unit/test_application_import_boundary.py`

- [ ] **Step 1: Update `src/webarchiver/service.py` imports**

Replace the imports from root-level facades:

```python
from webarchiver.frontier_runner import FrontierRunner
from webarchiver.script_service import ScriptExecutionService, TrialBlockedResult, TrialCapturedResult, TrialExecutionError
```

with application-layer imports:

```python
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.script_execution import (
    ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
```

- [ ] **Step 2: Update `src/webarchiver/frontier_runner.py` imports**

Replace:

```python
from webarchiver.script_service import ScriptExecutionService, TrialBlockedResult, TrialCapturedResult, TrialExecutionError
```

with:

```python
from webarchiver.application.script_execution import (
    ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
```

- [ ] **Step 3: Update `src/webarchiver/generated_workflow.py` imports**

Replace:

```python
from webarchiver.service import ArchiveService
```

with:

```python
from webarchiver.application.archive_service import ArchiveService
```

Keep this alias unchanged:

```python
generate_extractor = generate_script
```

- [ ] **Step 4: Run compatibility and boundary tests**

Run:

```bash
pytest tests/unit/test_application_imports.py tests/unit/test_application_import_boundary.py -q
```

Expected: `test_root_compatibility_modules_do_not_compose_through_other_root_facades` passes. `test_primary_orchestration_tests_use_application_imports` may still fail until primary tests are migrated.

- [ ] **Step 5: Commit compatibility composition changes**

Run:

```bash
git add src/webarchiver/service.py src/webarchiver/frontier_runner.py src/webarchiver/generated_workflow.py tests/unit/test_application_import_boundary.py
git commit -m "refactor: route legacy facades to application defaults"
```

Expected: Commit includes the three root-level compatibility modules and the boundary test if it was not committed in Task 1.

---

## Task 3: Migrate Archive Service Tests to Application Imports

**Files:**
- Modify: `tests/unit/test_service.py`
- Test: `tests/unit/test_service.py`
- Test: `tests/unit/test_application_import_boundary.py`

- [ ] **Step 1: Replace test imports**

In `tests/unit/test_service.py`, replace:

```python
from unittest.mock import MagicMock, patch

from webarchiver.service import ArchiveService
from webarchiver.storage.factory import build_artifact_storage
```

with:

```python
from unittest.mock import MagicMock, patch

from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.script_execution import (
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.storage.factory import build_artifact_storage
```

- [ ] **Step 2: Remove inline root-level trial result imports**

Replace:

```python
def test_capture_url_serializes_trial_blocked_result() -> None:
    from webarchiver.script_service import TrialBlockedResult
```

with:

```python
def test_capture_url_serializes_trial_blocked_result() -> None:
```

Replace:

```python
def test_capture_url_serializes_hard_isolated_trial_success_without_child_fields() -> None:
    from webarchiver.script_service import TrialCapturedResult
```

with:

```python
def test_capture_url_serializes_hard_isolated_trial_success_without_child_fields() -> None:
```

Replace:

```python
def test_capture_url_serializes_trial_execution_failure() -> None:
    from webarchiver.script_service import TrialExecutionError
```

with:

```python
def test_capture_url_serializes_trial_execution_failure() -> None:
```

- [ ] **Step 3: Rewrite bootstrap test with explicit application dependency injection**

Replace the body of `test_bootstrap_uses_configured_scripts_root` with:

```python
    scripts_root = tmp_path / "scripts"
    settings = type("Settings", (), {"scripts_root": str(scripts_root)})()
    db = MagicMock()
    create_tables_fn = MagicMock()
    ensure_codebooks_fn = MagicMock()
    ensure_seed_script_registration_fn = MagicMock()

    service = ArchiveService(
        settings_provider=lambda: settings,
        create_tables_fn=create_tables_fn,
        ensure_codebooks_fn=ensure_codebooks_fn,
        ensure_seed_script_registration_fn=ensure_seed_script_registration_fn,
    )
    result = service.bootstrap(db)

    create_tables_fn.assert_called_once_with()
    ensure_codebooks_fn.assert_called_once_with(db)
    registered_paths = [call.args[1] for call in ensure_seed_script_registration_fn.call_args_list]
    assert registered_paths == [
        str(scripts_root / "domain" / "example_com.py"),
        str(scripts_root / "domain" / "requests_baseline.py"),
        str(scripts_root / "domain" / "playwright_baseline.py"),
        str(scripts_root / "domain" / "post_baseline.py"),
    ]
    assert result == {"seed_script_count": 4}
```

- [ ] **Step 4: Run archive service tests**

Run:

```bash
pytest tests/unit/test_service.py tests/unit/test_application_import_boundary.py::test_primary_orchestration_tests_use_application_imports -q
```

Expected: `tests/unit/test_service.py` passes. Boundary test still fails only for unmigrated script, frontier, generated workflow, or route package tests.

- [ ] **Step 5: Commit archive service test migration**

Run:

```bash
git add tests/unit/test_service.py
git commit -m "test: use application archive service in primary tests"
```

Expected: Commit includes only `tests/unit/test_service.py`.

---

## Task 4: Migrate Generated Workflow Tests to Application Imports

**Files:**
- Modify: `tests/unit/test_generated_workflow.py`
- Modify: `tests/unit/test_generated_workflow_metadata.py`
- Test: `tests/unit/test_generated_workflow.py`
- Test: `tests/unit/test_generated_workflow_metadata.py`

- [ ] **Step 1: Replace imports in `tests/unit/test_generated_workflow.py`**

Replace:

```python
from webarchiver.generated_workflow import GeneratedScriptWorkflow
```

with:

```python
from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
from webarchiver.generated_workflow import generate_extractor, generate_script
```

- [ ] **Step 2: Rewrite the trial workflow test with explicit injection**

Replace `test_generated_workflow_runs_trials_without_workspace_id` with:

```python
def test_generated_workflow_runs_trials_without_workspace_id() -> None:
    provider = MagicMock()
    archive_service = MagicMock()
    archive_service.capture_url_with_script.return_value = {"capture_id": 11, "capture_kind": "get"}
    db = MagicMock()
    script = SimpleNamespace(id=7, status=SimpleNamespace(value="draft"))

    def evaluate(*, archive_service, db, script_id: int, trial_urls: list[str] | None) -> dict:
        return {
            "trial_results": [
                archive_service.capture_url_with_script(db, url=url, script_id=script_id)
                for url in (trial_urls or [])
            ]
        }

    provider.evaluate.side_effect = evaluate
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=archive_service,
        analyze_domain_fn=MagicMock(return_value={}),
        generate_script_fn=MagicMock(return_value={"script_path": "/tmp/generated.py", "script_name": "generated"}),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={"example.com": "generated/generated.py"}),
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        apex_domain="example.com",
        trial_urls=["https://example.com/article"],
    )

    assert result["evaluation"]["trial_results"] == [{"capture_id": 11, "capture_kind": "get"}]
    archive_service.capture_url_with_script.assert_called_once_with(
        db,
        url="https://example.com/article",
        script_id=7,
    )
```

- [ ] **Step 3: Keep legacy alias test explicit**

Replace the body of `test_generated_workflow_keeps_legacy_generate_extractor_alias` with:

```python
    assert generate_extractor is generate_script
```

- [ ] **Step 4: Replace imports in `tests/unit/test_generated_workflow_metadata.py`**

Replace:

```python
from unittest.mock import MagicMock, patch

from webarchiver.generated_workflow import GeneratedScriptWorkflow
```

with:

```python
from unittest.mock import MagicMock

from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
```

- [ ] **Step 5: Rewrite metadata workflow test with explicit injection**

Replace the `with patch.object(...), patch(...):` block in `test_generated_workflow_returns_staged_metadata` with this construction and call:

```python
    provider = MagicMock()
    provider.evaluate.return_value = {"stage": "evaluate", "trial_count": 0, "successful_validated_trials": 0}
    analyze_domain_fn = MagicMock(
        return_value={"stage": "profile", "suggested_script_name": "generated_example", "signals": {"thread": True}}
    )
    generate_script_fn = MagicMock(
        return_value={
            "stage": "generate",
            "script_name": "generated_example",
            "script_path": "/tmp/generated_example.py",
            "notes": ["ok"],
        }
    )
    register_generated_script_fn = MagicMock(return_value=script)
    get_router_map_fn = MagicMock(return_value={})
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        analyze_domain_fn=analyze_domain_fn,
        generate_script_fn=generate_script_fn,
        register_generated_script_fn=register_generated_script_fn,
        get_router_map_fn=get_router_map_fn,
    )
    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com/thread/1"}],
        apex_domain="example.com",
    )
```

Then replace `mock_profile`, `mock_generate`, and `mock_evaluate` assertions with:

```python
    analyze_domain_fn.assert_called_once_with(provider, [{"url": "https://example.com/thread/1"}])
    generate_script_fn.assert_called_once_with(
        provider,
        {"stage": "profile", "suggested_script_name": "generated_example", "signals": {"thread": True}},
        [{"url": "https://example.com/thread/1"}],
    )
    provider.evaluate.assert_called_once_with(
        archive_service=workflow.archive_service,
        db=db,
        script_id=9,
        trial_urls=None,
    )
```

- [ ] **Step 6: Run generated workflow tests**

Run:

```bash
pytest tests/unit/test_generated_workflow.py tests/unit/test_generated_workflow_metadata.py -q
```

Expected: PASS.

- [ ] **Step 7: Commit generated workflow test migration**

Run:

```bash
git add tests/unit/test_generated_workflow.py tests/unit/test_generated_workflow_metadata.py
git commit -m "test: use application generated workflow in primary tests"
```

Expected: Commit includes the two generated workflow test files.

---

## Task 5: Migrate Script Execution Tests to Application Imports

**Files:**
- Modify: `tests/unit/test_script_service.py`
- Modify: `tests/unit/test_route_package_e2e.py`
- Test: `tests/unit/test_script_service.py`
- Test: `tests/unit/test_route_package_e2e.py`

- [ ] **Step 1: Replace imports in `tests/unit/test_script_service.py`**

Replace:

```python
from webarchiver.script_service import ScriptExecutionService
```

with:

```python
from webarchiver.application.script_execution import (
    ScriptExecutionService,
    TrialBlockedResult,
    TrialExecutionError,
)
```

Keep:

```python
from webarchiver.script_loader import SCRIPT_ROOT
```

- [ ] **Step 2: Add settings helper near the top of `tests/unit/test_script_service.py`**

Add this helper after the imports:

```python
def _settings(*, hard_isolation: bool = False, trial_database_url: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        enable_trial_db_role_isolation=hard_isolation,
        trial_database_url=trial_database_url,
    )
```

- [ ] **Step 3: Replace inline root-level exception/result imports**

Replace every inline import of:

```python
from webarchiver.script_service import TrialBlockedResult
from webarchiver.script_service import TrialExecutionError
```

with no inline import. Use the top-level imports from Step 1.

- [ ] **Step 4: Replace root module monkeypatch for legacy fallback**

In `test_execute_url_calls_execute_with_script_without_workspace_id`, replace:

```python
    service = ScriptExecutionService()
```

with:

```python
    service = ScriptExecutionService(resolve_script_for_url_fn=lambda url: module)
```

Then remove:

```python
    monkeypatch.setattr("webarchiver.script_service.resolve_script_for_url", lambda url: module)
```

- [ ] **Step 5: Replace root module monkeypatch for render loading**

In `test_render_capture_still_calls_module_render_view`, replace:

```python
    service = ScriptExecutionService()
```

with:

```python
    service = ScriptExecutionService(load_script_module_fn=load_script_module)
```

Then remove:

```python
    monkeypatch.setattr("webarchiver.script_service.load_script_module", load_script_module)
```

- [ ] **Step 6: Replace route package registry monkeypatches with constructor injection**

For each test that currently has:

```python
    service = ScriptExecutionService()
```

and later:

```python
    monkeypatch.setattr("webarchiver.script_service._get_registry", lambda: fake_registry)
```

construct the service after `fake_registry` exists:

```python
    service = ScriptExecutionService(registry_getter=lambda: fake_registry)
```

Then delete the `monkeypatch.setattr("webarchiver.script_service._get_registry", ...)` line.

For tests that also patch `load_script_module`, construct with both dependencies:

```python
    service = ScriptExecutionService(
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
    )
```

For tests that also patch `get_settings`, construct with:

```python
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )
```

Use the secret URL variant only in tests that currently assert secret-bearing values do not propagate:

```python
    settings_provider=lambda: _settings(
        hard_isolation=True,
        trial_database_url="postgresql+psycopg://trial:secret@localhost/db",
    )
```

- [ ] **Step 7: Replace parent-router hard-isolation guard**

Where a hard-isolation test currently uses:

```python
    monkeypatch.setattr(
        "webarchiver.script_service.load_script_module",
        MagicMock(side_effect=AssertionError("trial router must not execute in parent")),
    )
```

use constructor injection instead:

```python
    load_mock = MagicMock(side_effect=AssertionError("trial router must not execute in parent"))
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )
```

- [ ] **Step 8: Replace route package e2e import**

In `tests/unit/test_route_package_e2e.py`, replace:

```python
    from webarchiver.script_service import ScriptExecutionService
```

with:

```python
    from webarchiver.application.script_execution import ScriptExecutionService
```

- [ ] **Step 9: Verify no primary script execution test imports root service**

Run:

```bash
rg -n "webarchiver\\.script_service|webarchiver\\.service" tests/unit/test_script_service.py tests/unit/test_route_package_e2e.py
```

Expected: no output.

- [ ] **Step 10: Run script execution tests**

Run:

```bash
pytest tests/unit/test_script_service.py tests/unit/test_route_package_e2e.py -q
```

Expected: PASS.

- [ ] **Step 11: Commit script execution test migration**

Run:

```bash
git add tests/unit/test_script_service.py tests/unit/test_route_package_e2e.py
git commit -m "test: use application script execution in primary tests"
```

Expected: Commit includes only the script execution test files.

---

## Task 6: Migrate Frontier Runner Tests to Application Imports

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Test: `tests/unit/test_frontier_runner.py`

- [ ] **Step 1: Replace imports**

Replace:

```python
from unittest.mock import Mock, patch
```

with:

```python
from unittest.mock import Mock
```

Replace:

```python
from webarchiver.frontier_runner import FrontierRunner, _DOMAIN_QUOTA_WINDOW
from webarchiver.script_service import ScriptExecutionResult, TrialBlockedResult, TrialCapturedResult
```

with:

```python
from webarchiver.application.frontier import FrontierRunner, _DOMAIN_QUOTA_WINDOW
from webarchiver.application.script_execution import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
```

- [ ] **Step 2: Add a runner helper after `_hints`**

Add:

```python
def _runner_with_hints(hints):
    return FrontierRunner(evaluate_path_heuristics_fn=Mock(return_value=hints))
```

- [ ] **Step 3: Replace constant hint patch blocks**

For each block shaped like:

```python
    with patch("webarchiver.frontier_runner.evaluate_path_heuristics", return_value=_hints(priority=50, should_render=False)):
        result = runner.run_next(db)
```

move the hint into runner construction:

```python
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    result = runner.run_next(db)
```

When the test calls `project_frontier` instead of `run_next`, use:

```python
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    projected = runner.project_frontier(db, include_suppressed=True)
```

- [ ] **Step 4: Replace dynamic hint patch blocks**

For `test_run_next_prefers_higher_priority_candidates`, replace:

```python
    with patch("webarchiver.frontier_runner.evaluate_path_heuristics", side_effect=hints_for):
        runner.run_next(db)
```

with:

```python
    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)
    runner.script_execution = Mock()
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )
    runner.run_next(db)
```

For any other dynamic hint function, pass it with:

```python
    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)
```

- [ ] **Step 5: Replace inline trial exception import**

Replace:

```python
    from webarchiver.script_service import TrialExecutionError
```

with no inline import. Use the top-level `TrialExecutionError` import from Step 1.

- [ ] **Step 6: Verify no primary frontier test imports root facades**

Run:

```bash
rg -n "webarchiver\\.(frontier_runner|script_service)" tests/unit/test_frontier_runner.py
```

Expected: no output.

- [ ] **Step 7: Run frontier runner tests**

Run:

```bash
pytest tests/unit/test_frontier_runner.py -q
```

Expected: PASS.

- [ ] **Step 8: Commit frontier runner test migration**

Run:

```bash
git add tests/unit/test_frontier_runner.py
git commit -m "test: use application frontier runner in primary tests"
```

Expected: Commit includes only `tests/unit/test_frontier_runner.py`.

---

## Task 7: Update Documentation for the New Boundary Reality

**Files:**
- Modify: `docs/current-state-and-architecture-debt.md`
- Modify: `docs/repository-structure.md`
- Test: `tests/unit/test_repository_structure_doc.py`
- Test: `tests/unit/test_documentation_baseline.py`

- [ ] **Step 1: Update current-state debt language**

In `docs/current-state-and-architecture-debt.md`, replace the current section 1 implementation bullets:

```markdown
- `src/webarchiver/service.py`、`src/webarchiver/frontier_runner.py`、`src/webarchiver/generated_workflow.py`、`src/webarchiver/script_service.py` 仍然存在
- 其中部分模块仍然承载实际实现关注点，而不是纯 facade
```

with:

```markdown
- `src/webarchiver/service.py`、`src/webarchiver/frontier_runner.py`、`src/webarchiver/generated_workflow.py`、`src/webarchiver/script_service.py` 仍然作为兼容入口存在
- 仓库内部主要行为测试已迁到 `src/webarchiver/application/` 入口，根级模块不再作为默认实现入口
```

Replace the impact bullets:

```markdown
- 新贡献者容易把新逻辑继续放到根级
- 测试和 monkeypatch 容易继续依赖旧入口
```

with:

```markdown
- 外部调用方仍可能继续使用旧导入路径
- 后续新增代码仍需要边界测试防止重新把编排逻辑放回根级
```

- [ ] **Step 2: Update repository structure language**

In `docs/repository-structure.md`, replace:

```markdown
- 兼容 facade，例如 `service.py`、`frontier_runner.py`、`generated_workflow.py`、`script_service.py`
```

with:

```markdown
- 兼容 facade，例如 `service.py`、`frontier_runner.py`、`generated_workflow.py`、`script_service.py`；仓库内部新代码和主要行为测试应默认使用 `application/` 入口
```

Replace:

```markdown
`application/` 已经是规范边界，但根级仍有很多兼容或历史模块，阅读成本偏高。
```

with:

```markdown
`application/` 已经是规范边界；根级仍保留兼容或历史模块，但不应再作为新编排实现入口。
```

- [ ] **Step 3: Run documentation tests**

Run:

```bash
pytest tests/unit/test_repository_structure_doc.py tests/unit/test_documentation_baseline.py -q
```

Expected: PASS. If a test asserts old wording, update the assertion to check the stable fact that new orchestration belongs in `application/` and root-level modules are compatibility facades.

- [ ] **Step 4: Commit documentation update**

Run:

```bash
git add docs/current-state-and-architecture-debt.md docs/repository-structure.md tests/unit/test_repository_structure_doc.py tests/unit/test_documentation_baseline.py
git commit -m "docs: mark application layer as primary orchestration boundary"
```

Expected: Commit includes docs and only documentation tests if their assertions needed updates.

---

## Task 8: Final Boundary Verification

**Files:**
- Verify: `src/webarchiver/service.py`
- Verify: `src/webarchiver/frontier_runner.py`
- Verify: `src/webarchiver/generated_workflow.py`
- Verify: `tests/unit/test_application_import_boundary.py`
- Verify: migrated orchestration tests

- [ ] **Step 1: Check for forbidden primary imports**

Run:

```bash
rg -n "from webarchiver\\.(service|script_service|frontier_runner|generated_workflow) import (ArchiveService|ScriptExecutionService|FrontierRunner|GeneratedScriptWorkflow)" tests/unit src/webarchiver/application src/webarchiver/api
```

Expected: output is limited to `tests/unit/test_application_imports.py` and intentional legacy alias imports such as `generate_extractor` in generated workflow tests.

- [ ] **Step 2: Run the focused verification slice**

Run:

```bash
pytest \
  tests/unit/test_application_import_boundary.py \
  tests/unit/test_application_imports.py \
  tests/unit/test_application_services.py \
  tests/unit/test_api_runtime_aliases.py \
  tests/unit/test_service.py \
  tests/unit/test_script_service.py \
  tests/unit/test_frontier_runner.py \
  tests/unit/test_generated_workflow.py \
  tests/unit/test_generated_workflow_metadata.py \
  tests/unit/test_route_package_e2e.py \
  tests/unit/test_repository_structure_doc.py \
  tests/unit/test_documentation_baseline.py \
  -q
```

Expected: PASS.

- [ ] **Step 3: Check worktree staging before final commit**

Run:

```bash
git status --short
```

Expected: unrelated pre-existing modified files may still appear. Only files touched by this plan should be staged in the next step.

- [ ] **Step 4: Commit final verification fixes if needed**

If Task 8 required any small fixes, run:

```bash
git add src/webarchiver/service.py src/webarchiver/frontier_runner.py src/webarchiver/generated_workflow.py \
  tests/unit/test_application_import_boundary.py tests/unit/test_application_imports.py \
  tests/unit/test_service.py tests/unit/test_script_service.py tests/unit/test_frontier_runner.py \
  tests/unit/test_generated_workflow.py tests/unit/test_generated_workflow_metadata.py \
  tests/unit/test_route_package_e2e.py docs/current-state-and-architecture-debt.md docs/repository-structure.md \
  tests/unit/test_repository_structure_doc.py tests/unit/test_documentation_baseline.py
git commit -m "test: verify application boundary cutover"
```

Expected: commit is created only if Task 8 produced additional edits not already committed.

---

## Self-Review Notes

### Spec coverage

- The plan migrates primary internal tests to `webarchiver.application.*` in Tasks 3 through 6.
- The plan preserves root-level imports as compatibility surfaces in Task 2 and verifies them in `test_application_imports.py`.
- The plan keeps API route composition through `webarchiver.api.runtime` by preserving and rerunning the existing API runtime tests.
- The plan avoids `script_routes`, `scripts/router.py`, route package manifests, and placeholder product APIs.
- The plan updates current-state and repository-structure documentation in Task 7.

### Placeholder scan

The plan has no unresolved placeholder markers. Each task names exact files, commands, and expected outcomes.

### Type consistency

The plan uses the existing application-layer class and dataclass names:

- `ArchiveService`
- `ScriptExecutionService`
- `FrontierRunner`
- `GeneratedScriptWorkflow`
- `ScriptExecutionResult`
- `TrialBlockedResult`
- `TrialCapturedResult`
- `TrialExecutionError`

Constructor injection names match the current implementation:

- `registry_getter`
- `load_script_module_fn`
- `resolve_script_for_url_fn`
- `settings_provider`
- `evaluate_path_heuristics_fn`
