# Template Tree Codec Format Reference

This document describes an optional template-tree algorithm and file format. It is not
the Site-AI package file contract: a package may use zero, one, or many codecs under any
name, and codecs have no database identity or required relationship to Python files.

Within this optional format, `codec.html` is one serialized representation for a
`Template`: an inert JSON configuration block followed by fixed HTML bytes and
annotated holes:

```html
<script type="application/aichiver+codec">
{ "codec_version": 1, "holes": {} }
</script>
```

## Render / Extract Model

- `Template.parts` is an ordered list of literal HTML strings and `Hole` values.
- Literal strings are fixed anchors. A literal `{{` in site content is escaped as `\{{`.
- The same template renders records forward and extracts records backward from a page.
- Rendering uses one compiled `Plan` implementation. Passing a `Template` compiles it
  for that call; compile once and reuse the `Plan` when rendering multiple records.
- Given a `Template` or compiled `Plan`, `assert_extract()` reports `ok`, `drift`,
  `extract_incomplete`, or `route_mismatch`. Oneof holes additionally report
  `no_form_matched` sub-drift and a root-level `no_form_anchor` route check.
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
| `{{@default:field}}` | Render from `meta.defaults`, not extracted |
| `{{@opaque:field}}` | Assert boundary only, ignore subtree |

Scope controls are stored on HTML attributes:

- `data-wa--assert-depth`: `deep`, `structure`, `self`, or `none`
- `data-wa--extract="false"`: assert but do not store subtree values
- `data-wa--optional`: optional scope
- `data-wa--min-count` / `data-wa--max-count`: iterator runtime bounds
- `data-wa--json`: authored JSON carrier

## Configuration Block

Supported top-level keys:

- `codec_version`, `page_type`, `sample_count`, `confidence`, `url_patterns`
- `meta`: template metadata
- `holes`: per-hole metadata indexed by structural path

The compiler consumes `meta.record_asserts`, `meta.derives`, `meta.volatiles`, and
`meta.defaults`. Induction and merge helpers also use `meta.record_schema` and
`meta.structural_decisions`; `meta.owned_attr_prefixes` disambiguates site-owned
`data-wa--*` attributes. Other metadata keys are inert and round-trip unchanged.

Supported per-hole metadata keys:

- `presence`
- `count`
- `derive`
- `embedded`
- `embedded_align`

Unknown top-level config keys and unknown hole metadata keys are rejected.

## Compilation Checks

`compile_codec_html()` parses the artifact, validates its authoring constraints,
and compiles the immutable extraction/render plan. It rejects:

- duplicate stored record addresses
- missing root or child anchors, invalid iterator bounds, and invalid scope controls
- under-populated or unanchored `oneof` branches and `form` field collisions
- malformed equality assertions or assertions that reference unknown stored fields
- derive, volatile, and default metadata that does not match the corresponding holes
- derive expressions that reference unavailable earlier fields
- invalid derive operations, volatile specifications, handlers, or embedded alignments

## Algorithm Invariants

These invariants apply only when package code chooses this codec implementation:

- Drift is fail-closed. Runtime code does not use an LLM to reinterpret a page
  that failed its codec. The offline reviewer must receive the complete available
  evidence efficiently. Full record/custom-table content, retained raw HTML, and
  explicit Artifact references are all valid authored representations; no batch
  Artifact, mandatory sidecar, or uniform indirection layer is required.
- Multi-form pages use one deterministic `oneof`. Form selection,
  stored relations, derive operations, and rendering must produce the same
  result for the same evidence.
- Induction and derive helpers may validate or execute an authored relation;
  they do not propose which fields are valuable.
- If two source fields are required to be equal, both values remain stored and
  codec metadata asserts equality. One side must not be discarded as an
  optimization.
- Whitespace inside `<pre>` is data and must be preserved through codec
  serialization, extraction, and rendering.
- Format changes may be intentionally incompatible; do not retain obsolete
  compatibility branches that weaken validation or make bindings ambiguous.

Package updates may freely replace, rename, split, merge, or delete codec files. Exact Git
candidate commits and the database-selected current commit provide source review and activation;
the codec format does not impose an append-only filename or binding policy.

## Boundary

`codec.html` is not a free-form template language. When used, it carries a deterministic
render/extract plan, hole metadata, and fixed page structure. Site-specific behavior
remains ordinary package code invoked by `router.select(url, function_name, kwargs)`;
the router returns the method result. The platform neither discovers nor binds codec
files. The format contains no package or apex identity.
