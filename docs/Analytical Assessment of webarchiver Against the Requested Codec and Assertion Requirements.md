# Analytical Assessment of webarchiver Against the Requested Codec and Assertion Requirements

## Executive Summary

`tqobqbq/webarchiver` is an **early-public but conceptually ambitious** Python project. The public repository currently shows **0 GitHub stars and 0 forks**, the package metadata is still **version 0.1.0**, and the repository’s own readiness contract explicitly says the project **must not be called productized until all gates are green**, with current local blockers still listed in the documentation. At the same time, the repository already contains a substantial `site_ai/template_tree` subsystem with a **single-artifact `codec.html` format**, a **compiled execution plan cache**, **whitespace-tolerant canonicalization**, **combined assert+extract runtime**, **embedded JSON/script handlers**, and **round-trip residual accounting**. In other words: the direction is serious and unusually well thought through, but the public project is still best described as an **advanced prototype / pre-product engine**, not a mature finished platform. citeturn10view0turn27view0turn37view0turn11view0turn14view0turn33view4turn32view1

Against the four explicit requirements, my bottom line is:

| Requirement | Assessment |
|---|---|
| LLM-selectable data locations at extraction time; LLM may return or ignore fields | **Partially met in spirit, not met in runtime form.** The project already models author-controlled inclusion, omission, derived/default fields, `opaque`, and `extract=false`, and the docs explicitly position the LLM as the designer of what counts as retained data. But the runtime extract path is deterministic and compiled; I did not find a runtime, per-page LLM decision layer that selects among alternative locations during extraction. citeturn22view1turn15view0turn29view1turn29view2turn14view1turn35view8 |
| Strong structural exact assertions with round-trip drift detection, pinpointing missing/extra parts while tolerating presentation-only differences | **Partially met, with an important gap.** The engine already performs anchor assertions, structure-scope checks, residual accounting, and conditioned round-trip verification outside relaxed masks. It tolerates **whitespace-only** presentation drift, but I did **not** find attribute-order normalization, richer DOM-path localization for missing/extra parts, or a full tolerant structural diff that pinpoints exact subtree edits. citeturn18view6turn33view4turn34view0turn34view1turn29view0turn35view8 |
| Special handling for `<script>` and JSON, including string-level extraction templates | **Substantially met for JSON-like carriers, not fully met for arbitrary JavaScript.** There are handlers for `ld+json`, `__NEXT_DATA__`, `application/json`, and a generic assigned-JSON script form; there is also first-class support for JSON path projection, token holes, and **string-part extraction templates** inside JSON strings. The remaining gap is broader JavaScript/AST-aware handling outside JSON or obvious JSON-assignment carriers. citeturn19view3turn21view2turn21view0 |
| High-performance template generation and combined extract+assert in a single artifact | **Largely met on the runtime side; only partly evidenced on the induction side.** The project already defines `codec.html` as the **single annotated-HTML serialization**, compiles it into a cached `Plan`, and runs assert+extract in one indexed pass with precompiled anchors and JSON projections. What is less well evidenced in the inspected materials is a similarly mature performance story for **template induction/generation throughput** and benchmarking. citeturn14view0turn32view1turn32view2turn33view4turn35view2 |

The most elegant path forward is **not** to discard the current design. The project’s strongest idea is already the right one: **keep a human-readable, single-artifact codec that is the renderable page skeleton itself, and compile it into a fast runtime IR**. The next step is to strengthen that core with a **tolerant DOM assertion layer**, a **general embedded-script carrier registry**, and a **bounded LLM ambiguity layer** that is invoked only where deterministic extraction cannot decide among multiple plausible field locations. citeturn14view0turn32view1turn35view2turn43search0turn44search4

## What the Project Already Has

The repository’s current `site_ai/template_tree` subsystem is not a vague plan; it is a concrete engine with distinct modules for canonicalization, codec serialization, extraction, rendering, induction, embedded data handling, and compiled runtime plans. The in-memory model is a `Template` made of literal HTML parts interleaved with typed `Hole` objects, and that same structure is used for forward rendering, backward extraction, and serialization to `codec.html`. `Hole` already includes semantics such as `volatile`, `opaque`, `default`, `derive`, `assert_depth`, `extract`, and embedded-carrier metadata. citeturn11view0turn15view0

The single-artifact idea is already implemented cleanly. The `codec.html` file is described in code as “the single annotated-HTML serialization of a Template,” where the page skeleton remains literal HTML, holes are inline markers, and a small inert `<script type="application/webarchiver+codec">` block carries dissolved contract metadata that is not obvious from the HTML markers themselves. The code states an explicit serialization round-trip invariant: `to_codec_html(from_codec_html(codec)) == codec`. citeturn14view0turn13view2

Runtime execution is also materially beyond a toy implementation. The hot path canonicalizes a page, builds a depth/offset side table, and runs one **combined** `assert_extract` scan that returns route status, drift items, extracted record data, residual spans, masks, and residual-quality summaries. The design document says the production path avoids a second render+diff pass and instead accumulates residual information during the same extraction/assert process; only materialization self-checks perform additional round-trip verification. The `Plan` compiler precomputes anchors, structure skeletons, JSON carrier projection targets, volatile matchers, derive logic, and render operations, and it caches compiled plans in an LRU keyed by content digest. citeturn33view4turn16view6turn35view2turn32view1turn32view2

The current system is already opinionated about governance. The design doc describes `assert_codec(codec, capture_id)` and `render_codec_preview(codec, record?)` as the codec-era tools, and the materialization stage is intended to fail closed if the codec schema, record schema closure, derive specs, JSON alignment, escape rules, or script↔codec pairing are invalid. The docs also specify per-crawler `N.py ↔ N.codec.html` pairing, append-only promotion rules, and masked round-trip checks during materialization rather than production crawling. citeturn35view8turn35view7

At the repository level, this subsystem sits inside a Python-first crawler stack that depends on FastAPI, SQLAlchemy, Playwright as an optional extra, `selectolax`, and `openai`, and the repository’s `productization-readiness.md` makes clear that “ready” is a gated local state, not yet a blanket success claim. That combination—serious internals but explicit non-readiness—is exactly why I would call the current status **architecturally promising, operationally pre-product**. citeturn27view0turn37view0

## Requirement Assessment

### Gap matrix

| Requirement | Current support in `webarchiver` | Key gap | Feasibility | Best design direction | Evidence |
|---|---|---|---|---|---|
| LLM-selectable data locations at extraction time; LLM may return or ignore fields | LLM is already positioned as deciding what data matters; holes support `opaque`, `default`, `derive`, and `extract=false`; extraction runtime is deterministic over `Template`/`Plan`. | No runtime, per-page LLM arbitration among multiple possible extraction locations; omission is authored into codec, not decided dynamically during extraction. | **High** | Add a bounded ambiguity layer: deterministic extraction first, then optional LLM adjudication only for explicitly marked ambiguous candidate groups. | citeturn22view1turn15view0turn29view1turn29view2turn14view1turn35view8 |
| Strong structural exact assertions with tolerant round-trip | Anchor matching, `assert_depth`, structure-skeleton comparison, residual masks, masked round-trip checks, and drift items are already implemented. | Tolerance appears limited mainly to whitespace; no evident attribute-order normalization; mismatch localization is not yet a path-aware missing/extra DOM diff. | **High** | Keep the current depth-indexed engine, but add canonical tag/attribute comparison, subtree hashing, and path-addressable structural diffs. | citeturn18view6turn34view0turn34view1turn33view4turn29view0turn35view8 |
| `<script>` and JSON special handling, including string-level templates | Strong support exists for JSON carriers in scripts and JSON string-part extraction. | Limited beyond JSON and JSON-assignment patterns; no general JavaScript AST-level carrier extraction discovered in inspected code. | **Medium to high** | Introduce a pluggable embedded-carrier registry with JSON fast path plus AST-backed JS assignment and template-literal handlers. | citeturn19view3turn21view2turn21view0 |
| High-performance template generation and single-artifact extract+assert | Runtime side is strong: `codec.html`, `Plan` cache, compiled anchors/projections, one combined `assert_extract`, documented two-pass O(n) runtime. | Runtime performance is well articulated; induction/template-generation performance targets and benchmark evidence are much less visible in inspected materials. | **High** | Preserve single artifact; add induction benchmark corpus, sampling cache, fragment fingerprinting, and mutation-based regression tests. | citeturn14view0turn32view1turn32view2turn33view4turn35view2 |

### Requirement one

The project already shares the **philosophy** behind this requirement. The Chinese design document says the LLM is not only used to generate extraction code; it is supposed to decide whether a script is worth generating, which fields to store, whether body/images/CSS/JS should be saved, and how data should evolve over time. The data model likewise already supports omission and partial retention through `opaque`, `default`, `derive`, and especially `extract=false`, which lets a scope be asserted without storing values from it. citeturn22view1turn15view0turn29view1turn29view2

The gap is that these decisions are **authored into the codec**, not **made by an LLM during extraction**. The actual runtime extract path canonicalizes the input, builds state, and runs `_extract` deterministically; there is no runtime model call, candidate ranking, or per-field adjudication interface in the path I inspected. That means the current system supports “LLM chooses the long-term contract” much more strongly than “LLM chooses among location candidates at extraction time on each page.” citeturn14view1turn33view4turn35view8

My recommendation is to keep the current deterministic core and add **explicit ambiguity groups** rather than a free-form runtime LLM. In practice, a codec could declare several candidate locations for the same logical field, each with evidence snippets, provenance labels, and confidence priors produced during induction. Extraction would first try cheap deterministic ranking. Only if multiple active candidates remain viable would the system call an LLM with a tiny bounded context and a typed answer contract such as: `select: candidate_a | candidate_b | abstain`, plus `store: true | false`. That gives the user the requested runtime flexibility without turning the entire extractor into an expensive per-page model invocation. This is also consistent with Kadoa’s official positioning that the scalable pattern is to compile to deterministic extraction code and use AI only where it meaningfully reduces maintenance, not on every extraction step. citeturn43search0turn43search10

The most practical design options are:

| Design option | Advantages | Tradeoffs |
|---|---|---|
| Static-only authored omission | Fastest and simplest; closest to current system. | Does **not** satisfy the “at extraction time” requirement. |
| Deterministic extraction plus bounded LLM adjudication on declared ambiguous groups | Best balance of cost, explainability, and fidelity. | Requires a new candidate-group data model and evidence packaging. |
| Fully runtime LLM extraction from page context | Very flexible. | Expensive, hard to benchmark, hard to make fail-closed, and in tension with the project’s current compiled-codec philosophy. |

Given the current architecture, I would rate this requirement as **high-feasibility** if implemented as the second option, and **low-elegance** if implemented as the third.

### Requirement two

This is where the project is already unusually strong compared with typical scraping systems. The canonicalization layer explicitly creates a whitespace-folded canonical stream with raw-to-canonical span mapping. The execution engine records drift as structured `DriftItem`s, distinguishes `ok`, `drift`, `extract_incomplete`, and `route_mismatch`, and computes residual masks plus quality summaries. The design document also specifies a conditioned round-trip invariant: outside declared relaxed regions, `apply_residual(render(template, record)) == page`. citeturn18view6turn33view4turn16view6turn29view0turn35view8

It also already has a notion of tolerant structural assertion via `assert_depth="structure"`. In that mode, the engine compares a tag “skeleton” of the authored scope against the observed scope, rather than demanding full byte equality. That is a real structural-assertion feature, not just a selector existence check. citeturn34view0turn34view1turn32view2

But the requirement you gave is stricter and more precise than the current implementation. I see two major gaps.

The first is **presentation-only tolerance breadth**. The code and docs clearly support whitespace tolerance, including `<pre>` exceptions, but I did not find evidence that the structural assertion layer normalizes **attribute order**, canonicalizes boolean/quoted attribute variants, or separates semantic attributes from presentation-only attributes. Today, the structure-skeleton check is based on tokenized open/close/void tag keys rather than a richer canonical DOM signature. That is good enough for many drift cases, but not enough for “exact structure with presentation-only tolerance.” citeturn18view4turn18view6turn34view1

The second gap is **pinpointing missing and extra parts**. Current drift reporting is strong at the level of “anchor missing,” “structure skeleton mismatch,” iterator count errors, relation assertion failure, or JSON path drift. What it does not yet appear to provide is a fine-grained DOM-path diff such as: “inside `article > header > h1`, one extra `<span>` sibling appeared after child 2,” or “attribute set differs only in order, tolerated,” or “missing subtree rooted at path `/body/main/article/section[3]`.” citeturn33view3turn33view5turn34view0turn21view0

The elegant way to close both gaps is to upgrade the current structure layer, not replace it:

```mermaid
flowchart TD
    A[Input HTML] --> B[Tokenize and canonicalize]
    B --> C[Depth and offset index]
    C --> D[Canonical tag nodes]
    D --> E[Attribute bag normalization]
    E --> F[Subtree hash cache]
    F --> G[Path-aware structural assertion]
    G --> H[Drift report]
    H --> I[Missing or extra paths]
    H --> J[Tolerated presentation-only diffs]
    H --> K[Masked round-trip residuals]
```

The algorithm I recommend is:

| Layer | Proposed behavior |
|---|---|
| Text tolerance | Keep the current whitespace-folded canonical stream and raw span mapping. |
| Tag tolerance | Normalize tag names as today; preserve HTML parsing reality rather than raw regex matching. |
| Attribute tolerance | Convert attributes to canonical bags with sorted keys, normalized boolean/value forms, and a small ignore-list for explicitly presentation-only attributes when configured. |
| Structural exactness | Compute per-node hashes from tag name + normalized attribute bag + child hashes; equal hashes skip recursion. |
| Pinpointing | On first unequal hash, recurse locally and emit JSON-Pointer-like DOM paths for missing/extra/changed children and attributes. |
| Round-trip | Keep the existing residual-mask model and compare only outside declared relaxed zones. |

This is **high-feasibility** because the project already has the prerequisites: tokenization, depth indexing, masked residuals, and scope-level structural assertions. The work is mainly in replacing simple tag-skeleton equality with a richer canonical subtree comparator. citeturn18view6turn34view0turn35view2

### Requirement three

This is the requirement where the current implementation is closest to the target. The embedded-data module already supports multiple JSON/script carrier types: explicit `json`, `ld+json`, `__NEXT_DATA__`, `application/json`, and a `generic-json` case for scripts containing assigned object/array literals. The JSON projector is optimized around declared projection targets instead of full-object materialization, and the codec layer compiles authored JSON hole markers into aligned carrier metadata. citeturn19view3turn21view1turn21view2turn32view2

More importantly, the project already supports the “string-level extraction template” idea. In authored JSON, a `{{field}}` marker may occupy an entire token or appear **inside a JSON string leaf**. The codec compiler rewrites those holes into sentinels, derives `string_parts` specs, and the extractor later reconstructs field values by splitting the live string according to the compiled literal/field chunk pattern. That is almost exactly the kind of feature your requirement asks for. citeturn21view2turn21view0

The remaining limitation is that this sophistication is focused on **JSON or JSON-like carriers**, not on arbitrary JavaScript. The `generic-json` handler relies on a regex-shaped “assignment ends in object/array” pattern; that is useful, but it is not a full JavaScript parser and will not robustly handle broader script idioms such as nested assignment expressions, function-wrapped state blobs, concatenated strings, template literal assembly, or state-building expressions that only become JSON-like after evaluation. citeturn19view3turn21view1

I would therefore rate this requirement **substantially met but not completed**. The right next step is a three-tier carrier registry:

| Tier | Purpose | Recommendation |
|---|---|---|
| Fast JSON tier | `ld+json`, `__NEXT_DATA__`, `application/json`, authored `data-wa--json`, obvious assigned-JSON scripts | Keep and extend the current path-projection approach. |
| Structured JS tier | Plain JS assignments whose RHS can be parsed statically without execution | Add AST-backed extraction of assignment RHS, object literals, array literals, and template literals. |
| Unsafe/dynamic tier | Arbitrary scripts requiring execution or environment-dependent evaluation | Do not evaluate by default; allow explicit plugin handlers or browser-captured post-init state snapshots. |

That preserves the project’s **fail-closed** posture while extending the reach of script handling in a principled way. The current repository already shows that the architecture is ready for such a registry because it treats embedded carriers as named handlers with compiled alignment metadata. citeturn19view3turn32view2

### Requirement four

The runtime side of this requirement is already one of the strongest aspects of the design. The project explicitly defines `codec.html` as the one artifact that can render, extract, and serialize the same template model. The docs detail a compiled `Plan` format with cached anchors, JSON projection targets, derive plans, and render ops. The hot path is documented as a depth-indexing pass plus an anchor-splitting/assert-extract pass, both linear in the page size, with no separate DOM tree and no second render+diff in production. citeturn14view0turn32view1turn35view2turn33view4

So if the requirement is “single artifact that combines extraction and assertion,” the answer is: **yes, that is already the architecture**. The repository even frames `assert_codec` and `render_codec_preview` as the replacement for earlier template-era tools, and it enforces per-crawler codec governance at materialization/promotion time. citeturn35view8turn35view7

The weaker part is the “high-performance template generation” half. The codebase clearly contains induction and hot-path profiling modules, but in the specific materials I inspected, the rigorous performance story is far more explicit for **execution** than for **template generation/induction**. I found concrete runtime claims and compiled structures, but not an equally explicit benchmark contract for induction throughput, mutation robustness, or sample-scaling costs. That does not mean the project lacks induction logic; it means the repo evidence I inspected makes the runtime side much easier to trust than the induction side. citeturn11view0turn32view1turn35view2

My recommendation is to preserve the single-artifact contract externally while adopting a more explicit two-layer architecture internally:

```mermaid
graph TD
    A[Sample pages] --> B[Induction and synthesis]
    B --> C[Human-readable codec.html]
    C --> D[Content-digest compiler]
    D --> E[Plan IR]
    E --> F[Fast render]
    E --> G[Fast extract]
    E --> H[Fast assert]
    G --> I[Record]
    H --> J[Drift and residual]
    F --> K[Preview and round-trip]
    L[Optional bounded LLM adjudicator] --> G
    L --> H
```

This keeps the current elegant external interface while giving the runtime permission to become increasingly aggressive about compilation and caching.

## Relevant Open Source and Commercial Comparators

No open-source or commercial system I found offers the exact same combination of **human-readable single-artifact codec**, **deterministic render/extract/assert symmetry**, **masked round-trip semantics**, **specialized JSON carrier projection**, and **bounded LLM-driven field governance**. The closest projects each cover only part of the problem. That is not a criticism of those tools; it is also evidence that `webarchiver` is aiming at a comparatively uncommon design space. This is my inference from comparing the official materials below. citeturn41view5turn41view4turn40view4turn40view3turn45view0turn43search0turn44search0turn43search22turn43search9

### Candidate comparison

| Candidate | Type | Stars | Language | License | Key features most relevant here | Maturity | Relevance | Sources |
|---|---:|---:|---|---|---|---|---|---|
| Firecrawl | Open source + hosted | 141k | TypeScript | AGPL-3.0 for core, MIT for some SDK/UI parts | Agentic web interaction, schema-based structured output, MCP integration, hosted + OSS positioning | Very active; latest public release shown June 2026 | **Excellent** for LLM-guided extraction and web-to-structured-data workflows; **not** a round-trip codec/assertion system | citeturn41view1turn41view5turn40view0 |
| Crawl4AI | Open source | 70.3k | Python | Apache-2.0 | LLM-friendly crawling, deep crawl, CLI, extraction prompts | Fast-growing and active | **Excellent** for LLM-friendly crawl/extract pipelines; weaker on deterministic codec symmetry and structural round-trip | citeturn41view2turn41view4turn40view1 |
| Scrapy | Open source | 62.7k | Python | BSD-3-Clause | Mature crawl/extract framework, extensible parsing pipelines, broad ecosystem | Very mature and long-lived | **Excellent** execution substrate; low direct overlap with codec/round-trip semantics | citeturn40view3turn38search24 |
| Crawlee for Python | Open source | 9.3k | Python | Apache-2.0 | Reliable crawlers, browser automation, data extraction for AI/LLMs/RAG, proxy rotation | Active; latest release shown June 2026 | **Strong** operational substrate for modern crawling; limited direct support for single-artifact codec/assert | citeturn40view4 |
| jsondiffpatch | Open source | 5.3k | TypeScript | MIT | JSON diff/patch plus HTML and annotated formatters | Mature but slower-moving | **Strong component** for structured drift visualization; not an HTML template extractor | citeturn45view0 |
| diff-match-patch | Open source | 8.1k | Multi-language | Apache-2.0 | High-performance text diff, fuzzy match, patch, multi-language ports; archived | Mature but archived | **Useful component** for tolerant text-layer diffing, but not DOM-aware enough by itself | citeturn45view1 |
| Kadoa | Commercial | N/A | SaaS | Proprietary | Self-healing workflows, data quality checks, logged fixes, deterministic-code philosophy for scale | Newer but highly relevant | **Closest commercial philosophy** to the requested system | citeturn43search0turn43search10 |
| Zyte API | Commercial | N/A | SaaS/API | Proprietary | Browser or HTTP extraction, automatic AI extraction, custom LLM attributes, typed extraction families | Very mature | **Excellent** production extractor; less codec-centric and less round-trip oriented | citeturn44search0turn44search1turn44search4turn44search2 |
| Diffbot | Commercial | N/A | SaaS/API | Proprietary | Rule-less AI extraction, Crawlbot, extraction APIs, custom rulesets/prefilters | Very mature | **Excellent** large-scale extraction product; weaker fit for explicit human-readable codec-as-contract | citeturn43search22turn43search11turn43search7 |
| Browse AI | Commercial | N/A | SaaS | Proprietary | No-code robots, monitoring, API, turn websites into live datasets/APIs | Mature | **Good** for no-code monitoring and operational extraction; limited fit for strict structural codec contracts | citeturn43search9turn43search13turn43search23 |
| Bright Data Scraper Studio self-healing tool | Commercial | N/A | SaaS | Proprietary | AI-powered self-healing refactor tool for broken scrapers and field changes | Mature vendor surface | **Relevant** to repair workflows, but more repair-assistant than codec architecture | citeturn43search14 |

The comparison suggests a clear architectural split in the market. Firecrawl, Crawl4AI, Zyte, Diffbot, and Kadoa treat the problem primarily as **web acquisition + structured extraction + operational reliability**. `webarchiver`, by contrast, is trying to make the extraction contract itself a **versioned, auditable artifact that is also renderable**. That is the project’s most defensible differentiator, and I would preserve it. citeturn41view5turn40view1turn44search0turn43search22turn43search0turn14view0

## Recommended Implementation Architectures

My recommendation is an **evolutionary architecture** built on the current `codec.html` direction, not a greenfield rewrite. The best architecture keeps the current human-readable artifact, strengthens the assertion semantics, and isolates any runtime LLM use behind an explicit cost/ambiguity boundary.

### Preferred architecture

**External contract**

Keep a single file that is still fundamentally the page skeleton:

- literal HTML as authored anchor/context;
- inline hole markers for fields and scopes;
- a config block carrying non-obvious metadata such as record schema, candidate groups, embedded handler plans, relaxations, decode chains, and drift policies.

This aligns with the current `codec.html` implementation and remains easy for humans and LLMs to review. citeturn14view0turn35view8

**Internal compiled model**

Compile `codec.html` into a runtime IR with:

| Runtime IR component | Role |
|---|---|
| Anchor plan | Distinguish unique vs. non-unique anchors and bound search scope. |
| Canonical DOM node plan | Compare normalized tag/attribute structure, not just token skeletons. |
| Embedded carrier plan | Fast projection for JSON and AST-backed extraction for structured JS carriers. |
| Candidate-group plan | Declare alternative locations for one logical field plus runtime selection policy. |
| Render plan | Precompiled render steps and masks for round-trip accounting. |
| Assertion plan | Per-field and per-scope match modes, tolerances, and relaxations. |

This matches the spirit of the current `Plan` compiler while extending its expressive power. citeturn32view0turn32view1turn32view2

### Recommended extraction and assertion pipeline

```mermaid
flowchart TD
    A[Load codec.html] --> B[Compile or fetch cached Plan]
    B --> C[Tokenize and canonicalize page]
    C --> D[Build depth and offset index]
    D --> E[Route check by root anchor]
    E --> F[Deterministic hole extraction]
    F --> G[Embedded carrier handlers]
    G --> H[Candidate-group resolution]
    H --> I[Optional bounded LLM adjudicator]
    I --> J[Record assembly]
    J --> K[Structural assertions]
    K --> L[Residual and mask accounting]
    L --> M[Masked round-trip validation]
    M --> N[Output status, drift, record, quality]
```

The runtime policy should be:

- deterministic first;
- LLM only on marked ambiguity groups;
- fail closed when confidence is low or evidence is insufficient;
- always emit provenance about which location was selected and why.

That is both operationally sane and consistent with how Zyte and Kadoa position AI-assisted extraction: typed schemas, bounded problem shapes, and attention to operational reliability rather than unconstrained model improvisation. citeturn44search4turn43search0turn43search10

### Tolerant structural assertion algorithm

I recommend the following semantics:

| Assertion mode | Meaning |
|---|---|
| `byte_exact` | Full byte equality outside masked regions. Good for especially stable shells. |
| `structure_exact` | Tag names, canonical attribute bags, child order, and required text-boundary anchors must match. Ignores whitespace-only text and attribute ordering differences. |
| `structure_relaxed` | Same as above, but configured to ignore declared decorative/presentational subtrees or attributes. |
| `boundary_only` | Equivalent to today’s `opaque` / minimal boundary trust. |
| `none` | Skip assertion for the region. |

For localization, emit drift records in a form like:

```json
{
  "path": "/body/main/article/header/h1",
  "kind": "extra_child",
  "observed": "<span class='badge'>",
  "expected": null,
  "tolerated": false
}
```

or:

```json
{
  "path": "/body/main/article/header/h1/@class",
  "kind": "attribute_order_only",
  "observed": ["headline", "featured"],
  "expected": ["featured", "headline"],
  "tolerated": true
}
```

These examples are my proposed contract format, not current repository behavior.

### LLM interaction patterns

The cleanest pattern is a **three-loop model**:

| Loop | When it runs | Role |
|---|---|---|
| Authoring loop | Induction / repair time | Design fields, candidate groups, tolerances, relaxations, storage policy. |
| Ambiguity loop | Extraction time, only if needed | Decide among a small set of candidate locations or choose to ignore/abstain. |
| Repair loop | After repeated drift | Suggest codec edits, new candidate groups, tighter or looser assertions, or new handlers. |

This design keeps ordinary pages cheap and deterministic while still satisfying the user’s requirement that an LLM may choose what to return or ignore at extraction time.

### Performance optimizations

The current repository already has the right instincts—compiled plans, precomputed anchors, and one-pass assert+extract. I would add the following:

| Optimization | Why it matters |
|---|---|
| Subtree Merkle hashes | Skip recursion on equal subtrees and localize diffs quickly. |
| Attribute-bag canonical cache | Avoid repeated normalization of common tag patterns. |
| Carrier-specific parser dispatch | Route JSON carriers to the current fast projector; send only selected scripts to the heavier JS parser. |
| Candidate-group gating | Avoid runtime LLM calls except on pages that actually require adjudication. |
| Warm-cache corpus benchmarks | Separate cold-compile cost from steady-state per-page cost. |
| Drift replay fixtures | Re-run historical drift cases after every compiler change. |

This is also compatible with the current runtime philosophy documented in the repo: fast compiled execution, no production re-induction, and no extra diff pass on the hot path. citeturn35view2turn32view1turn33view4

### Testing and benchmarking strategy

A credible implementation should be benchmarked on **three kinds of corpora**:

| Corpus | Goal |
|---|---|
| Stable pages | Verify low false-positive drift under benign whitespace/presentation changes. |
| Mutated pages | Inject missing nodes, extra wrappers, attribute-order changes, reordered decorative spans, JSON carrier perturbations, and script packaging changes. |
| Historical real drift | Measure whether failures are localized correctly and whether the LLM ambiguity layer improves recall without eroding precision. |

Success metrics should include:

- per-page cold and warm latency;
- false-positive structural drift rate;
- false-negative drift rate on injected mutations;
- correctness of missing/extra path localization;
- percentage of pages requiring runtime LLM adjudication;
- extraction precision/recall for ambiguous fields;
- induction throughput per sample cluster.

Because the repository already has an explicit readiness-and-governance mindset, adding these benchmarks would materially improve confidence rather than just create more tests. citeturn37view0turn35view8

## Prioritized Roadmap and Risks

### Recommended roadmap

| Priority | Task | Effort | Why now | Main risk |
|---|---|---|---|---|
| Highest | Add canonical attribute-bag normalization and path-aware DOM drift reporting | **Medium** | It closes the most important gap in requirement two while leveraging the current depth-indexed engine. | Overcomplicating canonicalization and increasing false negatives if tolerance is too broad. |
| Highest | Introduce candidate groups for one logical field plus bounded runtime LLM adjudication | **Medium** | It is the cleanest way to satisfy requirement one without abandoning deterministic extraction. | Cost creep and prompt instability if ambiguity groups are not tightly bounded. |
| High | Extend embedded handlers from JSON-only to AST-backed JS assignment extraction | **High** | It materially finishes requirement three and captures modern hydration/state patterns. | Parser complexity, language edge cases, and temptation to overreach into unsafe script evaluation. |
| High | Formalize drift taxonomy and output schema | **Low** | Required for review UX, debugging, benchmarking, and automated repair. | Taxonomy churn if done before the structural diff format settles. |
| High | Build mutation corpus and historical drift replay suite | **Medium** | Necessary to prove tolerant assertions work as intended and remain stable over time. | Benchmark maintenance overhead. |
| Medium | Add induction-side performance benchmarks and caching | **Medium** | Requirement four is only partly evidenced on the generation side. | Premature optimization before the induction contract stabilizes. |
| Medium | Add review UI surfaces for provenance, path diffs, chosen candidate locations, and relaxed masks | **Medium** | Enables human acceptance and model repair loops. | UI work can distract from core engine correctness. |
| Lower | Explore optional binary-packed runtime bundle for large deployments while keeping `codec.html` as canonical source | **High** | Useful only if runtime scale becomes extreme. | Violates elegance if it turns the canonical artifact into a secondary concern. |

### Recommended sequence

The best sequence is:

1. **Finish tolerant structural assertions first.**  
   This improves trust immediately and reduces the noise floor before adding more flexible field-selection behavior. citeturn34view0turn35view8

2. **Then add runtime candidate groups with bounded LLM adjudication.**  
   Once structural confidence is stronger, the system can safely allow selective runtime flexibility without becoming opaque. citeturn22view1turn43search0turn44search4

3. **Then generalize script handling beyond JSON.**  
   That widens page coverage after the core contract and assertion engine are stable. citeturn19view3turn21view2

4. **Then benchmark induction performance and tighten governance surfaces.**  
   At that point, the engine will have enough stable behavior to benchmark meaningfully. citeturn35view2turn37view0

### Key risks

The biggest architectural risk is **making the runtime “too AI-native.”** The repository’s current elegance comes from a deterministic, inspectable, fail-closed codec contract. If runtime LLM behavior becomes unconstrained, the system may become harder to debug, slower, and less governable—the exact failure mode Kadoa’s own scaling commentary warns against. citeturn14view0turn35view2turn43search10

The second major risk is **over-tolerant assertions**. It is easy to improve recall by relaxing structural checks, but a web-archival verifier needs the opposite bias: presentation-only changes should be tolerated, while semantic drift should still fail loudly. The current repository already has a good conceptual language for this via masks, `assert_depth`, `opaque`, and conditioned round-trip semantics; the future design should extend that language rather than water it down. citeturn15view0turn29view0turn35view7

The third risk is **script-handler scope creep**. JSON carriers are comparatively tractable. General JavaScript is not. The correct engineering move is to treat JS support as a registry of explicit, statically analyzable carrier patterns, not as a blanket commitment to “understand all scripts.” That preserves performance and keeps the system reviewable. This is partly why Zyte, Diffbot, and Kadoa all expose typed or strongly bounded extraction surfaces instead of promising unrestricted program understanding in the hot path. citeturn44search0turn44search4turn43search22turn43search0

Overall, my recommendation is straightforward: **treat the current `codec.html` architecture as the foundation, not a prototype to discard**. The system already has the right center of gravity. The work ahead is to **tighten structural exactness, add bounded runtime ambiguity resolution, and generalize embedded carriers carefully**, while preserving the project’s strongest property: an extraction contract that is simultaneously **readable, compilable, assertable, and renderable**. citeturn14view0turn32view1turn35view8