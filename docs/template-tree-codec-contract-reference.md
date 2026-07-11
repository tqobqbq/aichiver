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
- `semantic_policy`, `record_asserts`, `runtime_asserts`, `failure_policy`
- `derives`, `volatiles`, `defaults`, `schema_migration`, `extraction_engine`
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

## Boundary

`codec.html` is not a free-form template language. It is a governed route-package
artifact for site-AI crawlers. Site-specific behavior belongs in numbered Python
crawler scripts; `codec.html` should carry only the render/extract contract,
hole metadata, and fixed page structure needed for replay and drift checks.
