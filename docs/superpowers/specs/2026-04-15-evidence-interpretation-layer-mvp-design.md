# Evidence Interpretation Layer MVP Design

## Goal

Define the first implementation slice of WebArchiver’s evidence interpretation layer as a minimal render-facing boundary for GET/HTML captures.

This design intentionally does **not** build a full persistent interpretation layer, replay system, or DSL/compiler substrate. Instead, it creates a narrow, non-persistent `RenderContext` contract so that `script_render(capture_id)` can keep its current product surface while no longer owning all artifact lookup, decode, and provenance assembly logic internally.

## Scope

This design covers one bounded sub-project:

- GET/HTML capture render flow only
- a non-persistent `RenderContext` built on demand
- platform-owned render-interpretation logic that runs before render
- minimal error handling normalization for render-time failures
- compatibility with the current `render_view(capture_id)` surface

This design explicitly does **not** include:

- a persistent `PageManifest` or general interpretation storage layer
- a complete dependency index or replay graph
- a dedupe lineage system
- a replay QA system
- WARC/WACZ export implementation
- POST / DOM / screenshot / session-trace interpretation
- a generic Wayback-style replay system
- the Phase 2 route/frontier/extraction/render spec family

## Confirmed Constraints

The user explicitly confirmed:

- Phase 1 should start with the Evidence Interpretation Layer MVP from the architecture milestone plan
- this first design should use the **extreme-minimal** version of Milestone 1
- current product behavior should remain centered on `script_render(capture_id)`
- the first implementation target should be **GET/HTML only**
- one GET capture currently maps naturally to one response artifact, so this phase should not invent a heavy primary-evidence selection problem where none exists yet
- the design should prefer a **hidden integration** path: keep `render_view(capture_id)` while introducing a platform-built `RenderContext` internally
- the goal is to remove the most basic artifact-read/decode/provenance logic from render, not to prematurely build a large interpretation subsystem

## Current State Summary

Today the baseline render path is concentrated inside the script baseline layer, especially in `scripts/system/baseline_script_base.py:104-132`.

The current render flow does all of the following inside render:

- load the capture row
- resolve the artifact row
- read the artifact bytes from storage
- attempt UTF-8 decode
- decide whether to render as HTML or as a fallback byte preview
- assemble the provenance banner

This works for the current GET/HTML baseline, but it collapses three concerns into one place:

1. raw evidence lookup
2. minimal interpretation for render
3. final presentation

The benchmark roadmap identified that this boundary will become unstable as soon as the platform needs replay QA, dedupe lineage, export bundles, or richer evidence families such as POST, DOM snapshots, screenshots, or session traces. However, the user also correctly pointed out that a Phase 1 MVP should not overreact by introducing a full persistent interpretation model before it is needed.

## Recommended Approach

Use a **thin render-interpretation boundary** rather than a full interpretation layer.

Concretely:

- keep `render_view(capture_id)` and `script_render(capture_id)` as the visible render entry point
- introduce a platform-owned `build_render_context(capture_id)` step inside the render path
- make `RenderContext` a **non-persistent**, render-only object
- move capture lookup, artifact lookup, byte loading, decode, and provenance input assembly into the builder
- keep final HTML composition in render logic

This approach was chosen because it gives WebArchiver a real architectural seam without prematurely introducing a heavy `PageManifest` model before the current GET/HTML path actually needs one.

## Architecture

### Raw Evidence Layer

The raw evidence layer remains unchanged in Phase 1.

It continues to own:

- capture rows
- artifact rows
- persisted raw bytes
- capture-time metadata

It does **not** gain page-interpretation responsibilities in this phase.

### Render Interpretation Builder

Add a new platform-level render-interpretation step that is responsible for constructing a `RenderContext` from a capture and its primary artifact.

This builder is the only new architectural seam in Milestone 1.

Its job is deliberately small:

- load the target capture
- resolve the artifact for the capture
- load the raw bytes
- attempt minimal decode
- classify whether the content is HTML-like enough for direct render
- assemble standard provenance inputs
- return a normalized render-facing object

It must **not**:

- own final HTML composition
- implement replay rewriting
- build a dependency graph
- attach dedupe policy
- store long-lived interpretation state
- perform live network access

### Render Layer

The render layer keeps the same external contract, but changes its internal role.

After this design lands, render should:

- consume `RenderContext`
- assemble the final HTML output
- show provenance labels and capture metadata
- perform capture-specific presentation logic

Render should **not** continue to own:

- artifact discovery
- raw byte loading
- decode decisions
- uniform fallback policy for missing artifacts or decode failures

## Data Flow

The recommended runtime flow is:

1. `render_view(capture_id)` is called
2. the platform invokes `build_render_context(capture_id)`
3. the builder loads the capture row
4. the builder loads the artifact row
5. the builder loads artifact bytes
6. the builder performs minimal decode / classification
7. the builder produces `RenderContext`
8. render logic consumes `RenderContext`
9. final HTML is returned

In shorthand:

`render_view(capture_id)` -> `build_render_context(capture_id)` -> `render_from_context(context)`

This keeps the product surface unchanged while creating a real internal boundary.

## Core Object: `RenderContext`

`RenderContext` is the only new conceptual object in this MVP.

It is defined as:

- non-persistent
- built on demand
- render-only
- intentionally thin

### Required semantics

The first version of `RenderContext` should include four groups of information.

#### 1. Capture identity

Minimum fields:

- `capture_id`
- `capture_kind`
- `final_url`

Purpose:

- identify what is being rendered
- provide a stable URL/provenance anchor for the render layer

#### 2. Artifact identity

Minimum fields:

- `artifact_id`
- `artifact_storage_path`
- `artifact_content_type`

Purpose:

- let the builder and downstream render logic refer to the current evidence input explicitly
- keep the first phase compatible with the existing direct-artifact render path

#### 3. Decode result

Minimum fields:

- `decoded_html_or_text`
- `decode_ok`
- `decode_error_summary`
- `is_html_like`

Purpose:

- unify the most basic interpretation step that render currently performs ad hoc
- let render consume a standard outcome instead of re-running decode logic itself

#### 4. Provenance inputs

Minimum fields:

- `finished_at`
- `session_reuse_flag`
- `provenance_label_inputs`

Purpose:

- standardize the inputs used for banners or provenance labels
- keep provenance formatting from being reinvented in each render path

## Explicit Exclusions from `RenderContext`

The first version must **not** include:

- dependency graphs
- dedupe lineage objects
- replay QA results
- POST request/response interpretation
- DOM snapshots
- screenshots
- session traces
- frontier or scheduler context
- governance or approval state

These are excluded on purpose so that Milestone 1 stays narrow and does not become a disguised full interpretation-layer project.

## Component Boundaries

### Storage / Capture Access Responsibilities

Responsible for:

- capture lookup
- artifact lookup
- raw byte access
- base metadata access

Not responsible for:

- decode interpretation
- render contract assembly
- provenance normalization

### Interpretation Builder Responsibilities

Responsible for:

- converting raw evidence inputs into `RenderContext`
- minimal decode and fallback classification
- provenance input normalization
- normalizing render-time error states

Not responsible for:

- final HTML output
- dependency graph construction
- dedupe logic
- replay QA logic
- export packaging

### Render Responsibilities

Responsible for:

- consuming `RenderContext`
- final presentation
- capture-specific display logic
- provenance display

Not responsible for:

- raw evidence lookup
- raw decode policy
- fallback normalization policy
- platform interpretation concerns

## Error Handling Strategy

The builder should normalize a small set of render-time failure modes.

### Capture not found

If `capture_id` cannot be resolved:

- the builder returns a normalized not-found state
- render returns a standard capture-not-found output

### Artifact missing

If the capture exists but the artifact row or storage object cannot be resolved:

- the builder returns an artifact-missing state
- render returns a standard artifact-missing output

### Decode failure

If artifact bytes exist but cannot be decoded for HTML/text render:

- the builder sets `decode_ok = false`
- includes `decode_error_summary`
- provides a fallback render input path such as byte-preview text

### Non-HTML-like content

If bytes decode but the content is not suitable for direct HTML rendering:

- the builder sets `is_html_like = false`
- render uses a standard non-HTML fallback presentation

### Explicitly deferred failure modes

This phase does **not** normalize:

- multi-artifact conflict resolution
- DOM/screenshot fallback
- dependency-missing repair behavior
- replay-fidelity classification
- live repair or network fetch fallbacks

## Testing Strategy

The MVP should be tested as an architectural seam, not as a replay feature set.

### Required test coverage

1. **Happy-path GET/HTML render**
   - builder constructs `RenderContext`
   - render still returns the expected HTML output

2. **Missing artifact**
   - builder normalizes the failure
   - render produces the standard fallback output

3. **Decode failure**
   - builder produces a failed decode state
   - render uses the standard fallback path

4. **Missing capture**
   - builder produces not-found state
   - render returns standard not-found output

5. **Boundary test**
   - render no longer owns the full raw lookup/decode path directly
   - the builder is the canonical pre-render interpretation entry point

### Explicitly deferred tests

This phase does not require:

- replay-fidelity tests
- dependency-graph tests
- export tests
- POST/DOM/screenshot interpretation tests
- complex performance tests

## Why This Design Is Worth Doing

This MVP does **not** exist because the current system is incapable of rendering stored HTML. It exists because the current render path already contains the first interpretation logic that would otherwise keep growing inside render itself.

This design gives WebArchiver three benefits at low cost:

1. it keeps the current product surface intact
2. it extracts the minimal render-interpretation seam into a platform-owned contract
3. it creates a clean evolution path toward a richer interpretation layer later without forcing that heavier design into Phase 1

## Phase 1 Completion Criteria for This Subproject

The Evidence Interpretation Layer MVP is complete when:

- GET/HTML render still works through the existing entry point
- a platform-owned `RenderContext` builder exists conceptually and in the render path
- the render layer consumes standardized inputs rather than performing all raw lookup/decode responsibilities itself
- missing capture, missing artifact, and decode failure are normalized consistently
- the team has a clear path to evolve this seam later into richer interpretation objects if Phase 2 requires it

## Deferred to Later Phases

The following remain explicitly outside this design and should be addressed only in later milestones or Phase 2:

- persistent page manifests
- render input manifests as long-lived objects
- dependency indexes as first-class persistent structures
- dedupe lineage models
- replay QA systems
- WARC/WACZ export implementation
- POST / DOM / screenshot / session-trace evidence families
- route/frontier/extraction/render spec families
- compiler/planning and restricted runtime layers
