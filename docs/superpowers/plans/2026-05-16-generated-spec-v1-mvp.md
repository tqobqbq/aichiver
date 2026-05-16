# Generated Spec v1 MVP Implementation Plan

**Goal:** Start moving AI-generated site specialization from direct Python script output toward a reviewable, comparable, and eventually compilable declarative spec.

**Architecture:** Add a small network-independent schema layer under `webarchiver.ai`, then wire a trial-only bridge into the existing generated-script workflow. Treat Python as an explicit fallback artifact, not the primary reviewed object.

**Tech Stack:** Python 3.11, Pydantic v2, pytest unit tests.

## Implemented Scope

- [x] Added `GeneratedSpecV1` in `src/webarchiver/ai/generated_spec.py`.
- [x] Modeled the six v1 objects: site profile, route spec, extraction spec, action plan, capability policy, and Python fallback script metadata.
- [x] Added normalization for domains, text lists, and capability lists.
- [x] Added cross-reference validation:
  - routes must target the extraction record type;
  - action steps must use requested capabilities;
  - `python_fallback` strategy must include fallback script metadata.
- [x] Added review helpers:
  - `review_summary()` for compact human review;
  - `comparable_dict()` for stable spec comparison.
- [x] Added focused tests in `tests/unit/test_generated_spec_v1.py`.
- [x] Added a first route-package-aligned route matcher shape:
  - legacy `url_patterns` routes remain valid for migration compatibility;
  - new routes can declare `matcher_style: route_package`;
  - route-package-style matcher payloads use `entrypoint: route_url` plus exact path and/or path prefix rules, matching the current `router.py` path-based `route_url(url)` convention rather than adding another long-lived URL glob language.
- [x] Updated review/comparison helpers so route matcher style is visible in review summaries and stable comparable payloads.
- [x] Added `GENERATED_SPEC_PROMPT` and `ClaudeProvider.generate_spec()` so the provider can request `GeneratedSpecV1` JSON and validate it.
- [x] Added `compile_generated_spec_to_script_plan()` to lower the route/extraction/action subset into the existing legacy script-plan shape for trial compatibility.
- [x] Added `GeneratedScriptWorkflow.create_and_optionally_trial(use_generated_spec=True)` support so a generated spec can be compiled into the current trial path without making it the default generation mode.

## Key Decisions

- Generated Spec v1 starts as an in-process schema and trial bridge. It does not create tables, migrations, route packages, or persisted spec review state yet.
- The first capability vocabulary follows the target runtime capability language from the 5.5 roadmap: `requests_fetch`, browser actions, structured extraction, link collection, capture emission, and discovered URL emission.
- Existing generated-script capability policy remains unchanged. This avoids mixing the current script-template policy with the future spec/runtime capability model.
- `python_fallback_script.reason` is required for review, but `comparable_dict()` excludes that prose so noisy model wording does not dominate diffs.
- Provider support is additive: the current Claude provider still validates and emits the existing generated-script plan by default, and `generate_spec()` is only used when the workflow explicitly requests `use_generated_spec=True`.
- User decision: route specs should align with the existing route-package matcher shape when integration starts, not remain a separate long-term URL glob language.
- The current route-package matcher alignment feeds the trial compiler but remains route-package-compatible exact/prefix path logic; it still does not generate or execute a real `router.py`.

## Not Implemented Yet

- Production route package compiler output (`router.py`, package manifests, or runtime route package activation).
- Persistence, review events, activation state, and API/UI surfaces for generated specs.
- DDL simulation or structured table creation from extraction specs.
- Runtime enforcement for browser escalation or capability policy expansion.
- Full migration away from legacy `url_patterns`; the field remains accepted so existing generated spec examples do not break before a compiler exists.

## Open Questions

- Should Generated Spec v1 reuse the existing generated-script policy module, or should spec/runtime capabilities remain a separate vocabulary until the compiler exists?
- Should fallback Python metadata eventually point at a generated script row, a route package artifact, or a content-addressed file?
- Which fields should be treated as semantically comparable versus review-only prose when diffing model outputs?
- Should route-package-style matchers stay limited to exact/prefix path rules, or should the next compiler target expose a richer but still route-package-native predicate vocabulary?

## Next Steps

1. Add persistence and review events after the spec trial path has enough operator surface.
2. Decide how DDL governance consumes `extraction_spec` and fallback script metadata.
3. Extend the compiler from legacy trial script plans to production route package artifacts when the route package activation contract is ready.
