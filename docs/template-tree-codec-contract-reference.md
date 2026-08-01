# Template Tree Codec Contract Reference

`codec.html` is the single serialized artifact for a `Template`: fixed HTML bytes plus
annotated holes, followed by an inert JSON contract block:

```html
<script type="application/webarchiver+codec">
{ "codec_version": 1, "holes": {} }
</script>
```

## Render / Extract Model

- `Template.parts` is an ordered list of literal HTML strings and `Hole` values.
- Literal strings are fixed anchors. A literal `{{` in site content is escaped as `\{{`.
- The same template renders records forward and extracts records backward from a page.
- `assert_extract()` reports one of `ok`, `drift`, `extract_incomplete`, `route_mismatch`, or `unrouted`; oneof holes additionally report `no_form_matched` sub-drift and a root-level `no_form_anchor` route check.
- Extraction is anchor-based over canonicalized HTML and returns residual quality metrics.

## Hole Markers

| Marker | Meaning |
|---|---|
| `{{field}}` | Atomic escaped value |
| `{{{field}}}` | Rich HTML value |
| `{{#each field}}...{{/each}}` | Repeated item template |
| `{{#if field}}...{{/if}}` | Optional block |
| `{{#oneof field}}{{#form name}}...{{/form}}...{{/oneof}}` | Mutually-exclusive sub-form variants for one hole; drift is reported per sub-form and the record carries `{"form": name, ...}` |
| `{{@volatile:field}}` | Per-page volatile value |
| `{{@default:field}}` | Render from contract defaults, not extracted |
| `{{@opaque:field}}` | Assert boundary only, ignore subtree |

Scope controls are stored on HTML attributes:

- `data-wa--assert-depth`: `deep`, `structure`, `self`, or `none`
- `data-wa--extract="false"`: assert but do not store subtree values
- `data-wa--optional`: optional scope
- `data-wa--min-count` / `data-wa--max-count`: iterator runtime bounds
- `data-wa--json`: authored JSON carrier

## Contract Block

Supported top-level keys:

- `codec_version`, `page_type`, `sample_count`, `confidence`, `url_patterns`, `holes`
- `contract_version`, `apex_hostname`, `record_schema`, `record_identity`
- `semantic_policy`, `record_asserts`, `runtime_enrichment`, `runtime_asserts`, `failure_policy`
- `derives`, `volatiles`, `defaults`, `schema_migration`, `extraction_engine`, `structural_decisions`
- `meta`, `change_plan`, `owned_attr_prefixes`

Supported per-hole metadata keys:

- `presence`
- `count`
- `derive`
- `embedded`
- `embedded_align`

Unknown config keys and unknown hole metadata keys are rejected.

## Governance Checks

`prepare_codec_template()` derives contract meta and validates:

- record schema fields reference known stored or derived codec fields
- record identity fields reference known fields
- record asserts reference known fields
- derives use the supported closed vocabulary and only depend on stored fields
- volatiles/defaults reference matching volatile/default holes
- embedded JSON carriers include structural alignment metadata
- root anchors, scopes, optionals, and iterators are structurally valid

## Binding Invariants

These owner decisions are normative even after the design logs that introduced
them are removed:

- Every numbered crawler `N.py` is paired with `N.codec.html`; both files are
  governed package content and must be recorded in Git.
- Numbered codec bindings are append-only. A new page form gets a new number;
  it must not silently change the meaning of an existing number.
- Drift is fail-closed. Runtime code does not use an LLM to reinterpret a page
  that failed its codec. The offline reviewer must receive the complete available
  evidence efficiently. Full record/custom-table content, retained raw HTML, and
  explicit Artifact references are all valid authored representations; no batch
  Artifact, mandatory sidecar, or uniform indirection layer is required.
- Multi-form pages use one deterministic `oneof` contract. Form selection,
  stored relations, derive operations, and rendering must produce the same
  result for the same evidence.
- Induction and derive helpers may validate or execute an authored relation;
  they do not propose which fields are valuable.
- If two source fields are required to be equal, both values remain stored and
  the contract asserts equality. One side must not be discarded as an
  optimization.
- Whitespace inside `<pre>` is data and must be preserved through codec
  serialization, extraction, and rendering.
- Contract changes may be intentionally incompatible; do not retain obsolete
  compatibility branches that weaken validation or make bindings ambiguous.

## Boundary

`codec.html` is not a free-form template language. It is a governed route-package
artifact for Site-AI crawlers. Site-specific behavior belongs in numbered Python
crawler scripts; `codec.html` carries only the render/extract contract, hole
metadata, and fixed page structure needed for replay and drift checks.
