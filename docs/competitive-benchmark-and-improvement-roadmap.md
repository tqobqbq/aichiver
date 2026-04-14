# WebArchiver Competitive Benchmark and Improvement Roadmap

> Date: 2026-04-14
> 
> Scope: summarize the current WebArchiver repository, benchmark it against strong open-source projects in web archiving / crawling / LLM extraction, and derive concrete improvement directions aligned with the current priority: **AI-generated scripts and frontier scheduling should advance in parallel**, with **OpenAI GPT** as the initial real LLM provider.

---

## 1. Executive Summary

WebArchiver already has a differentiated product direction:

- it is **not only** a web archiver
- it is **not only** a crawler
- it is **not only** an LLM extractor
- it is trying to combine:
  - archival evidence preservation
  - iterative search-engine-style frontier crawling
  - LLM-assisted generation of site-specific crawler scripts
  - controlled rollout / review / trust gating for generated code

That strategic direction is strong.

The main problem is **execution depth**, not concept quality.

Compared with leading open-source projects, the repository is currently strongest as a:

- promising architecture prototype
- script-driven crawl platform scaffold
- governance-first generated-script experiment

It is **not yet** strong enough in:

- real LLM specialization
- frontier modeling and scheduling
- archive-grade replay/export
- search/indexing depth
- sandboxed generated execution
- browser interaction workflows

The highest-value next move is **not** to change the overall direction. It is to make the current architecture real.

---

## 2. Current WebArchiver Snapshot

### 2.1 Product definition

From `README.md`, `docs/requirements-and-framework.md`, `docs/architecture.md`, and `docs/crawler-engine.md`, WebArchiver is intended to be:

- a Python-first archival crawler
- aimed initially at forums, blogs, and personal sites
- multi-user and workspace-aware
- backed by PostgreSQL + artifact storage
- able to capture via:
  - requests/httpx style fetching
  - Playwright-based capture
  - browser extension capture
  - browser-assisted session reuse
- able to generate domain-specific crawler scripts from prior captures
- able to iteratively discover and prioritize valuable URLs through `crawl_frontier`

### 2.2 Verified architecture in this repository

Core runtime pieces visible in code:

- CLI entrypoint: `src/webarchiver/main.py`
- FastAPI app and route registration: `src/webarchiver/api/app.py`
- primary orchestration service: `src/webarchiver/service.py`
- script workflow: `src/webarchiver/script_service.py`, `src/webarchiver/script_context.py`
- generated script workflow: `src/webarchiver/generated_workflow.py`, `src/webarchiver/script_generation.py`
- frontier runner: `src/webarchiver/frontier_runner.py`
- storage backends: `src/webarchiver/storage/`
- DB schema: `src/webarchiver/db/models.py`
- external routing model: `scripts/router.py`
- baseline scripts:
  - `scripts/domain/requests_baseline.py`
  - `scripts/domain/playwright_baseline.py`
  - `scripts/domain/post_baseline.py`
  - `scripts/domain/example_com.py`

### 2.3 Key strengths already present

#### A. Script-driven architecture

WebArchiver has a better specialization story than many crawler projects because the system is explicitly designed around domain-specific scripts instead of only declarative crawl rules.

#### B. Thin-main / strong-script split

The architecture tries to keep the main application responsible for:

- routing
- execution boundaries
- review / trial tracking
- queue state
- policy

while crawler scripts own:

- capture logic
- domain-specific persistence
- discovery
- render behavior

That is a good foundation.

#### C. Governance concept for generated code

The repository already has an unusually strong idea compared with many AI scraping projects:

- trial runs
- self-validation
- human review metadata
- DDL gating

This is a meaningful differentiator.

#### D. Multi-user and workspace-aware foundation

Unlike many scraper-first projects, WebArchiver already models:

- users
- workspaces
- roles
- tokens
- session credentials
- audit logs

This makes it more suitable for a real product.

---

## 3. Current Gaps in the Actual Code

The docs describe a stronger system than the current implementation in several places.

### 3.1 AI provider is still a heuristic stub

`src/webarchiver/ai/providers/claude.py` does **not** call a real LLM.

Current behavior:

- checks whether sample URLs contain substrings like `/thread/`, `/topic/`, `/article/`, `/tag/`, `/archive/`
- derives simple boolean flags
- writes a generated script from a template

So today, “AI-generated scripts” are closer to **template-assisted script generation from URL heuristics** than true LLM-driven specialization.

### 3.2 Frontier runner is still very thin

`src/webarchiver/frontier_runner.py` currently:

- selects queued items
- orders by `should_render`, `suggested_priority`, `id`
- uses a simple apex-domain cooldown
- marks item states across `queued -> claimed -> fetched/failed`

What is missing:

- strong canonicalization
- duplicate merge / URL signature logic
- recrawl policy state
- content-change awareness
- real depth propagation
- crawl-cost estimation
- adaptive host throttling
- trap detection integrated into the ingest path

### 3.3 Search is minimal

`src/webarchiver/search/service.py` currently:

- loads the most recent GET/POST captures
- matches simple text against `final_url` and `error_message`

It is not yet a full-text archive search system.

### 3.4 Storage abstraction is incomplete

The repository has storage backends, but the implementation still shows local-path assumptions.

Examples:

- `src/webarchiver/storage/factory.py` hardcodes the local artifact root
- render logic in the current script stack relies on stored file paths directly in places described by the docs/review notes

That makes S3 / remote storage support weaker than the abstraction suggests.

### 3.5 Path portability is weak

Several modules hard-code repository-local absolute paths under `/root/projects/webarchiver/...`, including:

- `src/webarchiver/service.py`
- `src/webarchiver/script_generation.py`
- `src/webarchiver/storage/factory.py`

That will hurt packaging, deployment, testing, and multi-environment operation.

### 3.6 Browser behavior is underpowered

Playwright exists, but mostly as a capture transport.

Missing product surface:

- click/scroll/paginate flows
- login bootstrap workflows
- reusable browser action sequences
- explicit interaction plans for dynamic sites

### 3.7 Extractor surface is not mature yet

The repository includes extraction-related structure, but the extractor side is not yet a first-class implemented subsystem.

---

## 4. External Project Landscape

This section summarizes the strongest projects worth borrowing from.

> Note: star counts below are point-in-time values gathered from the live benchmark work completed during this session and should be treated as approximate snapshots.

---

## 5. Category A — LLM-First Crawlers / Scrapers

### 5.1 Firecrawl

- Repo: <https://github.com/firecrawl/firecrawl>
- Stars: ~108.5k
- Stack: TypeScript backend, multi-language SDKs
- Positioning: “web data API for AI”

#### What stands out

- clear API surface:
  - `search`
  - `scrape`
  - `crawl`
  - `map`
  - `extract`
  - `interact`
  - `agent`
- treats clean markdown / structured JSON / screenshots as primary outputs
- handles JS-heavy pages, browser interaction, media extraction
- strong MCP / agent integration story

#### Borrowable ideas

- make discovery a separate product surface (`map` equivalent)
- make structured extraction a first-class API, not only script output
- expose browser interaction as an explicit action surface
- think in terms of composable crawl capabilities, not just “run a script”

### 5.2 Crawl4AI

- Repo: <https://github.com/unclecode/crawl4ai>
- Stars: ~63.9k
- Stack: Python + browser automation
- Positioning: LLM-friendly crawler for markdown / structured extraction / deep crawling

#### What stands out

- strong separation of:
  - browser config
  - crawl strategy
  - deep crawl strategy
  - extraction strategy
  - session management
- supports both no-LLM and LLM extraction strategies
- deep crawl modes already include BFS / DFS / best-first style ideas
- crash recovery / resume state mindset
- markdown quality is treated seriously

#### Borrowable ideas

- split WebArchiver’s future AI flow into:
  - domain profiling
  - traversal strategy
  - extraction strategy
  - browser/session strategy
- add no-LLM extraction before LLM fallback
- add crash recovery and multi-phase crawl workflows

### 5.3 Browser-Use

- Repo: <https://github.com/browser-use/browser-use>
- Stars: ~87.6k
- Stack: Python + Playwright + multi-LLM agent pattern
- Positioning: LLM agent operates a real browser from natural-language tasks

#### What stands out

- natural-language task → browser interaction loop
- strong reasoning + interaction pattern for complex sites
- good fit for login flows, navigation sequences, multi-step extraction

#### Borrowable ideas

- create a reusable browser action DSL
- later allow generated scripts to emit action plans, not only simple fetch logic
- treat browser-assisted capture as an intelligent workflow, not just a renderer transport

### 5.4 ScrapeGraphAI

- Repo: <https://github.com/ScrapeGraphAI/Scrapegraph-ai>
- Stars: ~23.3k
- Stack: Python + graph-oriented LLM pipelines
- Positioning: “You only scrape once” graph-based LLM scraping

#### What stands out

- graph pipelines for multi-step extraction
- prompt-driven structured output
- multi-LLM provider support including local models
- strong integration ecosystem

#### Borrowable ideas

- represent specialization as a pipeline graph, not one giant generation step
- split “analyze site”, “infer schema”, “generate code”, “evaluate candidate” into distinct stages
- keep provider abstraction open even if OpenAI GPT is the first real provider

### 5.5 LLM Scraper

- Repo: <https://github.com/mishushakov/llm-scraper>
- Stars: ~6.2k
- Stack: TypeScript + schema-first extraction
- Positioning: webpage → structured data defined by schema

#### What stands out

- schema-first design
- developer experience around validation / typed output
- code generation to reduce repeated LLM costs

#### Borrowable ideas

- make WebArchiver generation schema-aware
- tie acceptance scoring to schema fill rate and sample quality
- move from free-form generation to contract-driven generation

### 5.6 Jina Reader

- Repo: <https://github.com/jina-ai/reader>
- Stars: ~10.5k
- Stack: TypeScript
- Positioning: URL → LLM-friendly markdown or search result content

#### What stands out

- clean, minimal interface
- good markdown extraction and readability-style normalization
- simple bridge between live web content and LLM input

#### Borrowable ideas

- add a lightweight “page normalize to markdown/text” layer
- distinguish archival raw evidence from LLM-ready derived content

---

## 6. Category B — Web Archiving / Replay Systems

### 6.1 ArchiveBox

- Repo: <https://github.com/ArchiveBox/ArchiveBox>
- Stars: ~27.2k
- Stack: Python
- Positioning: self-hosted web archiving system / personal Wayback alternative

#### What stands out

- multi-format archival strategy:
  - original HTML
  - screenshots
  - PDF
  - article text
  - WARC
  - media
  - git clone for repos
- modular extractor ecosystem
- durable plain-files orientation
- treats archival evidence and derived outputs as coexisting artifacts

#### Borrowable ideas

- preserve raw evidence and derived outputs side-by-side
- add export-friendly archive packaging
- think of extraction as a pluggable layer on top of raw capture

### 6.2 Heritrix 3

- Repo: <https://github.com/internetarchive/heritrix3>
- Stars: ~3.2k
- Stack: Java
- Positioning: archival crawler from the Internet Archive ecosystem

#### What stands out

- highly mature crawl-job model
- strong operator controls and policy model
- web-scale focus and long-standing crawl governance

#### Borrowable ideas

- separate crawl job policy from site-specific logic
- strengthen operator-visible job templates and controls
- make scheduling/politeness policy objects more explicit

### 6.3 Browsertrix Crawler

- Repo: <https://github.com/webrecorder/browsertrix-crawler>
- Stars: ~1.0k
- Stack: browser-based archival crawler
- Positioning: high-fidelity JS-era archiving with WARC/WACZ orientation

#### What stands out

- browser-native capture as a first-class path
- WARC / WACZ support
- parallel workers and archival replay ecosystem fit

#### Borrowable ideas

- raise browser capture from “fallback transport” to “primary capture mode” where needed
- add replay QA and export paths
- think in terms of browser capture products, not just internal implementation detail

### 6.4 pywb

- Repo: <https://github.com/webrecorder/pywb>
- Stars: ~1.6k
- Positioning: replay engine / Wayback-like playback toolkit

#### Borrowable ideas

- durable replay is its own subsystem
- if replay quality becomes a priority later, do not build it ad hoc inside script renderers

### 6.5 Brozzler

- Repo: <https://github.com/internetarchive/brozzler>
- Stars: ~793
- Positioning: distributed browser-based archival crawler

#### Borrowable ideas

- clean separation between browser automation and archival write path
- media-aware capture flows
- crawl-state-centered dashboarding

---

## 7. Category C — Crawl Engines / Search-Style Systems

### 7.1 Scrapy

- Repo: <https://github.com/scrapy/scrapy>
- Stars: ~61.3k
- Stack: Python
- Positioning: mature Python crawling framework

#### What stands out

- clear architecture:
  - engine
  - scheduler
  - downloader
  - spider
  - pipeline
  - middleware
- pause/resume jobs
- duplicate filtering
- AutoThrottle
- huge ecosystem

#### Borrowable ideas

- add middleware hooks around request scheduling and response processing
- add pause/resume semantics for crawl jobs
- adopt adaptive throttling rather than only simple cooldown

### 7.2 Crawlee

- Repo: <https://github.com/apify/crawlee>
- Stars: ~22.7k
- Stack: TypeScript / Python ecosystem around Apify
- Positioning: modern crawl automation library

#### What stands out

- unified interface across HTTP + browser crawlers
- request queue management and autoscaling mindset
- strong operational pragmatism

#### Borrowable ideas

- unify transport interfaces more cleanly
- improve concurrency model and worker scaling path
- push toward explicit queue abstractions with operational knobs

### 7.3 Apache Nutch

- Repo: <https://github.com/apache/nutch>
- Stars: ~3.1k
- Stack: Java + indexing ecosystem
- Positioning: search-engine-style crawler with plugin architecture

#### What stands out

- richer crawl lifecycle and state model
- deduplication / signatures / crawl DB concepts
- indexing integration mindset

#### Borrowable ideas

- evolve `crawl_frontier` into a richer URL-state subsystem
- add content signatures and recrawl policy
- think of crawl → parse → index as separate stages

### 7.4 Apache StormCrawler

- Repo: <https://github.com/apache/stormcrawler>
- Stars: ~974
- Stack: streaming crawl topology
- Positioning: low-latency scalable crawl toolkit

#### Borrowable ideas

- split scheduling, fetching, parsing, indexing, and state updates into separately observable stages
- emit event streams / structured execution traces around crawl state

### 7.5 Katana

- Repo: <https://github.com/projectdiscovery/katana>
- Stars: ~16.5k
- Stack: Go
- Positioning: fast crawler / spidering framework

#### Borrowable ideas

- fast discovery pass before deeper capture
- useful for thinking about a future lightweight “map” mode in WebArchiver

### 7.6 Colly

- Repo: <https://github.com/gocolly/colly>
- Stars: ~25.2k
- Stack: Go
- Positioning: elegant high-performance crawler framework

#### Borrowable ideas

- keep core extension points small and composable
- optimize the light-fetch discovery path separately from browser-heavy capture

---

## 8. Best Ideas by Capability Area

| Capability | Strong reference projects | What WebArchiver should borrow |
|---|---|---|
| LLM-ready outputs | Firecrawl, Crawl4AI, Jina Reader | clean markdown/text artifacts separate from raw evidence |
| Schema-based extraction | LLM Scraper, ScrapeGraphAI | typed extraction contracts and acceptance scoring |
| Browser actions | Browser-Use, Firecrawl, Browsertrix | explicit action DSL for click/scroll/login/paginate |
| Archival evidence | ArchiveBox, Browsertrix, Heritrix | raw evidence + derived outputs, exportable archive formats |
| Replay / playback | pywb, ReplayWeb.page ecosystem | if replay is expanded later, build it as a real subsystem |
| Frontier / scheduling | Scrapy, Nutch, StormCrawler, Crawl4AI | richer URL state, adaptive throttling, multi-stage crawl strategy |
| Worker scaling | Crawlee, StormCrawler, Browsertrix | separate worker execution and observable stages |
| Governance / rollout | WebArchiver already has a good idea here | strengthen with real sandboxes and trial scoring |

---

## 9. Comparative Assessment: What WebArchiver Already Does Better Than Many Peers

WebArchiver is ahead of many projects in these specific dimensions:

### 9.1 Governance mindset for generated code

Most LLM scraping projects optimize for convenience.
WebArchiver already thinks in terms of:

- trial runs
- review
- validation
- gating
- auditability

That is excellent and worth preserving.

### 9.2 Unifying crawl + archive + specialization

Many projects are strongest in only one slice:

- archive only
- crawl only
- extraction only
- agentic browser only

WebArchiver’s architecture tries to unify all of them in one system.
That is strategically stronger if executed well.

### 9.3 Workspace and permission model

A lot of open-source crawler tools are single-operator tools.
WebArchiver’s multi-user direction is closer to a real platform.

---

## 10. Highest-Priority Improvement Areas

This section reflects the chosen direction for this repository:

- **AI script generation and frontier/scheduling should move in parallel**
- **OpenAI GPT** should be the first real LLM provider

### P0-A. Replace placeholder AI generation with a real staged specialization pipeline

#### Current problem

The current AI path is not really AI-driven yet.

#### Target architecture

Split specialization into these stages:

1. **Domain profiling**
   - inspect representative pages
   - detect templates, repeated blocks, navigation, pagination, content zones, form patterns
2. **Page-type inference**
   - article / thread / listing / profile / archive / tag / search / login wall / media page
3. **Schema inference**
   - suggest structured output contracts per page type
4. **Traversal policy inference**
   - which links to prioritize / skip / defer
5. **Script generation**
   - emit code using stable internal contracts
6. **Trial execution**
   - run against benchmark URLs in worker sandbox
7. **Acceptance scoring**
   - capture success
   - schema fill rate
   - discovery quality
   - render quality
   - duplication rate
8. **Review + rollout**
   - only then allow activation

#### Immediate implementation direction

- replace the current stub provider with an OpenAI GPT-backed provider
- keep the provider interface abstract so more providers can be added later
- store:
  - prompts
  - model name
  - model version
  - sampled inputs
  - generated outputs
  - evaluation outputs
  - reviewer decisions

#### Concrete repository targets

- refactor `src/webarchiver/ai/base.py`
- replace `src/webarchiver/ai/providers/claude.py` with a real provider abstraction and OpenAI implementation
- expand `src/webarchiver/generated_workflow.py`
- expand `src/webarchiver/script_generation.py`
- add persistence for generation lineage / evaluations

### P0-B. Rebuild frontier ingestion and dequeue logic

#### Current problem

The frontier exists, but still behaves like a queue with light heuristics.

#### Target architecture

Introduce a richer URL-state model containing:

- canonical URL
- discovery metadata
- depth
- duplicate merge state
- link score breakdown
- fetch history
- content signature
- change frequency estimate
- next recrawl policy
- crawl-cost estimate
- host pacing state

#### Immediate implementation direction

- apply scoring at ingest time, not only as an unused helper
- integrate `scoring/link_scorer.py` into baseline discovery
- propagate real depth from source item
- deduplicate frontier items idempotently
- add scope rules and trap detection before enqueue
- improve host pacing toward adaptive throttling

#### Concrete repository targets

- `src/webarchiver/frontier_runner.py`
- `scripts/system/baseline_script_base.py`
- `src/webarchiver/scoring/link_scorer.py`
- `src/webarchiver/scoring/link_features.py`
- `src/webarchiver/domain_stats.py`
- DB model / migration updates around frontier metadata

### P0-C. Shared foundational work needed by both tracks

#### 1. Workerized execution boundary

Generated scripts should move out of direct in-process execution.

Needed:

- worker process model
- timeouts
- memory limits
- structured logs
- cancellation
- isolated execution context

#### 2. Path and config cleanup

Move all hard-coded repository paths into settings.

Needed:

- configurable script roots
- configurable generated-script directory
- configurable router artifact path
- configurable local artifact root

#### 3. Routing source of truth

Move toward:

- DB-backed route registration as the source of truth
- generated `scripts/router.py` as an export/debug artifact

not the other way around.

---

## 11. Secondary Improvement Areas (P1)

### 11.1 Search and indexing

Move from recent-capture scan to real search.

Recommended steps:

- derive normalized text / markdown from captures
- store searchable text artifacts
- add full-text index
- add structured filters:
  - workspace
  - apex domain
  - page type
  - capture time
  - script id
  - status
- later add entity / relationship indexing

### 11.2 Browser action DSL

Add a declarative action model usable by humans and generated scripts:

- wait
- click
- type
- scroll
- expand
- paginate
- select frame
- save cookie/profile state
- export session state

### 11.3 Discovery as a first-class API

Add separate discovery surfaces such as:

- sitemap import
- fast URL mapping
- domain graph preview
- frontier simulation
- discovery-only dry run

### 11.4 Archive-grade export / replay

Not the first priority now, but worth staging later:

- WARC / WACZ export
- replay-oriented transforms
- embedded asset resolution
- replay QA

---

## 12. Recommended Parallel Roadmap

## Phase 1 — Make the current architecture honest

### Track A — AI specialization

- replace stub AI provider with OpenAI GPT integration
- create domain profiling and evaluation artifacts
- add representative benchmark URL trials
- record generation lineage

### Track B — Frontier/scheduling

- integrate link scoring into enqueue path
- add canonicalization + dedupe + depth propagation
- add basic trap filtering
- add adaptive per-domain pacing

### Shared

- remove hard-coded paths
- add worker execution boundary
- move routing toward DB source of truth

## Phase 2 — Make specialization trustworthy

### Track A

- schema inference
- page-type classification
- acceptance scoring and regression tests
- generated-script comparison views and reviewer UX

### Track B

- multi-stage crawl modes:
  - map/discovery pass
  - selective fetch pass
  - extraction pass
  - recrawl pass
- host budgets and domain policies

## Phase 3 — Make the product search-grade and archive-grade

- full-text indexing
- markdown/text search
- structured search over extracted records
- exportable archive bundles
- replay subsystem improvements

---

## 13. Concrete File-Level Recommendations

### 13.1 AI and generation

- `src/webarchiver/ai/base.py`
  - expand from simple protocol to staged provider contracts
- `src/webarchiver/ai/providers/claude.py`
  - replace with real OpenAI provider implementation and possibly rename provider module structure
- `src/webarchiver/generated_workflow.py`
  - split into analyze → generate → evaluate → register
- `src/webarchiver/script_generation.py`
  - remove hard-coded paths, make output configurable, attach metadata lineage

### 13.2 Frontier and discovery

- `scripts/system/baseline_script_base.py`
  - integrate canonicalization, scoring, scope rules, and depth propagation during discovery
- `src/webarchiver/frontier_runner.py`
  - richer selection logic and adaptive pacing
- `src/webarchiver/scoring/link_scorer.py`
  - make it an active dependency of frontier ingest, not a disconnected helper
- `src/webarchiver/domain_stats.py`
  - evolve to real host pacing / budget state

### 13.3 Storage and portability

- `src/webarchiver/storage/factory.py`
  - remove hard-coded local root
- `src/webarchiver/service.py`
  - remove seed script absolute paths from bootstrap logic
- `src/webarchiver/router_admin.py`
  - move away from hard-coded router path assumptions

### 13.4 Search and derived artifacts

- `src/webarchiver/search/service.py`
  - replace recent-capture scan with indexed search service
- `src/webarchiver/search/indexing.py`
  - add derived text / markdown indexing pipeline
- `src/webarchiver/parsing/`
  - support better readable-text extraction for searchable artifacts

---

## 14. Final Assessment

WebArchiver does **not** need a product-direction reset.

It already has the outline of a compelling system:

- archive evidence
- script specialization
- iterative crawl frontier
- human-reviewed generated behavior

The best next move is to deepen the two most strategic subsystems in parallel:

1. **real AI specialization with OpenAI GPT**
2. **real frontier modeling and scheduling**

If those two subsystems become strong, WebArchiver can become genuinely distinctive instead of being only “another crawler” or only “another LLM scraper”.

---

## 15. Source Repositories Referenced

### LLM / AI crawler projects
- Firecrawl — <https://github.com/firecrawl/firecrawl>
- Crawl4AI — <https://github.com/unclecode/crawl4ai>
- Browser-Use — <https://github.com/browser-use/browser-use>
- ScrapeGraphAI — <https://github.com/ScrapeGraphAI/Scrapegraph-ai>
- LLM Scraper — <https://github.com/mishushakov/llm-scraper>
- Jina Reader — <https://github.com/jina-ai/reader>

### Archiving / replay
- ArchiveBox — <https://github.com/ArchiveBox/ArchiveBox>
- Heritrix3 — <https://github.com/internetarchive/heritrix3>
- Browsertrix Crawler — <https://github.com/webrecorder/browsertrix-crawler>
- pywb — <https://github.com/webrecorder/pywb>
- Brozzler — <https://github.com/internetarchive/brozzler>

### Crawl engines / indexing
- Scrapy — <https://github.com/scrapy/scrapy>
- Crawlee — <https://github.com/apify/crawlee>
- Apache Nutch — <https://github.com/apache/nutch>
- Apache StormCrawler — <https://github.com/apache/stormcrawler>
- Katana — <https://github.com/projectdiscovery/katana>
- Colly — <https://github.com/gocolly/colly>

### Related adjacent tools
- GPT Crawler — <https://github.com/BuilderIO/gpt-crawler>
- GPT Researcher — <https://github.com/assafelovic/gpt-researcher>
- STORM — <https://github.com/stanford-oval/storm>
- MarkItDown — <https://github.com/microsoft/markitdown>
- Mozilla Readability — <https://github.com/mozilla/readability>
- ReplayWeb.page — <https://github.com/webrecorder/replayweb.page>
