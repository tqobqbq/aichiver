# WebArchiver Competitive Benchmark and Improvement Roadmap

> Date: 2026-04-15
>
> Baseline: WebArchiver documentation is the source of truth for this analysis; unfinished code is reference material only.
>
> Priority rule: when a mature commercial or big-company product exposes enough public architecture and workflow detail to study seriously, cover it before open-source comparators in that capability line.

## Executive Summary

- WebArchiver’s target shape is a composite platform: archival evidence preservation, iterative frontier crawling, and AI-assisted site specialization.
- The codebase shows partial implementations of that direction, but the benchmark should judge the target architecture primarily against external best-in-class systems.
- The highest-leverage architectural question is whether AI-generated specialization should remain direct Python generation or evolve toward rules, DSLs, or intermediate representations with stronger validation and trust boundaries.

## 1. Research Goal and Baseline

- Analyze WebArchiver against its documented target architecture rather than the current incomplete implementation snapshot.
- Benchmark external systems across three capability lines: archiving/replay, frontier/scheduling, and AI generation / rules / DSL / compiler systems.
- Extract reusable mechanisms instead of treating any one external system as a template to copy wholesale.
- Favor mature commercial or big-company products when public material is concrete enough; otherwise say coverage is partial and rely on open-source systems for architecture depth.

## 2. WebArchiver Target Architecture Summary

- Script-driven archival crawler with a thin control plane and site-specialized execution logic.
- PostgreSQL plus artifact storage as the core persistence model.
- `urls` table carries scheduling state directly (no separate frontier table in current implementation).
- `render_view(capture_id)` as the render surface.
- AI-assisted generation of site-specific logic with trial, review, and progressive trust.
- Current code is evidence of direction, not a ceiling on future design.

## 3. Prioritized Comparison Matrix

The matrix keeps only systems whose public material exposes concrete operator boundaries, workflow details, or architecture that WebArchiver can compare directly. Google Search papers and Bing webmaster guidance remain useful background on crawl-budget thinking, but they stay out of the core matrix because they explain policy ideas better than runnable system design.

| Capability Line | System | Type | Public Detail | Priority | Why It Matters |
| --- | --- | --- | --- | --- | --- |
| A | Wayback Machine + Heritrix | Mixed | High | High | Wayback Machine and Heritrix expose mature crawl-job policy, archival evidence boundaries, replay surface, and operator controls |
| A | Browsertrix Cloud | Mixed | High | High | browsertrix-crawler shows browser-native capture with WARC/WACZ, crawl scope, dedupe, browser profiles, and QA hooks |
| A | ArchiveBox | Open source | High | Medium | Multi-artifact evidence model keeps HTML, screenshots, PDFs, media, and WARC side by side in operator-friendly outputs |
| B | Apify | Mixed | High | High | Crawlee Request Queue, AutoscaledPool, and actor run lifecycle map well to platformized frontier control |
| B | Scrapy | Open source | High | High | Clear execution engine, scheduler, downloader, spider, and item-pipeline boundaries for queue and fetch architecture |
| B | Apache Nutch | Open source | High | Medium | CrawlDb, injector/fetch/update/dedup lifecycle, and richer URL-state handling than a thin frontier table |
| B | Apache StormCrawler | Open source | Medium | Medium | Streaming crawl topology highlights separable fetch, parsing, and status-update stages for continuous crawling |
| C | Firecrawl | Mixed | High | High | Clean split between map, crawl, extract, and interact with job IDs, polling or webhooks, and session-aware browser actions |
| C | Crawl4AI | Open source | High | High | Strong split between deep-crawl strategy, filters and scorers, extraction strategy, and session management |
| C | Diffbot | Commercial | Medium | Medium | Mature automatic extraction product with explicit extract, bulk crawl, and knowledge-graph workflows, even if internals stay partly opaque |
| C | Airbyte | Mixed | High | Medium | Declarative connector manifests show how spec, validation, and controlled execution can stay diffable and reviewable |
| C | Zyte API | Commercial | Medium | Medium | Managed extraction categories plus browser actions, sessions, and rendered HTML show useful operator boundaries without exposing deep internals |

## 4. Capability Line A — Archiving / Snapshot / Replay

This capability line matters because WebArchiver does not want a generic archive viewer; it wants `render_view(capture_id)` to remain the render surface for stored captures. The comparison below therefore asks the same four architecture questions of every external system: is the archival truth raw bytes, WARC records, browser capture bundles, or a mixed evidence set; how is evidence separated from user-facing replay; what maps cleanly onto WebArchiver’s artifact model; and what would conflict with a script-driven render surface.

### 4.1 Mature product or ecosystem references

**Internet Archive capture stack (Heritrix capture; Wayback/pywb-style replay).**
- **Archival truth.** Heritrix writes WARC files, crawl logs, and job metadata as the durable record, with CDX-style indexes later used to address those records. The authoritative object is indexed evidence, not a rendered page snapshot.
- **Evidence vs replay.** The stack keeps capture and access deliberately separate. Heritrix handles scope rules, politeness, retry policy, and checkpoint/recovery; Wayback-family replay resolves a URL/time lookup into a WARC record and rewrites it for browser use.
- **Maps to WebArchiver.** This is the strongest external precedent for letting immutable artifacts stay canonical while `render_view(capture_id)` remains a deterministic derivation over stored evidence.
- **Conflicts with script-driven render.** The lookup model is built around generic URL/time replay and broad rewriting, which fits public GET traffic better than capture-specific POST or authenticated flows whose meaningful identity is `capture_id`.

**Webrecorder browser preservation stack (Browsertrix Cloud capture; ReplayWeb.page replay).**
- **Archival truth.** Browsertrix Cloud treats an archived item, usually one or more WACZ files containing WARC, CDXJ, page manifests, and contextual metadata, as the portable preservation object. QA outputs can also be stored as additional WACZs, but they remain secondary to the captured bundle.
- **Evidence vs replay.** Capture packaging and replay are still split. Browsertrix manages crawl execution and post-crawl analysis, while ReplayWeb.page is the user-facing replay layer; crawl-vs-replay checks compare screenshots, text, and resource profiles after capture.
- **Maps to WebArchiver.** Browser profiles, dependency-aware export, page manifests, and replay QA are highly relevant for browser-heavy captures where WebArchiver needs more than raw network evidence.
- **Conflicts with script-driven render.** The ecosystem assumes a bundle-oriented runtime that resolves WACZ dependencies for replay. WebArchiver can borrow the packaging and QA ideas, but letting a generic WACZ runtime replace the script-owned render contract would flatten away capture-specific logic.

### 4.2 Open-source architecture references

**ArchiveBox.**
- **Archival truth.** ArchiveBox preserves a mixed evidence set: standard HTML, single-file HTML, screenshot PNG, PDF, TXT, JSON, WARC, and SQLite stored in ordinary files and folders.
- **Evidence vs replay.** It exposes the archive through several operator-facing surfaces — CLI, web UI, Python API, filesystem access, and static HTML export — without insisting that one replay runtime is canonical.
- **Maps to WebArchiver.** The useful lesson is evidence pluralism: keep multiple preservation forms side by side when they answer different operational questions.
- **Conflicts with script-driven render.** WebArchiver needs a sharper distinction between canonical evidence, structured derivatives, and convenience exports than ArchiveBox typically enforces across its many output surfaces.

**browsertrix-crawler.**
- **Archival truth.** Each crawl collection contains `archive/` WARC files, `warc-cdx/` indexes, `pages/` JSONL manifests, logs, optional saved-state YAML, and sometimes a generated WACZ. Revisit records and dependency metadata make deduped evidence explicit.
- **Evidence vs replay.** The captured collection stays authoritative, while QA mode replays that collection and stores comparison outputs such as screenshot similarity, text similarity, and resource-count comparisons as additional WARC resources and `pageinfo` data.
- **Maps to WebArchiver.** This is the clearest open-source template for adding page manifests, dependency tracking, replay-quality measurements, saved browser profiles, and behavior scripts to an artifact-native system.
- **Conflicts with script-driven render.** Its replay assumptions remain generic and collection-based, so the model does not naturally express a final render surface that is owned by one capture-specific script.

**Heritrix 3.**
- **Archival truth.** Heritrix treats WARC output, crawl state, and checkpointed job metadata as the archival record, with fidelity tradeoffs surfaced as explicit policy choices.
- **Evidence vs replay.** It is a capture and crawl-control engine rather than a replay system. Operators create jobs, edit `crawler-beans.cxml`, validate builds, launch crawls, rotate writers, and recover frontiers, while replay is delegated elsewhere.
- **Maps to WebArchiver.** The main value is operational architecture: explicit job boundaries, immutable evidence writing, digest-aware revisits, and checkpointed recovery belong in WebArchiver’s evidence layer even if its replay surface stays custom.
- **Conflicts with script-driven render.** Heritrix says little about user-facing render behavior beyond enforcing separation, so it informs capture control far more than it informs a capture-specific replay experience.

**Brozzler + warcprox.**
- **Archival truth.** Brozzler drives a real browser while warcprox writes normalized WARC output and related crawl statistics; crawl state lives separately in RethinkDB. The browser session is instrumental, not the durable archival object.
- **Evidence vs replay.** Browser execution, archive writing, deduplication, and later playback are distinct stages. Brozzler handles interaction-heavy capture, warcprox handles postfetch processing, and pywb/OpenWayback-style tools typically replay later.
- **Maps to WebArchiver.** This is a useful reference if WebArchiver scripts eventually emit browser-assisted artifacts or WARC exports while keeping render logic outside the capture writer.
- **Conflicts with script-driven render.** warcprox-style playback reconstructs generic resource history from WARC, whereas WebArchiver may need some captures rendered as scripted composites assembled from GET, POST, DOM, screenshot, or side-table artifacts.

### 4.3 Papers and methods

**WARC 1.1 standard.**
- **Archival truth.** WARC request, response, metadata, and resource records form the core evidence model for preserved web transactions.
- **Evidence vs replay.** Replay is a method over stored evidence rather than the evidence itself; the standard defines durable records, not the access layer.
- **Maps to WebArchiver.** This strongly supports keeping raw artifacts and capture metadata authoritative underneath `render_view(capture_id)`.
- **Conflicts with script-driven render.** The record model is transaction-centric, which is weaker for captures whose real identity is a capture-specific workflow or script context.

**IIPC web archive formats primer.**
- **Archival truth.** The primer usefully explains how CDX-style indexes make archived records addressable and how common archive formats fit together operationally.
- **Evidence vs replay.** It clarifies the lookup path from URL/time access patterns to stored records and then to replay-oriented rewriting.
- **Maps to WebArchiver.** This is a practical reference for separating authoritative stored evidence from the indexing and access conventions layered above it.
- **Conflicts with script-driven render.** The default retrieval identity remains URL plus capture time, which is weaker for captures whose real identity is a capture-specific workflow or script context.

**WACZ specification.**
- **Archival truth.** WACZ packages WARC files, CDXJ indexes, `pages.jsonl`, and contextual metadata into a portable bundle that replay tools can address with byte-range reads.
- **Evidence vs replay.** It is primarily an interoperability and packaging layer above evidence, not a replacement for the underlying capture method.
- **Maps to WebArchiver.** WACZ is the clearest external model for adding export-grade archival bundles above an internal artifact store.
- **Conflicts with script-driven render.** Using WACZ as the internal source of truth would be awkward for script-owned renders, non-HTML captures, and flows where `capture_id` matters more than URL/time identity.

**IIPC proposal on recording rendered targets.**
- **Archival truth.** Rendered DOM, screenshots, and clickable maps are modeled as derivatives attached to a captured page load.
- **Evidence vs replay.** Those outputs document what the browser saw and can support QA, but they sit beside raw network capture rather than substituting for it.
- **Maps to WebArchiver.** This is a strong argument for storing screenshot, DOM, or page-map outputs as explicit derivative artifacts that `render_view(capture_id)` may consult.
- **Conflicts with script-driven render.** The main hazard is promoting rendered derivatives into primary evidence, which would make future replay regeneration depend on one frozen presentation layer.

**IIPC proposal on arbitrary duplicate records.**
- **Archival truth.** Duplicate records become safer when they explicitly reference the original target URI and capture date rather than existing as opaque hash matches.
- **Evidence vs replay.** Deduplication links one evidence object to another; it does not replace the underlying captured record or define the replay surface.
- **Maps to WebArchiver.** This suggests modeling dedupe as explicit references between evidence objects with preserved provenance.
- **Conflicts with script-driven render.** The approach needs more metadata discipline than simple hash reuse, otherwise dedupe bookkeeping can leak into the script-render contract.

**browsertrix-crawler replay QA and dedupe method.**
- **Archival truth.** Replay-QA outputs remain separate evidence about fidelity, while dedupe and page-level crawl metadata stay attached to the preserved crawl outputs rather than replacing them.
- **Evidence vs replay.** Browser-based QA compares crawl-time screenshots, text, and resource profiles against replay instead of against the live web.
- **Maps to WebArchiver.** This suggests WebArchiver should keep a three-way split explicit: immutable evidence, dedupe references between evidence objects, and fidelity assessment of the render surface.
- **Conflicts with script-driven render.** If not isolated carefully, replay QA assumptions can leak generic replay expectations into a script-owned render contract.

### 4.4 Borrowable mechanisms for WebArchiver

- Keep raw artifacts and capture metadata as archival truth, and treat `render_view(capture_id)` as a deterministic derived surface. Wayback, pywb, Browsertrix, and warcprox all work best when replay can be regenerated from preserved evidence instead of becoming the only copy of that evidence.
- Add a portable archival bundle layer above the current artifact model instead of replacing it. WARC is the strongest interchange format for raw transaction evidence; WACZ is the strongest packaging format for browser-friendly replay and exchange. WebArchiver can stay artifact-native internally while exporting WARC/WACZ when operators need interoperability.
- Introduce page-level manifests and indexes alongside raw artifacts. browsertrix-crawler’s `pages.jsonl`, CDXJ, and dependency tracking show how replay and QA can locate evidence without forcing the renderer to rediscover structure from scratch every time.
- Borrow replay-quality methods without copying a generic replay stack wholesale. Screenshot, extracted-text, and resource-count comparisons are directly useful for testing `render_view(capture_id)`, but ReplayWeb.page-style generic rewriting should remain optional infrastructure, not the defining WebArchiver interface.
- Model deduplication as explicit references, not just hash reuse. warcprox and the IIPC duplicate-record proposal show that dedupe becomes operationally safer when duplicate captures retain a clear pointer to the original evidence object, its URI, and its capture time.
- Add browser-session and profile concepts where they improve fidelity. Browsertrix’s saved browser profiles and Brozzler’s real-browser capture model show how authenticated or interaction-heavy sites can still produce durable evidence, but those session artifacts must stay clearly separated from the replay and UI layers.
- Avoid collapsing all renders into one generic Wayback abstraction. External replay systems generally assume URL/time as the lookup key. WebArchiver’s long-term advantage is that a script can render from stored GET, POST, DOM, screenshot, or structured side-table artifacts for one `capture_id`, even when the best user-facing view is not a literal browser replay.

## 5. Capability Line B — Iterative Crawling / Frontier / Scheduling

This capability line matters because WebArchiver's crawl quality depends less on raw fetch throughput than on where it stores URL identity, where it stores schedulable queue entries, and where it stores per-job execution state. The docs already define `crawl_frontier` as the queue surface and keep host cooldown on domain state, while the current reference path still lets scripts insert frontier rows directly and lets `FrontierRunner` both select and execute work. The comparison below therefore asks the same four questions repeatedly: what state lives on URL identity versus queue entry versus crawl job; where scheduler, fetcher, parser, and state updates separate; what counts as host budget, cooldown, politeness, or crawl cost; and which mechanisms belong in platform infrastructure rather than per-site scripts.

### 5.1 Mature product or public-system references

**Primary architecture anchor — Apify platform (Request Queue, Crawlee, AutoscaledPool, Actor runs).**
- **State model.** Apify separates queue identity from run lifecycle more cleanly than WebArchiver currently does. A Request Queue item is a schedulable request object with URL, method, custom data, and a dedup key (`uniqueKey`); an Actor run is a separate execution boundary with input, environment, timeout, and default storages; named queues can outlive individual runs and be reused for incremental crawls.
- **Scheduler and execution boundaries.** Request Queue handles enqueue, claim, lock expiry, mark-handled, and reclaim semantics. Crawlee's `RequestQueue.fetchNextRequest()`, `markRequestHandled()`, and `reclaimRequest()` form the queue contract, while `AutoscaledPool` separately controls machine concurrency using CPU, memory, and event-loop signals. The Actor runtime separately owns job startup, timeout, migration, and state persistence.
- **Equivalent budget and cost controls.** Apify does not force host politeness into the queue row itself. Queue order, lock state, and system concurrency are different surfaces. That is the main lesson for WebArchiver: host budget and cooldown should not be implicit side effects of `crawl_frontier` ordering alone, and machine-capacity scaling should not live in the same place as URL eligibility.
- **Maps to WebArchiver.** `urls` is the natural URL-identity layer, a `crawl_frontier` row should be the queue-entry layer, and `crawl_job_id` should become the real job boundary. Today one frontier row carries source capture, priority, render hint, retry time, and status, while the job boundary is weak; Apify argues for explicit run state, queue leases, and reusable queues across runs.

**Secondary public search-engine context — Google Search and Bing material.**
- **Why this evidence is secondary.** Public Google and Bing material mostly explains crawl capacity, demand, and operator-facing crawl-rate behavior; it does not publish a frontier schema, lease model, or retry state machine comparable to Apify or the open-source crawler implementations below.
- **Role in this comparison.** Use these systems as scale-context only: they confirm that host load and revisit demand are scheduler-policy concerns above any single URL fetch, but their public descriptions are too abstract and operator-facing to dictate queue-row, lease, or job-state design.
- **Maps to WebArchiver.** Treat Google and Bing as evidence that host-budget and recrawl policy belong in shared platform infrastructure, then let Apify and the open-source systems drive the concrete split between URL identity, queue entry, and crawl-job state.

### 5.2 Open-source architecture references

**Scrapy.**
- **Frontier or URL-state model.** Scrapy centers scheduling around `Request` objects and a scheduler queue, while duplicate filtering and request fingerprinting track what has already been seen. With `JOBDIR`, the scheduler queue, duplicate filter state, and spider state persist for a single crawl job. That means queue entry and seen-state are explicit, but they are still cleaner than WebArchiver's current single thin frontier row.
- **Scheduling and execution boundaries.** Scrapy's execution engine gets initial requests from the spider, schedules them in the scheduler, sends them through downloader middlewares to the downloader, returns responses through middlewares to the spider, and then passes extracted items to the item pipeline. This is a crisp separation between scheduler, fetcher, parser, and persistence or update logic.
- **Politeness, throttling, and fairness.** AutoThrottle manages per-download-slot pacing based on observed latency and a target concurrency, and download slots are usually domain-based. The important architectural point is that host pacing sits beside the scheduler rather than inside spider logic.
- **Retry and recrawl handling.** Retry and prioritization occur through queue and middleware behavior, while pause and resume is a job-level feature through `JOBDIR`. That makes failure recovery a scheduler or runtime concern, not a spider-local queue mutation.
- **Observability and operator controls.** Scrapy exposes statistics, console tooling, persistent job state, and inspectable settings. Operators can reason about queue behavior without reading spider code.
- **Maps to WebArchiver.** WebArchiver's site scripts should look more like Scrapy spiders or parser callbacks: they can discover new URLs and emit hints, but the scheduler should own claim, retry, and fairness rules. `crawl_frontier` should therefore be scheduler-owned state, not the place where per-site logic quietly defines traversal semantics.

**Apache Nutch.**
- **Frontier or URL-state model.** Nutch's strongest idea is the separation between canonical URL state and execution batches. `CrawlDb` stores persistent URL state; `generate` selects eligible URLs into segment batches; `fetch` and `parse` operate on segments; `updatedb` writes results and newly discovered links back into persistent state. That is the clearest public model for deciding what belongs on URL identity versus queue entry versus crawl job.
- **Scheduling and execution boundaries.** The pipeline is explicit: inject seeds, generate segment, fetch segment, parse segment, update state. Each stage has one job, and the merge back into persistent state is a named step rather than an incidental side effect.
- **Politeness, throttling, and fairness.** Nutch expresses revisit and selection policy through persistent scoring and scheduling state more than through an in-memory frontier. Even where transport-level politeness is less visible than in StormCrawler or Scrapy, the architectural point is still strong: revisit eligibility belongs in canonical state, not only in ephemeral queue rows.
- **Retry and recrawl handling.** Recrawl is first-class because the persistent database is updated after each batch and future segments are generated from that state. Deduplication is also explicit, with digest-based duplicate marking before later cleanup.
- **Observability and operator controls.** Crawl directories, CrawlDb contents, and generated segments are inspectable artifacts. Operators can reason about the crawl as persistent state transitions.
- **Maps to WebArchiver.** WebArchiver should borrow this split directly. `urls` should remain the identity layer, but it likely needs a companion persistent URL-state surface for discovery, last fetch result, content signature, revisit score, and suppression flags. `crawl_frontier` can then become the transient queue-entry or claim layer instead of the only place scheduling facts live.

**Apache StormCrawler.**
- **Frontier or URL-state model.** StormCrawler treats canonical URL state as a storage or URLFrontier concern and uses the Storm topology itself for transient execution. The status stream distinguishes `DISCOVERED`, `REDIRECTION`, `FETCH_ERROR`, `ERROR`, and `FETCHED`, which is already a richer state model than WebArchiver's current thin frontier progression.
- **Scheduling and execution boundaries.** A spout or external frontier emits URLs; `FetcherBolt` handles fetching; parser bolts extract outlinks and content; indexer or status-updater bolts write status and compute next-fetch decisions. This is almost a direct answer to WebArchiver's current boundary problem.
- **Politeness, throttling, and fairness.** `FetcherBolt` groups work into per-host, per-domain, or per-IP fetch queues and enforces delays such as `fetcher.server.delay` and `fetcher.server.min.delay`, with configurable threads per queue. Host fairness is therefore a scheduler or fetcher concern with dedicated data structures, not a generic queue sort key.
- **Retry and recrawl handling.** `DefaultScheduler` computes a next fetch date from status, while the status stream distinguishes transient fetch errors from terminal errors. That is a better foundation for retry versus revisit than a single `attempt_count`.
- **Observability and operator controls.** Storm topologies give operators component-level metrics, queue behavior, and tuning surfaces. Scheduler behavior is visible as a first-class runtime system.
- **Maps to WebArchiver.** WebArchiver's `frontier_runner` currently selects a row and immediately calls `ScriptExecutionService.execute_url()`. StormCrawler argues for splitting that into at least four surfaces: a scheduler that decides eligibility and claim, a fetch executor, a parser or discovery stage, and a state updater that computes retry or revisit dates. It also argues for a richer status vocabulary than `QUEUED`, `CLAIMED`, `FETCHED`, and `FAILED`.

**Crawl4AI deep crawling.**
- **Frontier or URL-state model.** Crawl4AI's deep crawl strategies expose their traversal state unusually clearly. BFS, DFS, and best-first strategies carry `max_depth`, `max_pages`, `score_threshold`, filter chains, and scorers, while checkpointed state can include `visited`, `pending`, `depths`, and `pages_crawled`. That is effectively a serializable frontier object rather than a thin queue table.
- **Scheduling and execution boundaries.** The traversal strategy decides ordering, the crawler performs fetches, filters decide eligibility, scorers provide priority, and checkpoint callbacks persist state. This is cleaner than WebArchiver's current path where scripts both discover URLs and implicitly define traversal behavior by how they enqueue.
- **Politeness, throttling, and fairness.** Crawl4AI is stronger on crawl-shape control than on host-budget modeling. Its main contribution is not adaptive politeness per host, but the idea that traversal strategy and queue selection are reusable platform policy surfaces.
- **Retry and recrawl handling.** Built-in `resume_state` and `on_state_change` give it a real checkpoint and recovery story for long-running crawls, even though revisit scheduling is less mature than Nutch or StormCrawler.
- **Observability and operator controls.** Streaming results, score output, saved state, and debug-friendly crawl order make the frontier visible to operators.
- **Maps to WebArchiver.** WebArchiver should treat BFS, DFS, best-first, score thresholds, and branch filters as job-level scheduler policy. Site scripts can contribute relevance hints or extracted signals, but the actual traversal strategy belongs in platform infrastructure above `crawl_frontier`.

### 5.3 Papers and methods

**Mercator-style URL frontier design, as summarized in the Stanford IR book.**
- **What state lives where.** The classic front-queue and back-queue model separates URL priority from host politeness: front queues hold priority ordering, back queues hold per-host issuance order, and a heap tracks the next legal contact time for each host. That is a precise answer to the question WebArchiver must resolve: host cooldown is not the same state as queue priority, and neither is the same as URL identity.
- **Borrowable method.** Priority should depend on more than discovery order; the writeup explicitly ties frequent recrawl to change rate and quality. That implies revisit demand belongs on persistent URL state, while queue entries should store the selected scheduling decision for one attempt.

**Revisit-policy and freshness literature.**
- **What it clarifies.** Classical revisit-policy work from the Stanford and WebDB line frames recrawl as an optimization problem: when budget is limited, frequently changing and important pages deserve a different revisit cadence than stable, low-value, or low-change pages. Even without copying exact formulas, the key lesson is that retry state and recrawl state are different problems.
- **Borrowable method.** WebArchiver should therefore avoid treating `attempt_count` as a universal scheduling signal. One surface should model transient retry behavior after failures, and another should model revisit demand after successful captures.

**Host pacing and crawl-budget policy framing.**
- **What it clarifies.** Public Google crawl-budget material is most useful here as context, not as a frontier blueprint: it clarifies that scheduler policy must combine host-side capacity with URL-side demand, while the older Backrub paper supports keeping dispatch, fetch, storage, and state updates as distinct stages.
- **Borrowable method.** Treat crawl cost as the result of policy evaluation over domain health, recent failures, and URL demand, not as a single retry counter or a script-specific decision. That pushes WebArchiver toward a scheduler policy layer that computes eligibility above the queue row.

**URL signatures and duplicate suppression.**
- **What it clarifies.** Apify `uniqueKey`, Scrapy fingerprints, and Nutch digest-based dedupe all show that URL or content signatures are identity controls, not ad hoc parser behavior. The point is architectural: uniqueness signals belong in shared platform state so duplicate URLs and near-duplicate content can be suppressed before they distort queue depth.
- **Borrowable method.** WebArchiver should maintain normalized URL fingerprints and content-signature feedback in platform infrastructure, then let frontier insertion consult that state before creating a schedulable attempt.

**Trap suppression and low-yield expansion control.**
- **What it clarifies.** Crawl4AI filters and scorers show that branch expansion should be filtered before enqueue, not only after fetch, while frontier-oriented crawler writeups repeatedly warn that unconstrained parameter spaces and repeated path shapes can dominate crawl capacity.
- **Borrowable method.** Query-parameter budgets, repeated path-shape suppression, branch-yield counters, and similar filters should decide whether a discovered URL becomes a queue entry at all. That logic belongs in shared scheduler policy, not inside each site script.

**Adaptive politeness and host-level clocks.**
- **What it clarifies.** Scrapy's download-slot throttling and the Mercator frontier both model politeness as a host-level pacing mechanism adjacent to the frontier, not as an incidental property of queue order. That separation matters because host cooldown and queue priority answer different questions.
- **Borrowable method.** WebArchiver should maintain explicit per-host or per-domain next-contact state, latency history, and error-driven cooldown separately from queue priority and persistent URL revisit demand.

### 5.4 Borrowable mechanisms for WebArchiver

- **Separate URL identity from queue entry from crawl job.** `urls` should remain the durable identity layer; a new persistent URL-state surface should hold fetch history, revisit score, duplicate or trap signatures, and suppression reasons; `crawl_frontier` should become a queue-entry or claim table for one scheduled attempt; and `crawl_job_id` should become a real job boundary with strategy, checkpoint, and operator metadata.
- **Make `crawl_frontier` a scheduler-owned attempt record.** The current documented shape already includes `url_id`, source capture, depth, suggested priority, reason, render hint, status, `next_eligible_at`, and attempts. External systems suggest keeping only attempt-scoped facts there: enqueue reason, selected priority, lease state, scheduled-at time, retry-after time, source reference, and job association. Persistent revisit demand and host policy should move elsewhere.
- **Split scheduler, fetcher, parser, and state updates into explicit boundaries.** A scheduler should claim eligible queue rows; a fetch executor should perform the transport work; script logic should parse, extract, and discover; and a state updater should commit success, failure, retry, dedupe, and revisit decisions. Today the reference path still lets `FrontierRunner` choose and execute work in one step and lets scripts insert discovered frontier rows directly; that is the boundary collapse most external systems avoid.
- **Move host budget and fairness into dedicated platform policy.** `ApexDomain.cooldown_until`, success counts, and failure counts are the beginning of a scheduler policy surface, but they are too thin. WebArchiver needs explicit host or domain budget state: next allowed fetch time, error budget, latency history, active lease count, and possibly robots-derived delays. That surface should determine `next_eligible_at`; per-site scripts should not.
- **Distinguish discovery, eligibility, fetch, retry, revisit, and suppression states.** A richer state machine is needed: discovered, filtered, eligible, leased, fetched, parse-failed, retry-due, revisit-due, exhausted, duplicate-suppressed, trap-suppressed, and so on. StormCrawler's status stream and Nutch's batch pipeline show that one frontier row cannot stand in for every lifecycle stage without losing operator clarity.
- **Add queue leases and recovery checkpoints.** Apify's lock and reclaim model, Scrapy's `JOBDIR`, Nutch segments, and Crawl4AI's `resume_state` all point in the same direction: a frontier system needs resumable job state and lease expiry, not only status flags. WebArchiver should be able to resume a crawl job without guessing which claimed URLs were still safe to retry.
- **Treat traversal strategy as platform infrastructure.** BFS, DFS, best-first, score thresholds, branch filters, and recrawl policies should be configured per job or workspace and applied by the scheduler. Site scripts should contribute hints — link context, extracted scores, or scope cues — but not define the global traversal algorithm by directly shaping frontier inserts.
- **Make URL signatures and trap control first-class platform features.** The seen-set, normalized URL fingerprint, content digest, and branch-yield counters should be common infrastructure. Otherwise each script will reinvent trap detection and duplication rules inconsistently, and `crawl_frontier` will fill with low-value near-duplicates before the platform can react.
- **Expose operator-facing frontier diagnostics.** Mature systems let operators inspect queue depth, job state, host cooldowns, retry backlog, revisit backlog, and filtered or suppressed URLs. WebArchiver should expose the same surfaces so that scheduler behavior is understandable without reading script code or inspecting raw database rows.

## 6. Capability Line C — AI Generation / Rules / DSL / Compiler Systems

This capability line matters because WebArchiver's current reference flow still goes from `ClaudeProvider.profile()` and `generate()` to `generate_script_file()`, registration, optional trials, and human preview of generated Python. The docs already impose trial counts, review metadata, and a DDL gate, but the primary review object is still unrestricted code. The best external references suggest a stronger default: make the model author a typed site description or extraction spec, validate it aggressively, compile it into a restricted runtime plan, and promote trust on the spec rather than on raw code.

This section deliberately separates true rule or DSL or compiler precedents from useful but narrower analogies. Treat the labels literally: **core model** means the authored artifact is already a structured spec, rule set, grammar, or constrained IR; **partial analogy** means the system contributes bounded surfaces, typed outputs, or promotion patterns without really being a user-authored compiler pipeline; **adjacent governance analogy** means the lifecycle and packaging ideas are useful even though execution still centers arbitrary code. To keep the section scannable, every reference answers the same six questions in the same order:
1. What can the representation describe?
2. How does the system constrain dangerous or unreviewable behavior?
3. Can a human review it comfortably?
4. Is there a clean boundary between spec, validation, planning, and runtime?
5. How does trust or promotion work?
6. How naturally could this attach to WebArchiver’s routing, frontier, artifact, and render model?

### 6.1 Mature product references

These product references are mostly about bounded product surfaces, capability scoping, and lifecycle decomposition. Only Firecrawl gets close to a structured-control model; the rest are intentionally partial analogies rather than direct templates for WebArchiver's default authoring path.

**Diffbot.**
- **Role in this comparison:** Partial analogy — strong typed extraction targets, weak user-authored rules.
- **1. Representation:** Fixed page or entity targets plus Crawlbot job configuration; it is closer to selecting from a vendor ontology than authoring a first-class DSL.
- **2. Constraint model:** Users do not ship arbitrary scraper code; they choose URLs, crawl settings, and extraction products while the extraction internals stay vendor-managed.
- **3. Human review:** Review is comfortable at the output and sample-result level, but not at the rule-logic level because the actual extraction logic is opaque.
- **4. Boundary:** There is a coarse crawl-versus-extract boundary, but validation, planning, and execution internals are mostly hidden.
- **5. Trust or promotion:** Promotion is operational rather than compiler-like: spot-check results, then expand to bulk crawl jobs, with trust mostly delegated to the vendor.
- **6. Fit to WebArchiver:** Good reference for typed post-capture extraction targets and crawl-versus-processing separation; weak reference for inspectable routing, frontier policy, provenance, or render IR.

**Firecrawl.**
- **Role in this comparison:** Near-core product model — the strongest mature product precedent for separating discovery, crawl, scrape, extraction schema, and agent surfaces, but still partly prompt-led.
- **1. Representation:** Distinct request objects for `/map`, `/crawl`, `/scrape`, `formats[].json`, and `/agent` rather than one monolithic prompt surface.
- **2. Constraint model:** Endpoint boundaries, async jobs, schema-bound extraction, and bounded action sequences constrain behavior; the weak point is the natural-language-heavy agent surface.
- **3. Human review:** Map, crawl, scrape, and structured extraction requests are easy to review as JSON; agent prompts are less diffable and less predictable.
- **4. Boundary:** Cleaner than most AI scraping products because mode selection, job execution, and schema-shaped outputs are explicit surfaces.
- **5. Trust or promotion:** Operators can move from lower-risk map or scrape jobs to broader crawl or agent jobs once cost and behavior are understood.
- **6. Fit to WebArchiver:** Strong decomposition model for route classification, frontier expansion, single-capture execution, browser-action preambles, and structured extraction; generic agent mode should remain the exception, not the default.

**Zyte products / Zyte API.**
- **Role in this comparison:** Partial analogy — a good typed capability contract, but not a full rule or compiler system.
- **1. Representation:** Request fields for raw fetches, browser HTML, screenshots, network capture, actions, sessions, and automatic extraction targets such as `product` or `article`.
- **2. Constraint model:** Capabilities are whitelisted request fields rather than arbitrary runtime code, and automatic extraction requires declaring the desired structured target.
- **3. Human review:** The request payload and returned artifacts are inspectable, while the vendor-side extraction internals remain largely unreviewable.
- **4. Boundary:** Browser features, extraction modes, sessions, actions, and returned artifacts sit behind clear request-mode boundaries.
- **5. Trust or promotion:** Promotion happens by capability escalation: start with raw artifacts, then add actions or sessions, then rely on automatic extraction only where the typed output contract is good enough.
- **6. Fit to WebArchiver:** Strong precedent for declarative runtime capability flags and named artifacts; weaker precedent for reviewable site-authored rules or compiler stages.

**Apify Actors platform.**
- **Role in this comparison:** Adjacent governance analogy — strong packaging and promotion model around arbitrary code, not a rule compiler by itself.
- **1. Representation:** Actor metadata, input and output schemas, builds, runs, request queues, datasets, key-value stores, and webhooks.
- **2. Constraint model:** Inputs can be schema-validated and runs are isolated, but the Actor body can still be arbitrary code.
- **3. Human review:** Review is comfortable for the Actor contract and run metadata, with code review still needed separately for Actor internals.
- **4. Boundary:** The platform boundary is clear, while planning and runtime behavior can still collapse into arbitrary code inside the Actor.
- **5. Trust or promotion:** Draft locally, build a version, run it, inspect outputs, then integrate or automate it.
- **6. Fit to WebArchiver:** Strong model for versioned site logic, typed inputs and outputs, run evidence, and event hooks; weak model for default execution because archival trust needs tighter runtime restriction than a general Actor platform.

### 6.2 Open-source and adjacent-system references

These are the closest true rule or DSL precedents in the benchmark set. Airbyte is the clearest end-to-end spec or validation or runtime model; Crawl4AI and Portia or Slybot show how traversal or extraction policy can live as reusable data-bearing objects instead of ad hoc code.

**Airbyte declarative sources and Connector Builder.**
- **Role in this comparison:** Core model — the clearest manifest-first authoring precedent in the set.
- **1. Representation:** Low-code YAML can describe configuration, authentication, streams, requesters, paginators, selectors, partition routers, incremental sync, schema loaders, and async job polling.
- **2. Constraint model:** The manifest is validated against a declarative component schema, and runtime execution is limited to known component implementations rather than arbitrary user code.
- **3. Human review:** Very comfortable: manifests are diffable, component names are stable, and the Builder surfaces the same structure through forms.
- **4. Boundary:** Exceptionally clean because the manifest is the spec, validation happens before execution, and the runtime instantiates known components.
- **5. Trust or promotion:** Builder to validated manifest to publish or run is a concrete promotion path, with configuration checks separated from actual reads.
- **6. Fit to WebArchiver:** Extremely natural model for route families, frontier filters, request plans, extraction selectors, artifact expectations, and render inputs lowered into a restricted runtime.

**Crawl4AI.**
- **Role in this comparison:** Core design model, but only a partial runtime model — strong strategy decomposition, weaker sandboxing because final composition still happens in Python.
- **1. Representation:** Deep-crawl strategies, filter chains, scorers, extraction strategies, browser config, schema-based CSS or XPath extractors, regex extractors, and typed LLM extraction outputs.
- **2. Constraint model:** The strongest constraint is methodological: prefer schema or regex extraction before LLM extraction, keep strategy objects explicit, and avoid burying policy in ad hoc callbacks.
- **3. Human review:** More comfortable than reviewing a generated spider because the salient behavior lives in named strategies, filters, scorers, and schemas; less comfortable than a pure manifest system.
- **4. Boundary:** There is a real split between config, traversal or extraction strategy, and execution, but validation is lighter than Airbyte and Python remains an escape hatch.
- **5. Trust or promotion:** Teams can promote from CSS or XPath schemas to regex patterns to typed LLM extraction only when simpler methods fail, but the workflow is informal rather than compiler-enforced.
- **6. Fit to WebArchiver:** Strong model for reusable traversal and extraction policy objects; WebArchiver should keep the object decomposition and add stronger validation plus a more restricted runtime.

**Portia / Slybot annotated spiders.**
- **Role in this comparison:** Core narrow precedent — extraction intent stored as data rather than as arbitrary code, but centered on page-template extraction.
- **1. Representation:** Items, extractors, spiders, templates, selectors, repeated containers, and annotated extraction fields.
- **2. Constraint model:** Project objects are JSON-schema validated before runtime, and the runtime loads specs and plugins instead of synthesizing fresh arbitrary code per site.
- **3. Human review:** Verbose, but still more comfortable than reviewing generated Python because the review object is extraction intent rather than hidden control flow.
- **4. Boundary:** Clean spec or validation or runtime split, though the representation is narrower and more brittle for modern browser-heavy sites.
- **5. Trust or promotion:** Annotate, validate, test on representative samples, then deploy the spider.
- **6. Fit to WebArchiver:** Strong precedent for storing extraction rules as artifacts and reviewing them against captured samples; weaker precedent for frontier policy or rich browser interaction.

### 6.3 Papers and methods

These methods supply the compiler discipline that the products above often lack. PICARD and Outlines or Jsonformer are direct building blocks for constrained generation; wrapper induction is the historical precedent for compact inspectable extraction logic; LMQL is mostly a planner-layer analogy rather than a capture-runtime model.

**Wrapper induction lineage: WIEN and STALKER.**
- **Role in this comparison:** Core methodological precedent — compact extraction rules over semi-structured documents.
- **1. Representation:** Learned or authored wrappers over landmarks, delimiters, and hierarchical fields for repeated record extraction and page-region extraction.
- **2. Constraint model:** The search space is intentionally narrow, so the learned product is a deterministic wrapper rather than general executable code.
- **3. Human review:** Usually comfortable enough because the wrapper encodes extraction boundaries, not unrestricted control flow.
- **4. Boundary:** Strong separation between learning or authoring the wrapper, testing it on examples, and executing it repeatedly.
- **5. Trust or promotion:** Trust comes from held-out example performance plus human inspection of wrapper behavior.
- **6. Fit to WebArchiver:** Strong precedent for extraction over stored HTML or DOM artifacts, but not for routing or frontier policy; the main lesson is to keep site extraction logic compact and testable.

**PICARD and constrained decoding by incremental parsing.**
- **Role in this comparison:** Core compiler precedent — generation is parser-checked before execution.
- **1. Representation:** Any target with a grammar and AST shape, not just SQL: crawl specs, selector languages, render IRs, or other formal intermediates.
- **2. Constraint model:** Invalid next tokens are rejected during decoding by an incremental parser instead of being cleaned up later.
- **3. Human review:** Comfortable because the review object is the grammar and the AST-shaped output, not a free-form code completion.
- **4. Boundary:** Exceptionally clean: generation proposes tokens, parsing validates continuations, and execution happens only after a valid artifact exists.
- **5. Trust or promotion:** Trust attaches to the grammar, parser, and executor, so promotion can be staged around richer grammars and semantic validators.
- **6. Fit to WebArchiver:** Very strong fit for route, frontier, extraction, and render IR generation because it replaces unrestricted Python synthesis with grammar-checked emission.

**LMQL and IR-like prompt programs.**
- **Role in this comparison:** Adjacent planner analogy — a structured query or planner layer, not a crawler DSL or restricted runtime.
- **1. Representation:** Prompt text, intermediate variables, control flow, and constraints in a versioned query language.
- **2. Constraint model:** It constrains through language structure and runtime semantics, but it does not by itself sandbox downstream execution the way a restricted crawl IR would.
- **3. Human review:** More comfortable than raw prompt engineering because variables and control flow are explicit, but less comfortable than a narrow site manifest.
- **4. Boundary:** Cleaner than baseline prompting because it inserts an IR layer between intent and model calls, though planning logic and runtime semantics still remain close together.
- **5. Trust or promotion:** Queries are benchmarkable, versionable artifacts that can be tested and cost-measured before broader use.
- **6. Fit to WebArchiver:** Best used as an analogy for planner authoring or spec-synthesis assistance, not as the execution substrate for capture itself.

**Outlines and Jsonformer-style structured generation technical writeups.**
- **Role in this comparison:** Core emission building blocks — strong constrained-output techniques, but not a whole crawler platform.
- **1. Representation:** JSON Schema, Pydantic types, regexes, and grammars that shape the model's output surface.
- **2. Constraint model:** Very strong at the output boundary because the model cannot invent arbitrary syntax outside the declared structure.
- **3. Human review:** Comfortable at the schema or grammar layer because a reviewer can inspect the allowed structure without reading every sample.
- **4. Boundary:** Clean for output formation and validation, but local rather than end-to-end; these are compiler components, not full lifecycle systems.
- **5. Trust or promotion:** Trust attaches to the schema or grammar plus downstream validators, with promotion gated by whether structured outputs stay within the allowed type surface.
- **6. Fit to WebArchiver:** Very strong fit as the emission layer for route specs, extraction IRs, selector bundles, and render manifests inside a broader compiler pipeline.

**Comparative takeaway.** The strongest models to carry forward are Airbyte for manifest-first authoring and validation, Crawl4AI for reusable traversal and extraction strategy objects, Portia or Slybot plus wrapper induction for storing site rules as data, and PICARD plus Outlines or Jsonformer for compile-time or decode-time constraint enforcement. Firecrawl, Diffbot, Zyte, Apify, and LMQL remain useful, but mainly as partial analogies for surface decomposition, typed capability flags, lifecycle promotion, or planner IR; they should inform the edges of the design, not define WebArchiver's default authoring model.

### 6.4 Borrowable mechanisms for WebArchiver

**Foundational moves to adopt first**
- **Adopt a staged compiler pipeline as the default path.** Replace `profile -> generate Python -> register -> trial` with `site profile -> route or frontier or extraction or render spec -> schema and semantic validation -> planner or compiler -> restricted executor -> stored artifacts and render outputs`. Generated Python, if it exists at all, should be a backend artifact rather than the human-reviewed source of truth.
- **Introduce explicit IR layers that map to WebArchiver's real surfaces.** Keep at least separate route IR, frontier IR, and extraction or render IRs so domain matching, discovery policy, bounded capture plans, selectors, browser actions, artifact dependencies, and offline render composition can be reviewed independently.
- **Make manifests the primary review and diff object.** Reviewers should inspect route rules, frontier policy, extraction schemas, and render manifests directly, with compiler output reproducible from those manifests.
- **Validate before execution and constrain during generation.** Give each IR a schema plus cross-field semantic checks, and use grammar-, JSON Schema-, or parser-constrained generation so invalid capability combinations are rejected before any trial run.
- **Run only inside a restricted capability runtime.** The executor should expose a finite capability set such as HTTP fetch, browser capture, bounded browser actions, artifact persistence, DOM extraction, frontier suggestion, and offline render assembly; anything outside that contract should be a compile error, not an improvisation.
- **Treat trust escalation and artifact-based trials as core workflow, not cleanup.** Promotion should follow a recorded ladder such as `draft -> schema-valid -> simulated -> trial-approved -> production-approved -> privileged-capability-approved`, with most trials running against stored HTML, DOM, screenshot, and request or response artifacts rather than the live web.

**Secondary refinements once the foundation exists**
- **Separate planning artifacts from runtime mutation.** Specs should produce plan artifacts that are reviewed and approved before they can attach to routing tables, frontier jobs, or schema state.
- **Use typed fallback ladders instead of jumping straight to custom code.** Prefer `selector schema -> regex or pattern pack -> typed LLM extraction with schema -> specialist plugin`, with review burden increasing at each step.
- **Keep one explicit escape hatch, but isolate it behind the same external contract.** Some sites will still need custom code; that path should be exceptional, versioned, capability-scoped, and forced to present the same inputs, outputs, and evidence surfaces as structured specs.
- **Attach the staged design directly to the four core WebArchiver surfaces.** Routing selects approved site-spec versions; frontier consumes approved traversal IRs and emitted link hints; artifact capture executes only approved bounded plans and persists declared outputs; render reads approved artifact dependencies and offline templates.
- **Prefer compiler-style determinism over generic agent autonomy.** Generic agent loops remain useful for research or one-off operator assist, but the default archival path should stay narrow, diffable, and behaviorally inferable before it runs.

## 7. Cross-Project Mechanism Synthesis

This synthesis is less about copying one external system than about preserving the boundaries that mature systems repeatedly keep distinct: evidence versus interpretation versus render, URL identity versus scheduling attempts versus job policy, generated site intent versus compiled runtime plans, and governance policy versus execution behavior.

### 7.1 Evidence, artifact, and render layering

- **raw evidence versus derived interpretation versus user-facing render.** Raw evidence should remain the immutable capture-time record: request payloads, response bodies, DOM snapshots, screenshots, session traces, and eventually WARC or WACZ exports where those are useful. Derived interpretation should sit above that evidence as reproducible structure such as page manifests, dependency indexes, dedupe lineage, extracted metadata, replay-QA measurements, and lookup surfaces. User-facing render should remain the final presentation layer that explains or reconstructs a capture for a human without becoming the only preserved truth.
- **What `render_view(capture_id)` should own and what it should not own.** `render_view(capture_id)` should own capture-specific composition: selecting among stored artifacts, labeling provenance, combining GET, POST, DOM, screenshot, or side-table evidence into one view, and applying offline transforms that are deterministic from stored data. It should not own live fetching, primary evidence mutation, global dedupe policy, index construction, export packaging, or crawl-time scheduling decisions. Those belong to platform infrastructure so render remains reproducible, auditable, and replaceable.
- **Resulting boundary.** This three-layer model lets WebArchiver stay artifact-native internally while still supporting portable archival bundles, replay QA, and richer capture-specific views. It also creates a stable place for fidelity measurement and provenance reporting that does not force the render surface to double as the evidence store.

### 7.2 Frontier, scheduler, and execution boundaries

- **URL identity versus frontier item versus crawl job versus worker execution.** A durable URL row should answer what resource identity is being tracked. A frontier item should answer why one attempt exists, when it is eligible, and what source or priority produced it. A crawl job should carry scope, budget, traversal policy, checkpoints, and operator intent. A worker execution should represent one leased runtime attempt with logs, heartbeats, and completion state. Mature frontier systems separate these layers because retry, fairness, recovery, and observability need different state than URL identity alone.
- **Which policies belong to platform infrastructure instead of scripts.** Host politeness, robots handling, retry and backoff, revisit cadence, duplicate suppression, trap detection, queue leasing, concurrency budgets, and operator diagnostics belong in shared scheduler infrastructure. Scripts can emit discovery hints, render hints, extracted scores, or site-specific metadata, but they should not directly define global traversal algorithms or host-budget rules.
- **Execution boundary.** The scheduler should claim eligible frontier items, the executor should perform the bounded fetch or browser plan, script logic should parse and discover, and a state updater should commit success, failure, retry, dedupe, and revisit outcomes. That decomposition keeps `crawl_frontier` from becoming a catch-all state store and makes scheduling policy reviewable at the job level instead of being buried inside script behavior.

### 7.3 Generated site logic lifecycle

- **site profile.** The first reviewable artifact should describe the site family: domains or route patterns, authentication or session expectations, expected evidence forms, risky interactions, and the capture goals that justify specialized logic.
- **crawl spec or rule layer.** A separate crawl spec or rule layer should express traversal hints, selectors, extraction targets, allowed actions, artifact expectations, and render dependencies as data rather than as unrestricted code. That is the right surface for diffs, policy review, and comparison across sites.
- **validation and review.** In the lifecycle itself, this step should answer whether the authored artifacts are mechanically acceptable to advance: schema checks, semantic validation, compatibility checks against the declared capability set, and sample evaluation against stored artifacts or tightly scoped captures. It should establish that the site logic is well-formed and compilable; the separate question of who may approve trust escalation and on what evidence belongs to Section 7.4.
- **compile/planning step.** A compile/planning step should lower validated specs into route IR, frontier policy bundles, extraction plans, and render manifests with explicit capability declarations. Unsupported combinations should fail here as compile errors rather than surfacing later as runtime surprises.
- **restricted runtime execution.** The executor should provide only bounded capabilities such as HTTP fetch, browser capture, declared actions, artifact persistence, DOM extraction, frontier suggestion, and offline render assembly. Anything outside that contract should require a separate specialized extension path rather than ad hoc expansion inside the generated site logic.
- **promotion path.** The lifecycle should define version-state transitions for the generated site logic itself: draft profile, validated rule set, compiled plan bundle, trialable release candidate, and production-selected version. That state machine should describe what artifact moves forward at each stage; the governance policy for human approval, trial evidence interpretation, capability unlock, and rollback should remain a distinct platform concern in Section 7.4.

### 7.4 Governance and trust escalation

- **human review.** Once the lifecycle artifacts from Section 7.3 exist, the platform needs a trust-governance surface that records who reviewed which site profile, rule layer, compiled plan, declared capabilities, and sample evidence. The review object should stay human-readable and diffable so approval attaches to inspectable artifacts rather than to generated implementation residue.
- **trial workflows.** Trial workflows should be governance evidence collection, not a substitute for lifecycle definition. They should run the same compiled plans that production would run, preferably against stored captures or tightly scoped live samples, and record expected-versus-observed artifacts, extracted outputs, render behavior, operator notes, and failure classifications for later audit.
- **progressive capability unlock.** Capability unlock should be a platform-owned policy ladder applied across site logic versions: for example, offline artifact interpretation first, then bounded capture actions, then session-bearing or schema-mutating operations only after repeated successful trials and explicit approval. The key boundary is that compiled site logic may declare requested capabilities, but only governance policy may grant them.
- **auditability and rollback expectations.** Every approval, rejection, override, capability grant, exception, and rollback should leave an audit trail tied to the site-spec version, compiled plan version, crawl job, worker execution, reviewer identity, and resulting artifacts. Rollback should mean reverting trust state or active version selection without erasing the evidence produced by newer trials.

## 8. WebArchiver Gap Analysis

This gap analysis treats current documentation and unfinished code as directional hints rather than as the final boundary. The target design should be evaluated against the mechanism split above, not against today's partially collapsed execution path.

### 8.1 Structural gaps against the target design

For later sequencing, these gaps split into foundation-setting platform gaps first and downstream specialization gaps second. The evidence model, scheduler model, and governance surfaces create the platform boundaries that the generated-site-logic pipeline must eventually target; without them, later AI workflow improvements have nowhere stable to land.

- **foundational gap: gaps in archival evidence/replay layering.** The docs already distinguish stored artifacts from `render_view(capture_id)`, but they do not yet define a first-class middle layer for page manifests, dependency indexes, dedupe lineage, replay-QA outputs, and export bundles. Without that layer, render risks owning too much interpretation work and the platform lacks a standard place to attach fidelity measurement or portable archival packaging.
- **foundational gap: gaps in frontier and scheduler modeling.** The current `urls` plus `crawl_frontier` shape is a useful start, but it does not yet fully model durable URL state, job-level policy, queue leases, host budgets, retry and revisit state machines, and operator diagnostics as separate surfaces. That leaves URL identity, scheduled attempt, and execution lifecycle closer together than mature frontier systems usually allow.
- **foundational gap: gaps in governance, trust, and auditability surfaces.** The current design direction includes review metadata, trials, and some capability gating ideas, but it does not yet define a platform-level approval ledger, capability-policy model, trial-evidence record, reviewer attribution surface, or rollback control plane that spans site-spec versions and runtime executions. Without those surfaces, trust decisions stay embedded inside individual workflows instead of becoming reusable operating policy.
- **downstream gap: gaps in AI generation workflow and safety boundaries.** The documented flow still centers generated Python plus trial gating, which means the main review object remains code rather than a site profile, rule layer, compiled plan, and capability declaration. WebArchiver therefore lacks a full compiler-style workflow with constrained generation, validation, planning, restricted execution, and version selection; that downstream pipeline should be built to attach to the foundational evidence, scheduler, and governance surfaces above rather than trying to define them implicitly.

### 8.2 What current code hints at without constraining the design

- **script-driven execution as a useful starting point.** The thin-main-program direction, baseline script patterns, and persistent `render_view(capture_id)` contract are promising because they already separate platform services from site-specific logic better than many ad hoc crawler stacks.
- **trial/review ideas worth keeping.** `simulate_schema()`, `apply_schema()`, `ScriptContext`, `script_trials`, and recorded human review metadata are strong seeds for a broader promotion system. The long-term design should preserve those review signals while moving the primary authored object from raw code toward inspectable profiles, rules, and plans.
- **current code patterns that are promising but should not define the long-term boundary.** Direct script insertion into `crawl_frontier`, render logic embedded per script, and the current profile-to-script generation path show where useful abstractions already exist, but they should be treated as compatibility surfaces or bootstrap mechanisms. The enduring architecture boundary should be platform-owned policy plus reviewed intermediate artifacts, with scripts or generated code serving as one backend execution form rather than the governing model.

## 9. Layered Improvement Roadmap

The roadmap should activate the target architecture in dependency order rather than merely restate the gap list. First establish the platform surfaces that later specialization must target: evidence/replay interpretation objects, governance/trust policy and audit objects, and scheduler-owned state/policy objects. Once those boundaries are stable, WebArchiver can move site specialization from direct Python generation toward reviewed specs and compiled plans, then layer higher-order capabilities onto mechanisms that are already inspectable and governable.

### 9.1 Target-architecture gaps

- **Foundation layer 1: evidence and archival-truth surfaces.** Make page manifests, dependency indexes, dedupe lineage, replay-QA outputs, and optional WARC/WACZ export bundles first-class derived objects. This is the earliest roadmap layer because governance decisions, scheduler diagnostics, and later extraction products all need a stable evidence record that is richer than raw artifacts but still independent of the final render.
- **Foundation layer 2: governance / trust control plane.** Promote review metadata and trials into platform-owned approval-ledger, capability-policy, trial-evidence, reviewer-attribution, and rollback-selection surfaces. This belongs near the front of the roadmap, not after specialization, because browser/session use, live trial scope, and production promotion all require policy and audit boundaries before new capabilities can expand safely.
- **Foundation layer 3: scheduler control plane.** Split durable URL identity, scheduled attempts, crawl-job policy, lease state, host/domain budgets, suppression reasons, retry/revisit state, and checkpoints into scheduler-owned surfaces. The scheduler should consume governance policy and emit evidence/governance events, making it an operational control layer rather than an overloaded frontier table.
- **Downstream layer: reviewed specialization artifacts and compiled execution.** After those foundations exist, shift the primary reviewed object from generated Python to site profiles, route/frontier/extraction/render specs, compiled plans or IR bundles, and declared capabilities. Generated Python can remain one backend, but roadmap progress should be measured by how much behavior is expressed in inspectable intermediate artifacts and enforced by validators and policy.

### 9.2 Capability enhancements

- **Earliest readiness target: operator observability from platform objects.** Once evidence, governance, and scheduler layers emit first-class records, expose queue depth, host cooldowns, suppression reasons, replay-QA scores, trial outcomes, capability grants, and active spec versions as operator surfaces. This should land early because later capability work is hard to phase safely if operators cannot see whether policy and scheduling are behaving as intended.
- **After the scheduler control-plane split: crawl-budget and host-fairness policy improvements.** With explicit job, lease, and budget objects in place, add per-host or per-domain next-contact time, latency history, error budgets, active lease limits, revisit demand, and branch-yield suppression. `next_eligible_at` should become a scheduler-computed result of those policy inputs rather than a script-side side effect.
- **After governance capability policy exists: browser workflow and session-management improvements.** Introduce session profiles, login/bootstrap plans, bounded browser action lists, storage-state snapshots, and reusable session artifacts only once capability declarations, trial evidence, and approval surfaces can govern them. Session-bearing workflows should remain operational inputs or evidence adjuncts, not the replay surface or the archival truth model.
- **After reviewed specs/IR exist: richer extraction and structured-output surfaces.** Add typed extraction schemas, selector bundles, fallback ladders, and render manifests when reviewed specs and provenance hooks are available to carry them. A practical default ladder is selector- or DOM-based extraction first, regex/pattern packs second, schema-bound LLM extraction third, and unrestricted custom code only as an exception path.

### 9.3 Evolution path

- **Short term: establish the shared foundation contracts.** Preserve the documented artifact-first model, but add page manifests, dependency indexes, dedupe references, replay-QA and optional export surfaces; stand up approval-ledger, capability-policy, trial-evidence, and rollback metadata; and narrow frontier execution toward scheduler-owned leases, host-budget state, checkpoints, and basic diagnostics. Site-specific logic can still compile to Python in this phase, but it should start declaring outputs and requested capabilities explicitly.
- **Medium term: move specialization onto reviewed artifacts and enforceable policy.** Add a persistent URL-state surface beside `urls`, narrow `crawl_frontier` to scheduled attempts, split scheduler/fetcher/parser/state-update responsibilities, and introduce route/frontier/extraction/render manifests or IR bundles as reviewed objects. Validation, trial evidence capture, promotion decisions, session-profile use, and structured-output declarations should attach to those artifacts so policy can govern them consistently.
- **Long term: converge on a constrained DSL/IR/compiler-style specialization platform.** The durable target is a pipeline in which a site profile and examples generate typed route/frontier/extraction/render specs, semantic validators reject unsafe or incoherent combinations, and a compiler lowers approved specs into restricted execution plans across HTTP, browser, extraction, and replay backends. Governance should select active plans and capability unlocks from those compiled artifacts, with direct code authoring reserved for exceptional extension points rather than the default onboarding path.

## 10. References

### Archiving / Replay
- [Internet Archive: Wayback Machine](https://archive.org/web/)
- [pywb documentation](https://pywb.readthedocs.io/en/latest/)
- [Heritrix 3 documentation](https://heritrix.readthedocs.io/en/latest/)
- [Browsertrix Cloud documentation](https://docs.browsertrix.com/)
- [browsertrix-crawler documentation](https://crawler.docs.browsertrix.com/)
- [browsertrix-crawler deduplication documentation](https://crawler.docs.browsertrix.com/develop/dedupe/)
- [ReplayWeb.page](https://replayweb.page/)
- [ArchiveBox documentation](https://docs.archivebox.io/en/latest/)
- [Brozzler repository](https://github.com/internetarchive/brozzler)
- [warcprox repository](https://github.com/internetarchive/warcprox)
- [WARC 1.1 specification](https://iipc.github.io/warc-specifications/specifications/warc-format/warc-1.1/)
- [WACZ specification](https://specs.webrecorder.net/wacz/)
- [IIPC web archive formats primer](https://iipc.github.io/warc-specifications/)
- [IIPC proposal on recording rendered web targets](https://netpreserve.org/web-archiving/rendering/)
- [IIPC proposal on arbitrary duplicate records](https://iipc.github.io/warc-specifications/specifications/warc-format/warc-1.1-annotated/)

### Frontier / Scheduling
- [Apify Request Queue](https://docs.apify.com/platform/storage/request-queue)
- [Apify Actors](https://docs.apify.com/platform/actors/)
- [Scrapy architecture overview](https://docs.scrapy.org/en/latest/topics/architecture.html)
- [Scrapy AutoThrottle](https://docs.scrapy.org/en/latest/topics/autothrottle.html)
- [Apache Nutch](https://nutch.apache.org/)
- [Apache StormCrawler](https://stormcrawler.apache.org/)
- [Crawl4AI documentation](https://docs.crawl4ai.com/)
- [Google Search Central: Manage crawl budget](https://developers.google.com/search/docs/crawling-indexing/large-site-managing-crawl-budget)

### AI / Rules / DSL / Compiler Systems
- [Firecrawl documentation](https://docs.firecrawl.dev/)
- [Airbyte low-code CDK overview](https://docs.airbyte.com/platform/connector-development/config-based/low-code-cdk-overview)
- [Airbyte Connector Builder overview](https://docs.airbyte.com/platform/connector-development/connector-builder-ui/overview)
- [Diffbot API quick start](https://docs.diffbot.com/docs/getting-started-with-diffbot-apis)
- [Zyte API documentation](https://docs.zyte.com/zyte-api/usage/index.html)
- [Portia repository](https://github.com/scrapinghub/portia)
- [Slybot repository](https://github.com/scrapinghub/slybot)
- [LMQL](https://lmql.ai/)

### Papers and Methods
- [The Stanford Information Retrieval Book: The URL Frontier](https://nlp.stanford.edu/IR-book/html/htmledition/the-url-frontier-1.html)
- [WIEN: Wrapper Induction for Information Extraction](https://www.vldb.org/conf/1997/P205.PDF)
- [STALKER: Learning Extraction Rules for Semistructured, Web-Based Information Sources](https://dbpubs.stanford.edu/pub/1999-65)
- [PICARD: Parsing Incrementally for Constrained Auto-Regressive Decoding from Language Models](https://arxiv.org/abs/2109.05093)
- [Outlines documentation](https://dottxt-ai.github.io/outlines/latest/)
- [Jsonformer repository](https://github.com/1rgs/jsonformer)
- [The Anatomy of a Large-Scale Hypertextual Web Search Engine](https://research.google/pubs/the-anatomy-of-a-large-scale-hypertextual-web-search-engine/)

