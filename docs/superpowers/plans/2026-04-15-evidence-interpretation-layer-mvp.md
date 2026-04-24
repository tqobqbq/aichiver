# Evidence Interpretation Layer MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Introduce a non-persistent, render-only `RenderContext` path for GET/HTML captures so artifact lookup, byte loading, minimal decode, and provenance normalization move out of the baseline render implementation while preserving the existing `script_render(capture_id)` product surface.

**Architecture:** Add a platform-side render interpretation seam that builds a `RenderContext` from a capture and its primary GET artifact, then let render consume that context through hidden integration. Keep the current entry points and GET/HTML behavior intact, normalize missing-capture / missing-artifact / decode-failure states in one place, and defer any persistent page-manifest, dependency-graph, replay, or POST/DOM/screenshot work to later phases.

**Tech Stack:** Python 3.11+, SQLAlchemy ORM, existing script loading/render path, pytest

---

## File Structure

### New files

- `src/webarchiver/render_context.py`
  - dataclasses and builder result types for the non-persistent `RenderContext`
- `src/webarchiver/render_interpretation.py`
  - platform-owned `build_render_context(capture_id)` logic and minimal decode/provenance normalization
- `tests/unit/test_render_interpretation.py`
  - focused tests for `RenderContext` construction, decode failure, capture missing, and artifact missing cases

### Modified files

- `scripts/system/baseline_script_base.py`
  - stop doing the full raw lookup/decode path inline; delegate to platform render interpretation and render from context
- `src/webarchiver/script_service.py`
  - keep `render_capture()` entry intact while ensuring hidden integration still routes through script `render_view(capture_id)`
- `src/webarchiver/script_templates.py`
  - keep generated script render templates compatible with the unchanged external signature
- `tests/unit/test_script_loader.py`
  - keep expectations aligned with `render_view` still existing
- `tests/unit/test_direct_script_execution.py`
  - add or update assertions around the unchanged render entry point if necessary
- `tests/unit/test_script_service.py`
  - verify render behavior still routes correctly through active script modules

### Existing files to inspect during implementation

- `docs/superpowers/specs/2026-04-15-evidence-interpretation-layer-mvp-design.md`
- `scripts/system/baseline_script_base.py`
- `src/webarchiver/script_service.py`
- `src/webarchiver/db/models.py`
- `src/webarchiver/db/session.py`

## Task 1: Add the `RenderContext` Contract Types

**Files:**
- Create: `src/webarchiver/render_context.py`
- Test: `tests/unit/test_render_interpretation.py`

- [ ] **Step 1: Write the failing contract test**

```python
from webarchiver.render_context import RenderContext


def test_render_context_fields_are_minimal_and_explicit() -> None:
    context = RenderContext(
        capture_id=12,
        capture_kind="get",
        final_url="https://example.com/page",
        artifact_id=34,
        artifact_storage_path="/tmp/example.html",
        artifact_content_type="text/html",
        decoded_html_or_text="<html>ok</html>",
        decode_ok=True,
        decode_error_summary=None,
        is_html_like=True,
        finished_at_iso="2026-04-15T12:00:00+00:00",
        session_reuse_flag=False,
        provenance_label="script_render[get]",
    )

    assert context.capture_id == 12
    assert context.capture_kind == "get"
    assert context.artifact_id == 34
    assert context.decode_ok is True
    assert context.is_html_like is True
    assert context.provenance_label == "script_render[get]"
```

- [ ] **Step 2: Run the test to confirm it fails**

Run:

```bash
python3 -m pytest tests/unit/test_render_interpretation.py::test_render_context_fields_are_minimal_and_explicit -v
```

Expected: FAIL with `ModuleNotFoundError: No module named 'webarchiver.render_context'`.

- [ ] **Step 3: Create the minimal contract types**

```python
from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class RenderContext:
    capture_id: int
    capture_kind: str
    final_url: str | None
    artifact_id: int | None
    artifact_storage_path: str | None
    artifact_content_type: str | None
    decoded_html_or_text: str | None
    decode_ok: bool
    decode_error_summary: str | None
    is_html_like: bool
    finished_at_iso: str | None
    session_reuse_flag: bool
    provenance_label: str


@dataclass(slots=True)
class RenderContextNotFound:
    kind: str
    message: str


@dataclass(slots=True)
class RenderContextArtifactMissing:
    message: str
    provenance_label: str


@dataclass(slots=True)
class RenderContextDecodeFallback:
    context: RenderContext
    preview_text: str
```

- [ ] **Step 4: Run the focused test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_render_interpretation.py::test_render_context_fields_are_minimal_and_explicit -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/render_context.py tests/unit/test_render_interpretation.py
git commit -m "feat: add render context contract"
```

## Task 2: Build the Platform Render Interpretation Step

**Files:**
- Create: `src/webarchiver/render_interpretation.py`
- Modify: `src/webarchiver/render_context.py`
- Test: `tests/unit/test_render_interpretation.py`

- [ ] **Step 1: Write failing builder tests for happy path and normalized failures**

```python
from pathlib import Path

from webarchiver.render_interpretation import build_render_context


def test_build_render_context_returns_get_html_context(db_session, get_capture_factory, get_artifact_factory, tmp_path: Path) -> None:
    artifact_path = tmp_path / "page.html"
    artifact_path.write_text("<html><body>Hello</body></html>", encoding="utf-8")
    artifact = get_artifact_factory(storage_path=str(artifact_path), content_type_name="text/html")
    capture = get_capture_factory(artifact_id=artifact.id, final_url="https://example.com/page")

    context = build_render_context(db_session, capture_id=capture.id)

    assert context.capture_id == capture.id
    assert context.decoded_html_or_text == "<html><body>Hello</body></html>"
    assert context.decode_ok is True
    assert context.is_html_like is True


def test_build_render_context_returns_capture_not_found(db_session) -> None:
    result = build_render_context(db_session, capture_id=999999)

    assert result.kind == "capture_not_found"


def test_build_render_context_returns_artifact_missing_when_file_is_gone(db_session, get_capture_factory, get_artifact_factory) -> None:
    artifact = get_artifact_factory(storage_path="/tmp/does-not-exist.html", content_type_name="text/html")
    capture = get_capture_factory(artifact_id=artifact.id, final_url="https://example.com/page")

    result = build_render_context(db_session, capture_id=capture.id)

    assert result.message.startswith("Artifact path not found")


def test_build_render_context_normalizes_decode_failure(db_session, get_capture_factory, get_artifact_factory, tmp_path: Path) -> None:
    artifact_path = tmp_path / "binary.bin"
    artifact_path.write_bytes(b"\xff\xfe\x00\x80")
    artifact = get_artifact_factory(storage_path=str(artifact_path), content_type_name="application/octet-stream")
    capture = get_capture_factory(artifact_id=artifact.id, final_url="https://example.com/file")

    context = build_render_context(db_session, capture_id=capture.id)

    assert context.decode_ok is False
    assert context.decode_error_summary == "utf-8 decode failed"
    assert context.is_html_like is False
```

- [ ] **Step 2: Run the focused builder tests and confirm they fail**

Run:

```bash
python3 -m pytest tests/unit/test_render_interpretation.py -v
```

Expected: FAIL because `build_render_context` and the fixture-driven builder behavior do not exist yet.

- [ ] **Step 3: Implement the minimal builder**

```python
from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.models import GetArtifact, GetCapture
from webarchiver.render_context import RenderContext, RenderContextArtifactMissing, RenderContextNotFound


def build_render_context(db: Session, capture_id: int):
    capture = db.query(GetCapture).filter(GetCapture.id == capture_id).one_or_none()
    if capture is None:
        return RenderContextNotFound(kind="capture_not_found", message="Capture not found.")

    artifact = db.query(GetArtifact).filter(GetArtifact.id == capture.artifact_id).one_or_none()
    if artifact is None:
        return RenderContextArtifactMissing(
            message="Artifact not found.",
            provenance_label="script_render[get]",
        )

    path = Path(artifact.storage_path)
    if not path.exists():
        return RenderContextArtifactMissing(
            message=f"Artifact path not found: {artifact.storage_path}",
            provenance_label="script_render[get]",
        )

    raw = path.read_bytes()
    try:
        decoded = raw.decode("utf-8")
        decode_ok = True
        decode_error = None
    except UnicodeDecodeError:
        decoded = None
        decode_ok = False
        decode_error = "utf-8 decode failed"

    content_type = artifact.content_type.name if getattr(artifact, "content_type", None) else None
    is_html_like = bool(decode_ok and content_type and "html" in content_type.lower())

    return RenderContext(
        capture_id=capture.id,
        capture_kind="get",
        final_url=capture.final_url,
        artifact_id=artifact.id,
        artifact_storage_path=artifact.storage_path,
        artifact_content_type=content_type,
        decoded_html_or_text=decoded,
        decode_ok=decode_ok,
        decode_error_summary=decode_error,
        is_html_like=is_html_like,
        finished_at_iso=capture.finished_at.isoformat() if capture.finished_at else None,
        session_reuse_flag=capture.session_credential_id is not None,
        provenance_label="script_render[get]",
    )
```

- [ ] **Step 4: Run the builder tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_render_interpretation.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/render_context.py src/webarchiver/render_interpretation.py tests/unit/test_render_interpretation.py
git commit -m "feat: build render context for get captures"
```

## Task 3: Refactor Baseline Render to Consume `RenderContext`

**Files:**
- Modify: `scripts/system/baseline_script_base.py`
- Test: `tests/unit/test_render_interpretation.py`

- [ ] **Step 1: Write failing render behavior tests for context-based rendering**

```python
from pathlib import Path

from scripts.system.baseline_script_base import BaselineCrawlerScript


def test_baseline_render_uses_decoded_html_from_context(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    class FakeContext:
        capture_id = 1
        capture_kind = "get"
        final_url = "https://example.com/page"
        artifact_id = 7
        artifact_storage_path = "/tmp/page.html"
        artifact_content_type = "text/html"
        decoded_html_or_text = "<html><body>Hello</body></html>"
        decode_ok = True
        decode_error_summary = None
        is_html_like = True
        finished_at_iso = "2026-04-15T12:00:00+00:00"
        session_reuse_flag = False
        provenance_label = "script_render[get]"

    monkeypatch.setattr("scripts.system.baseline_script_base.build_render_context", lambda db, capture_id: FakeContext())

    html = script.render_view(1)

    assert "Hello" in html
    assert "script_render[get]" in html


def test_baseline_render_returns_standard_not_found(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    class Missing:
        kind = "capture_not_found"
        message = "Capture not found."

    monkeypatch.setattr("scripts.system.baseline_script_base.build_render_context", lambda db, capture_id: Missing())

    html = script.render_view(1)

    assert "Capture not found." in html
```

- [ ] **Step 2: Run the focused render tests and confirm they fail**

Run:

```bash
python3 -m pytest tests/unit/test_render_interpretation.py::test_baseline_render_uses_decoded_html_from_context tests/unit/test_render_interpretation.py::test_baseline_render_returns_standard_not_found -v
```

Expected: FAIL because `render_view` still performs its own lookup/decode path and does not consume `build_render_context`.

- [ ] **Step 3: Replace inline lookup/decode with context consumption**

```python
from webarchiver.render_context import RenderContext, RenderContextArtifactMissing, RenderContextNotFound
from webarchiver.render_interpretation import build_render_context


def render_view(self, capture_id: int) -> str:
    db = SessionLocal()
    try:
        context = build_render_context(db, capture_id)
        if isinstance(context, RenderContextNotFound):
            return f"<html><body><pre>{context.message}</pre></body></html>"
        if isinstance(context, RenderContextArtifactMissing):
            return f"<html><body><pre>{context.message}</pre></body></html>"
        banner = (
            "<div style='position:sticky;top:0;background:#111;color:#fff;padding:12px;font-family:sans-serif;z-index:9999'>"
            f"{context.provenance_label} — {context.final_url or ''} — {context.finished_at_iso or ''}"
            + (" — Source: session reuse" if context.session_reuse_flag else "")
            + "</div>"
        )
        if context.decode_ok and context.is_html_like and context.decoded_html_or_text is not None:
            return f"<html><body>{banner}{context.decoded_html_or_text}</body></html>"
        if context.decode_ok and context.decoded_html_or_text is not None:
            return f"<html><body>{banner}<pre>{context.decoded_html_or_text[:4096]}</pre></body></html>"
        return f"<html><body>{banner}<pre>{context.decode_error_summary or 'Unable to render capture.'}</pre></body></html>"
    finally:
        db.close()
```

- [ ] **Step 4: Run the focused render tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_render_interpretation.py::test_baseline_render_uses_decoded_html_from_context tests/unit/test_render_interpretation.py::test_baseline_render_returns_standard_not_found -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/system/baseline_script_base.py tests/unit/test_render_interpretation.py
git commit -m "refactor: render get captures from render context"
```

## Task 4: Protect the Existing Script-Service Render Contract

**Files:**
- Modify: `src/webarchiver/script_service.py`
- Modify: `src/webarchiver/script_templates.py`
- Test: `tests/unit/test_script_service.py`

- [ ] **Step 1: Write failing compatibility tests for the unchanged render entry point**

```python
from types import SimpleNamespace

from webarchiver.script_service import ScriptExecutionService


def test_render_capture_still_calls_module_render_view(monkeypatch, db_session) -> None:
    service = ScriptExecutionService()
    fake_module = SimpleNamespace(render_view=lambda capture_id: f"rendered:{capture_id}")

    monkeypatch.setattr("webarchiver.script_service.load_script_module", lambda script_path: fake_module)

    html = service.render_capture(db_session, capture_kind="get", capture_id=1)

    assert html == "rendered:1"
```

- [ ] **Step 2: Run the focused compatibility test and confirm current fixture/setup fails or is incomplete**

Run:

```bash
python3 -m pytest tests/unit/test_script_service.py::test_render_capture_still_calls_module_render_view -v
```

Expected: FAIL until the test is wired with the minimal capture/script fixture state required for the unchanged render contract.

- [ ] **Step 3: Keep the render service and script templates externally unchanged**

Use this exact implementation rule:

```python
# script_service.py should continue to do this:
return module.render_view(capture_id)
```

```python
# script_templates.py should continue to emit this export:
render_view = _SCRIPT.render_view
```

If needed, only add or adjust minimal test fixture setup so the unchanged contract is explicitly protected.

- [ ] **Step 4: Run the focused compatibility test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_script_service.py::test_render_capture_still_calls_module_render_view -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/script_service.py src/webarchiver/script_templates.py tests/unit/test_script_service.py
git commit -m "test: lock render entry point contract"
```

## Task 5: Run the Full Relevant Verification Set

**Files:**
- Test: `tests/unit/test_render_interpretation.py`
- Test: `tests/unit/test_script_service.py`
- Test: `tests/unit/test_script_loader.py`

- [ ] **Step 1: Run the new render-interpretation test file**

Run:

```bash
python3 -m pytest tests/unit/test_render_interpretation.py -v
```

Expected: PASS.

- [ ] **Step 2: Run the render service compatibility test file**

Run:

```bash
python3 -m pytest tests/unit/test_script_service.py -v
```

Expected: PASS.

- [ ] **Step 3: Run the script-loader render export protection test**

Run:

```bash
python3 -m pytest tests/unit/test_script_loader.py -v
```

Expected: PASS.

- [ ] **Step 4: Run the full test suite as regression verification**

Run:

```bash
python3 -m pytest -q
```

Expected: PASS with the existing warning profile only.

- [ ] **Step 5: Commit**

```bash
git add tests/unit/test_render_interpretation.py tests/unit/test_script_service.py tests/unit/test_script_loader.py
git commit -m "test: verify render interpretation seam"
```

## Self-Review Checklist

### Spec coverage

- GET/HTML only: covered by `GetCapture`/`GetArtifact`-only builder in Task 2
- non-persistent `RenderContext`: covered by Task 1
- hidden integration with unchanged `render_view(capture_id)`: covered by Tasks 3 and 4
- move capture/artifact lookup, byte load, decode, and provenance normalization out of baseline render: covered by Tasks 2 and 3
- normalize missing capture / artifact / decode failure: covered by Task 2 and tested in Tasks 2 and 3
- preserve existing GET/HTML render behavior: covered by Tasks 3, 4, and 5
- explicitly defer PageManifest/dependency graph/replay/export/POST DOM screenshot work: respected by plan scope and task boundaries

### Placeholder scan

- No TODO/TBD placeholders remain
- Every task includes exact file paths, concrete test code, concrete commands, and expected outcomes

### Type consistency

- `RenderContext` is the canonical contract type across Tasks 1-3
- `build_render_context` is the canonical builder name across Tasks 2-3
- `render_view(capture_id)` remains the external render entry point across Tasks 3-4

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-04-15-evidence-interpretation-layer-mvp.md`. Two execution options:

**1. Subagent-Driven (recommended)** - I dispatch a fresh subagent per task, review between tasks, fast iteration

**2. Inline Execution** - Execute tasks in this session using executing-plans, batch execution with checkpoints

Which approach?
