# Search Engine Crawl Prioritization Research

## Purpose

This document summarizes how major search engines publicly describe iterative crawl decision-making, then translates those ideas into a practical design for WebArchiver.

The focus is crawl scheduling rather than search ranking:

- how URLs are discovered
- how a crawler decides whether a URL is worth fetching
- how often a known URL should be recrawled
- how host-level capacity limits interact with URL-level priority

## Scope and evidence level

The sources in this document are official Google and Baidu materials.

Important limitation:

- Google publishes a relatively detailed model for crawl budget and discovery.
- Baidu publishes more operational guidance and platform announcements than full scheduling details.
- Neither search engine publishes its exact production scoring formula.

Therefore, parts of this document are:

- directly supported by official documentation
- or clearly marked as engineering inference from those official materials

## Executive summary

The public model is broadly consistent across search engines:

1. discovering a URL does not mean it will be fetched immediately
2. every known URL enters some form of queue or frontier
3. fetch scheduling is constrained by host-level capacity
4. URLs compete for crawl slots based on value, freshness need, accessibility, and waste risk
5. repeated low-value, duplicate, error, or trap-like URLs reduce overall crawling efficiency
6. recrawl decisions are driven more by expected change and value than by a fixed timer alone

In practical terms, the common decision shape is:

`crawl_priority ~= crawlability * demand * importance * expected_change / cost_and_risk`

For WebArchiver, this suggests a two-level scheduler:

- host/domain budget control
- URL-level frontier scoring

## Official-source findings

### 1. Discovery comes from links, sitemaps, and prior knowledge

Google publicly states that pages are discovered from:

- links on already known pages
- submitted sitemaps
- previously known URLs that are revisited

Google also documents that crawlable `<a href>` links remain a primary discovery signal, including links inserted into the DOM by JavaScript if they resolve into real URLs.

Source support:

- Google "In-Depth Guide to How Google Search Works"
- Google "Link Best Practices for Google"
- Google "Understand JavaScript SEO Basics"

Design implication for WebArchiver:

- seed URLs are only one input source
- extracted links should be treated as first-class frontier candidates
- rendered DOM links may matter for JavaScript-heavy pages

### 2. Search engines separate host-level capacity from URL-level demand

Google is explicit that crawl budget is driven by two elements:

- crawl capacity limit
- crawl demand

Capacity is about not overloading the host:

- site responsiveness
- server error rate
- host-level serving health

Demand is about whether recrawling is worth it:

- site size
- update frequency
- page quality
- relevance
- popularity
- staleness

This is the clearest official description of iterative crawl scheduling available.

Source support:

- Google "Crawl Budget Management"
- Google "Reduce Google Crawl Rate"

Design implication for WebArchiver:

- do not make crawl priority a pure URL score
- a great URL should still wait if the host is overloaded
- host-level rate control should react to latency, `429`, `500`, and `503`

### 3. Duplicate and low-value URLs waste crawl budget

Google explicitly recommends:

- consolidating duplicate content
- blocking unimportant parameter or infinite-scroll style URLs with `robots.txt`
- returning `404` or `410` for permanently removed URLs
- eliminating soft 404 pages because they continue consuming crawl effort

Google also warns that faceted navigation, sorting/filtering URLs, and calendar-like URL spaces can cause crawl inflation.

Baidu's official resource-platform guidance points in the same direction:

- do not over-submit low-quality links
- submitted links should be high-quality and new when using active submission
- scheduling efficiency and quota allocation are tied to resource quality

Source support:

- Google "Crawl Budget Management"
- Google "Reduce Google Crawl Rate"
- Baidu "百度搜索Spider3.0升级对站点有什么好处"
- Baidu "sitemap工具升级改名公告"
- Baidu "关于升级平台「快速抓取」工具的通知"

Design implication for WebArchiver:

- trap detection is not optional
- listing/search/calendar/filter URLs need explicit penalties
- repeated duplicates should not keep returning to the top of the frontier

### 4. Error signals feed directly into future crawl behavior

Google's public guidance is strong here:

- repeated `500`, `503`, and `429` responses reduce crawl rate
- the reduced rate affects the whole hostname
- `404` and `410` are strong signals to stop recrawling removed URLs
- long-lived error responses can eventually remove URLs from the active set

This makes it clear that crawler scheduling is adaptive, not static.

Source support:

- Google "In-Depth Guide to How Google Search Works"
- Google "Reduce Google Crawl Rate"
- Google "Crawl Budget Management"

Design implication for WebArchiver:

- treat server errors as domain budget signals
- treat `404` and `410` as URL retirement signals
- keep per-host health and per-URL failure state separate

### 5. JavaScript introduces a second-stage crawl and processing path

Google documents a two-queue style process for JavaScript-capable crawling:

- fetch the URL
- parse links from the HTTP response
- queue the page for rendering when appropriate
- parse links again from rendered HTML

This matters because some links and content only exist after rendering.

Source support:

- Google "Understand JavaScript SEO Basics"

Design implication for WebArchiver:

- requests-based capture and rendered capture should not be treated as equivalent
- rendered DOM can produce more discovery candidates than raw HTML alone
- rendering is more expensive, so it should be chosen selectively

### 6. Freshness signals matter, but only when trustworthy

Google documents that:

- more popular URLs tend to be crawled more often
- stale content drives recrawl demand
- sitemap `lastmod` is used only if it is consistently accurate
- `changefreq` and `priority` are ignored

Baidu's official materials emphasize:

- active submission is best for new high-quality content
- sitemap is useful for historical and important data
- enabling `Etag` on sitemap helps Baidu detect sitemap updates with low overhead

Source support:

- Google "Crawl Budget Management"
- Google "Build and Submit a Sitemap"
- Baidu "sitemap全网开放及建议启用Etag的公告"
- Baidu "sitemap工具升级改名公告"

Design implication for WebArchiver:

- do not trust publisher hints blindly
- prefer observed change history over declared update frequency
- use hint signals as weak priors, not as final truth

### 7. Baidu's public framing emphasizes quality-aware scheduling and submission efficiency

Baidu does not publish a Google-style crawl-budget model, but its official platform materials repeatedly describe:

- real-time or near-real-time scheduling improvements
- stronger link-quality prediction
- faster discovery and inclusion for valuable content
- more efficient quota allocation for high-quality sites
- faster handling of dead links and low-quality pages

This is directionally aligned with the same scheduling principles:

- prioritize value
- avoid wasting resources
- respond quickly to new high-quality URLs
- reduce time spent on dead or low-quality inventory

Source support:

- Baidu "百度搜索Spider3.0升级对站点有什么好处"
- Baidu "关于升级平台「快速抓取」工具的通知"
- Baidu "抓取诊断工具上线"

## What this means for WebArchiver

### Target behavior

WebArchiver should not run a naive breadth-first crawler that simply walks discovered links in discovery order.

Instead, it should:

- keep all discovered URLs in a frontier
- score them using value, freshness need, and risk
- apply host-level pacing before dequeue
- adapt recrawl intervals from observed change history
- use rendering only when the expected gain justifies the cost

### Recommended scheduling model

Use two layers.

#### Layer 1: host/domain budget control

Each domain should maintain a host budget state:

- current concurrency limit
- minimum delay between requests
- recent latency EWMA
- recent success/error counters
- recent `429` / `500` / `503` counts
- robots fetch state
- temporary cooldown if the host is unhealthy

Host budget rules:

- fast healthy host: modestly raise concurrency
- slow host: increase inter-request delay
- repeated `429`, `500`, `503`: reduce concurrency and apply cooldown
- repeated network failures: reduce domain activity sharply

This layer answers:

- can we fetch from this host now?
- how many simultaneous fetches are safe?

#### Layer 2: URL frontier scoring

Each URL candidate should have a score derived from:

- intrinsic value
- expected change probability
- freshness urgency
- fetch cost
- trap risk
- duplicate likelihood
- operator intent

Suggested formula:

`priority = value_score + freshness_score + change_score + manual_boost - cost_penalty - risk_penalty - duplicate_penalty`

The formula does not need to be mathematically sophisticated in v1. It does need to be explicit and inspectable.

## Proposed scoring signals for WebArchiver

### Value signals

High positive signals:

- seed URL
- manually requested URL
- article or thread page
- strong in-site link support
- previously successful extraction
- historically useful page for search or structured extraction

Lower-value signals:

- generic listing page
- pagination page
- low-content tag page
- utility page
- search result page

### Change signals

Positive recrawl signals:

- content hash changed on recent captures
- title changed
- main text hash changed
- comment count changed
- outbound link set changed materially
- page historically changes often

Negative recrawl signals:

- many consecutive identical captures
- repeated `304` responses if conditional requests are added later
- very old low-value pages with no historical changes

### Cost signals

Cost penalties:

- requires Playwright
- large response body
- long render time
- repeated redirects
- frequent timeout history

### Risk signals

Risk penalties:

- search URLs
- faceted/filter URLs
- calendar/date-space URLs
- print views
- login/logout/account URLs
- extremely long query strings
- duplicate canonical clusters

### Host-health signals

Host-level penalties:

- `429`
- `500`
- `503`
- high tail latency
- connection resets
- robots disallow

## Proposed data model additions

The current schema has the foundations, but iterative crawl scheduling will become much stronger if the system stores explicit crawl-decision state.

Recommended additions or derived state:

### Domain-level state

- `current_concurrency`
- `min_fetch_interval_ms`
- `recent_latency_ms_ewma`
- `recent_server_error_rate`
- `recent_throttle_error_rate`
- `cooldown_until`
- `robots_fetched_at`
- `robots_etag`
- `robots_last_modified`

### URL-level state

- `last_crawled_at`
- `last_success_at`
- `last_status_code`
- `last_content_hash`
- `last_change_at`
- `change_rate_score`
- `value_tier`
- `duplicate_of_url_id` or canonical-cluster marker

### Frontier-level state

- `discovery_source`
- `discovery_count`
- `last_discovered_at`
- `value_score`
- `change_score`
- `risk_score`
- `cost_score`
- `manual_boost`
- `next_recrawl_reason`

## Proposed queue lifecycle

1. URL discovered from seed, page link, rendered DOM, sitemap, or manual action
2. URL normalized
3. fragment removed for identity; query preserved in identity
4. trap checks run
5. candidate inserted or updated in frontier
6. frontier score recalculated
7. dequeue allowed only if host budget permits
8. fetch result updates both URL state and host-budget state
9. parsing and extraction update value/change signals
10. recrawl time is recalculated from observed history

## Recommended recrawl policy

The recrawl policy should be based on:

- observed change rate
- value tier
- last successful fetch time

Suggested first-pass policy:

### High-value fast-changing pages

Examples:

- active forum threads
- blog homepages with fresh posts
- frequently updated listing pages

Behavior:

- short base interval
- strong boost when recent captures changed
- modest decay after repeated unchanged captures

### High-value slow-changing pages

Examples:

- canonical article pages
- evergreen thread pages after discussion cools down

Behavior:

- medium base interval
- strong reduction in frequency after several identical captures
- immediate retry bump when linked from a fresh listing page

### Low-value or risky pages

Examples:

- search pages
- parameterized sort/filter variants
- calendar pages

Behavior:

- very low default priority
- often `skip` rather than `defer`
- only crawl when explicitly seeded or manually requested

### Erroring pages

Behavior:

- `404` / `410`: retire or recrawl rarely
- `429`: back off the host strongly
- `500` / `503`: temporary host cooldown, then retry with reduced rate
- timeout/connect failures: exponential backoff with host penalty

## Render-vs-requests method selection

Search-engine public docs suggest that rendering is useful but expensive.

WebArchiver should therefore prefer:

- `requests/httpx` by default
- Playwright only when signals justify it

Recommended Playwright triggers:

- very low content in raw HTML
- strong evidence of client-side rendering
- important page type with poor extraction from raw HTML
- repeated operator-marked failures on requests mode

Recommended de-escalation:

- if rendered capture does not materially improve extracted text, links, or structured output, drop back to requests mode for future recrawls

## Anti-trap policy

Trap resistance is one of the biggest practical differences between a toy crawler and a durable crawler.

Minimum v1 trap rules:

- penalize URLs with suspicious query growth
- penalize repeated sort/filter keys
- penalize site-search URLs
- penalize date-calendar patterns
- limit pagination depth
- detect duplicate templates with near-identical text and link sets

This should be conservative. It is better in v1 to miss some low-value pages than to flood the frontier with junk inventory.

## Metrics to log and review

To improve scheduling over time, WebArchiver should log enough telemetry to explain why pages were or were not crawled.

Recommended metrics:

- frontier size per domain
- dequeue rate per domain
- host latency and error EWMA
- capture success rate by method
- unchanged-rate by page type
- duplicate-rate by domain
- skip/defer/crawl decision counts
- top trap patterns
- time-to-first-capture for newly discovered URLs
- time-to-recapture for changed URLs

## Practical v1 algorithm

The v1 scheduler does not need ML. A weighted heuristic model is enough.

Suggested flow:

1. normalize URL and strip fragment
2. reject by robots, explicit denylist, or high-risk trap rule
3. compute link and page-derived value signals
4. combine with observed change history
5. check host budget and cooldown
6. dequeue highest-priority eligible candidate
7. update host and URL state after fetch
8. recalculate next eligible time

Suggested frontier decisions:

- `crawl`: high value or high freshness need
- `defer`: plausible value but not urgent
- `skip`: obvious low-value or trap-like URL

## Mapping to the current codebase

This design maps naturally onto the current modules:

- `src/webarchiver/scheduler/frontier.py`
  - evolve from a simple candidate dataclass into a scored frontier model
- `src/webarchiver/scheduler/orchestrator.py`
  - move from in-memory crawl-once behavior to queue-driven execution
- `src/webarchiver/scheduler/rate_limits.py`
  - extend from local counter logic into domain health and adaptive pacing
- `src/webarchiver/scheduler/robots.py`
  - add caching and host-level robots state
- `src/webarchiver/scoring/link_features.py`
  - expand value and risk features
- `src/webarchiver/scoring/link_scorer.py`
  - evolve into a frontier decision scorer, not only a link scorer
- `src/webarchiver/scheduler/recrawl.py`
  - switch from page-type-only intervals to change-aware intervals
- `src/webarchiver/capture/requests_capture.py`
  - preserve raw response evidence and feed scheduler feedback
- `src/webarchiver/capture/playwright_capture.py`
  - become an escalation path, not the default path

## Recommended implementation order

1. persist enough capture evidence to know whether a page changed
2. add domain health tracking and adaptive pacing
3. expand frontier scoring with value/change/risk/cost signals
4. make recrawl depend on observed history
5. add selective render escalation
6. add richer duplicate and trap controls

## References

Google official:

- In-Depth Guide to How Google Search Works
  - https://developers.google.com/search/docs/fundamentals/how-search-works
- Crawl Budget Management
  - https://developers.google.com/crawling/docs/crawl-budget
- Reduce Google Crawl Rate
  - https://developers.google.com/crawling/docs/crawlers-fetchers/reduce-crawl-rate
- Link Best Practices for Google
  - https://developers.google.com/search/docs/crawling-indexing/links-crawlable
- Build and Submit a Sitemap
  - https://developers.google.com/search/docs/crawling-indexing/sitemaps/build-sitemap
- Understand JavaScript SEO Basics
  - https://developers.google.com/search/docs/crawling-indexing/javascript/javascript-seo-basics

Baidu official:

- 百度搜索Spider3.0升级对站点有什么好处
  - https://ziyuan.baidu.com/wiki/867
- 关于升级平台「快速抓取」工具的通知
  - https://ziyuan.baidu.com/wiki/3546
- sitemap工具升级改名公告
  - https://ziyuan.baidu.com/wiki/560
- sitemap全网开放及建议启用Etag的公告
  - https://ziyuan.baidu.com/wiki/527
- 抓取诊断工具上线
  - https://ziyuan.baidu.com/wiki/610

## Notes on source interpretation

Google's documentation directly supports:

- queue/frontier-style discovery and crawling
- host-level crawl capacity concepts
- demand driven by popularity, staleness, quality, and duplicates
- adaptive crawl-rate reduction from server-side signals
- rendered HTML as an additional link-discovery path

Baidu's documentation supports, but does not fully formalize:

- quality-aware link submission and scheduling
- resource/quota efficiency for high-quality sites
- real-time scheduling improvements
- faster handling of dead links and low-quality inventory

Where this document proposes formulas, weights, or queue structures, those are design recommendations for WebArchiver, not claims about the exact internals of Google or Baidu.
