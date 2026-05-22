# Replay Interpretation / Export v2 MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Start the 5.7 replay/export v2 work with a small, testable interpretation core for content-type-aware replay decisions and dependency indexing.

**Architecture:** Keep script-owned persistence unchanged. Add a non-persistent replay export helper under `src/webarchiver/replay/` that interprets already-saved text artifacts, reports whether they should be rewritten as HTML/CSS, and extracts fetchable dependency URLs for export/QA consumers.

**Tech Stack:** Python 3.12, selectolax, pytest

---

## Implemented Slice

- Added `src/webarchiver/replay/export.py`.
- Added `tests/unit/test_replay_export_v2.py`.
- `decide_replay_rewrite()` normalizes `Content-Type` and returns a stable decision:
  - `text/html` -> `html`, rewrite enabled
  - `text/css` -> `css`, rewrite enabled
  - unsupported binary/media types -> `pass_through`, rewrite disabled
  - missing content type can still classify HTML-like decoded text as HTML
- `build_dependency_index()` returns a deterministic dependency index with:
  - `dependency_index_version`
  - `base_url`
  - normalized `content_type`
  - `rewrite_decision`
  - `dependencies`
- HTML dependencies are collected in DOM order from:
  - `href`
  - `src`
  - `action`
  - `poster`
  - `srcset`
  - inline CSS `url(...)`
- CSS dependencies are collected from `url(...)`.
- Non-fetchable URLs are excluded:
  - fragments
  - `data:`
  - `mailto:`
  - `tel:`
  - `javascript:`
  - `blob:`
  - already-rewritten `/api/replay/` URLs
- Added a capture export package integration in `build_capture_export_package()`.
- Export packages now include `replay_interpretation.dependency_indexes` for response artifacts resolved as saved HTML or CSS text.
- Content type resolution now prefers `content_type_code` lookup, then response headers when present in the capture manifest, then storage-path fallback (`.html`, `.htm`, `.css`).
- Dependency indexes remain non-persistent and are built from artifact storage at export-package build time. Artifact read failures are reported under `dependency_index_failures` without blocking the rest of the export package.
- Export packages now include `replay_interpretation.dependency_qa`, comparing indexed dependency resolved URLs against archived GET/POST capture `final_url` values and reporting checked, archived, missing counts plus missing dependency evidence.
- `replay_resource()` now consumes `decide_replay_rewrite()` for resource rewrite dispatch instead of duplicating HTML/CSS/pass-through content-type checks in the route. Missing content type can still rewrite conservative HTML-like decoded text.
- WARC dependency QA headers now consume the same `decide_replay_rewrite()` decision, so missing content type with HTML-like decoded text is handled consistently between `/api/replay/.../resource` and exported WARC response metadata.

## Key Decisions

- This MVP is non-persistent and does not change schemas, capture storage, route packages, generated specs, capability policy, DDL governance, or search.
- Dependency indexing is interpretation of saved evidence, not a capture-time mandate. Scripts still decide what evidence exists.
- The dependency index stores original URL text plus resolved absolute URL and source location class, but does not claim the dependency is archived.
- WACZ remains a compatibility path, not a generated zip package in this slice.
- Replay QA remains lightweight; this slice gives future QA/export code a dependency list it can compare against archived artifacts.

## TDD Record

- RED: `python3 -m pytest tests/unit/test_replay_export_v2.py -v`
  - Failed with `ModuleNotFoundError: No module named 'webarchiver.replay.export'`.
- GREEN: `python3 -m pytest tests/unit/test_replay_export_v2.py -v`
  - Passed: 3 tests.
- RED: `python3 -m pytest tests/unit/test_capture_manifest.py::test_build_capture_export_package_includes_response_dependency_index_for_html_artifact -v`
  - Failed with `KeyError: 'replay_interpretation'`.
- GREEN: `python3 -m pytest tests/unit/test_capture_manifest.py::test_build_capture_export_package_includes_response_dependency_index_for_html_artifact -v`
  - Passed: 1 test.
- RED: `python3 -m pytest tests/unit/test_capture_manifest.py::test_build_capture_export_package_uses_content_type_code_before_storage_path_suffix -q`
  - Failed because `.bin` response artifacts with HTML `content_type_code` were skipped.
- GREEN: `python3 -m pytest tests/unit/test_capture_manifest.py::test_build_capture_export_package_uses_content_type_code_before_storage_path_suffix -q`
  - Passed: 1 test.
- REGRESSION: `python3 -m pytest tests/unit/test_capture_manifest.py -v`
  - Passed: 7 tests.
- RED: `python3 -m pytest tests/unit/test_capture_manifest.py::test_build_capture_export_package_reports_missing_dependency_qa -q`
  - Failed with `KeyError: 'dependency_qa'`.
- GREEN: `python3 -m pytest tests/unit/test_capture_manifest.py::test_build_capture_export_package_reports_missing_dependency_qa -q`
  - Passed: 1 test.
- REGRESSION: `python3 -m pytest tests/unit/test_capture_manifest.py -q`
  - Passed: 9 tests.
- RED: `pytest -q tests/unit/test_replay_routes.py::test_replay_resource_rewrites_html_like_artifact_without_content_type`
  - Failed because `/api/replay/.../resource` returned an HTML-like artifact unchanged when no content type was available.
- GREEN: `pytest -q tests/unit/test_replay_routes.py::test_replay_resource_rewrites_html_like_artifact_without_content_type`
  - Passed: 1 test.
- REGRESSION: `pytest -q tests/unit/test_replay_routes.py`
  - Passed: 5 tests.
- RED: `pytest -q tests/unit/test_capture_manifest.py::test_build_capture_warc_dependency_qa_uses_html_like_payload_when_content_type_is_missing`
  - Failed because WARC dependency QA skipped an HTML-like response when content type and filename suffix were inconclusive.
- GREEN: `pytest -q tests/unit/test_capture_manifest.py::test_build_capture_warc_dependency_qa_uses_html_like_payload_when_content_type_is_missing`
  - Passed: 1 test.

## Open Questions

- Should dependency index ordering be strictly DOM/source order for all consumers, or should export manifests later group dependencies by type or archived/missing status?
- Dependency indexes are now embedded into `/api/captures/{kind}/{id}/export-package`; a separate endpoint remains an open decision if callers need targeted access without building the full package.
- Dependency QA currently uses exact archived `final_url` matching only. A future version may add normalized/original URL aliases, redirect lineage, or artifact hash-backed matching.
- Should future WACZ packaging use this dependency index as an input manifest or rely on WARC records only?

## Next Steps

- Add package-level multi-capture WACZ index/manifest design before broadening beyond single-capture export.
- Add dependency QA matching beyond exact `final_url` only after redirect lineage or artifact-backed matching is specified.
