# Automated Topic-Focused Web Crawler Engine

## Executive summary

A Google- or Baidu-like crawler for topic-constrained discovery should not be built as a single “best-first queue.” The strongest design is a **distributed frontier with host-aware politeness, recrawl scheduling, duplicate suppression, and a multi-objective scoring layer** that combines link importance, topic relevance, freshness need, site-level trust/noise penalties, and exploration bonuses. This is the conclusion most consistent with classic crawler blueprints such as Mercator, focused-crawling research, incremental-recrawl work, and modern production frameworks like StormCrawler, Heritrix, Nutch, and Scrapy. Mercator emphasized bounded-memory, disk-backed, extensible crawling; focused-crawling work showed that link context and path credit assignment matter; incremental-crawling work formalized freshness/age tradeoffs; and current frameworks expose practical scheduler, duplicate-filter, and frontier interfaces that map well onto this architecture. citeturn30view5turn30view3turn30view4turn30view6turn37view1turn29view3

The most important modeling implication is that **link importance and topic relevance should be separated, then fused late**. Link importance estimates whether a URL is globally valuable or likely to lead toward high-value regions of the graph; topic relevance estimates whether the destination page, or the path through it, advances the target coverage objective. Classic link-analysis methods such as PageRank and HITS remain useful for host- and page-level priors, but focused crawling benefited early from using anchor text, parent-page context, and path-sensitive credit assignment. More recent candidates include supervised learning-to-rank and graph neural methods that can exploit text, graph neighborhoods, and host/site features jointly. citeturn32search4turn30view1turn9search13turn30view3turn30view4turn10search1turn10search2turn11search2turn11search22

For topic relevance, the practical hierarchy is usually: **cheap lexical filters first, stronger semantic models later**. Keyword and BM25-style retrieval stay hard to beat for seed expansion, exact topical cues, and out-of-domain robustness; supervised text classifiers work well once labels exist; transformer classifiers and embedding-based semantic retrieval improve recall over vocabulary mismatch; and topic models remain more useful for corpus analysis, weak labeling, and diversity constraints than for first-line online scoring. Hybrid lexical-semantic scoring is now standard practice in production search systems and maps naturally to crawler prioritization. citeturn12search0turn31view0turn30view12turn30view13turn13search3turn13search11

Noise filtering and duplicate handling are not side tasks; they are central to crawl efficiency. Boilerplate removal work showed that shallow text features and DOM/text density are strong signals for identifying navigation, template text, and advertisements. Content extraction via tag ratios provided a low-cost DOM-level method for locating content blocks. Near-duplicate work from Broder, Charikar, and Google showed why shingling/MinHash, SimHash, and locality-sensitive techniques are essential at web scale: they save bandwidth, reduce storage, improve the index, and avoid repeatedly expanding duplicate link neighborhoods. citeturn30view9turn30view10turn30view8turn15search0turn30view7

On the tooling side, **Scrapy is the highest-star general-purpose framework and a strong orchestration base for moderate scale**, while **Nutch, Heritrix, and StormCrawler are the more mature foundations for search-engine-like or archival crawling**. Scrapy gives convenient scheduler/dupefilter hooks; Nutch provides crawldb/scoring abstractions and Hadoop-oriented scaling; Heritrix offers extremely mature politeness, retry, and archival controls; StormCrawler is a modern distributed toolkit with URLFrontier integration, OpenSearch/Solr connectors, WARC support, robots and sitemap support, and low-latency streaming operation. Crawlee and Katana are valuable for JavaScript-heavy or browser-assisted crawling, but they are not, by themselves, substitutes for a search-engine-grade distributed frontier and recrawl policy. citeturn38view0turn37view1turn37view4turn37view5turn27search2turn17search3turn36view0turn17search6turn29view2turn28search1turn29view3turn29view0turn25view0turn26view0

A strong implementation roadmap is therefore: **start with a seedable focused crawler using lexical relevance, duplicate filtering, and host-polite frontier control; add supervised ranking and semantic models; then add recrawl/freshness optimization and online learning**. Evaluation should be done on public web corpora such as ClueWeb12, ClueWeb22, GOV2, and Common Crawl subsets, with explicit metrics for harvest rate, precision at crawl depth, unique relevant pages found, freshness/age, duplicate rate, and cost per relevant page. citeturn22search1turn23search2turn23search20turn22search12turn22search6turn30view6

## Reference platforms and system blueprint

The public open-source ecosystem splits into two categories. One category contains **crawler frameworks and frontier toolkits** that are architecturally suitable for search-style systems. The other contains **developer-oriented or browser-heavy crawlers** that are excellent for dynamic sites, extraction, and automation, but need additional frontier/scheduling infrastructure for true search-engine-scale focused crawling. Public search-engine documentation from Google, Bing, and Alibaba Cloud is also useful, but it mostly reveals **external controls and operating constraints**—crawler identification, anchor-text/link quality guidance, webmaster rules, allowed crawler handling, and bot-management behavior—rather than internal link-ranking formulas. citeturn38view0turn27search2turn17search6turn29view3turn29view0turn25view0turn26view0turn8search12turn32search1turn5search11turn5search15turn8search21turn8search1

### Candidate platforms and products

| Platform | What it is | Best fit | Main strengths | Main limitations |
|---|---|---|---|---|
| **Scrapy** | Python web crawling framework; ~62.7k GitHub stars; scheduler, dupefilter, and request-priority hooks are well exposed. citeturn38view0turn37view1turn37view4turn37view5 | Fast prototyping, focused crawling, extraction-heavy systems | Excellent extension model; priority queues; fingerprint-based duplicate filtering; large ecosystem. citeturn37view1turn37view4turn37view5 | Not a search-engine-scale distributed frontier out of the box; you must add external frontier/state services for very large crawls. citeturn37view1turn37view5 |
| **Apache Nutch** | Highly extensible, scalable, production-ready crawler; scoring filters and CrawlDatum metadata are core abstractions. citeturn27search2turn17search3turn36view0turn38view1 | Hadoop-oriented web crawling, batch or recurring large crawls | Mature crawldb model; status, score, fetch time, retries, intervals, signatures, parser metadata. citeturn36view0turn17search3 | Heavier operational footprint; less ergonomic than Python/Node ecosystems for rapid iteration. |
| **Heritrix** | Internet Archive’s open-source, web-scale, archival-quality crawler. citeturn17search6turn27search3turn27search12 | Archival crawling, wide crawls, precise politeness and retry control | Very mature frontier politeness/retry/bandwidth controls; WARC-centric operation. citeturn29view2turn27search1 | More archival than ML-first; focused-topic ranking often requires external scoring layers. |
| **Apache StormCrawler** | Distributed crawler SDK on Apache Storm with URLFrontier, OpenSearch/Solr, WARC, robots, and sitemap support. citeturn28search1turn29view3turn29view0 | Low-latency distributed crawling and streaming recursion | Excellent for modular distributed topologies; good bridge to external frontier/index/storage systems. citeturn29view3turn29view0 | Requires Storm expertise and distributed ops maturity. |
| **URL Frontier** | Crawler-neutral API/service for frontier operations such as next URLs, status updates, crawl rate changes, active hosts, and stats. citeturn29view0 | Shared frontier service across crawlers/languages | Clean separation between fetchers and frontier logic; fits multi-language stacks. citeturn29view0 | Early-stage compared with older full crawlers; not a full crawler by itself. |
| **Crawlee** | Browser + HTTP crawling library; ~24.3k stars; persistent queue, proxy rotation, browser automation, autoscaling. citeturn25view0 | JavaScript-heavy sites and browser rendering | Strong dynamic-site support; session/proxy tooling. citeturn25view0 | Optimized for extraction workflows more than search-engine frontier science. |
| **Katana** | Fast crawling/spidering framework; ~17.1k stars; headless mode, similarity filtering, query-param handling, page-type classification. citeturn26view0 | Reconnaissance, dynamic link discovery, URL-pattern heuristics | Useful URL-noise controls such as ignore-query-params and similar-path filtering. citeturn26view0 | Security/recon orientation; less suited to large-scale recrawl/freshness/indexing loops. |
| **Frontera** | Scalable crawler frontier project. citeturn38view2 | Frontier experimentation | Relevant if you want a separate frontier layer. | Community maturity and surface area are smaller than Scrapy/Nutch/StormCrawler. |
| **Google public docs** | Google documents crawler categories and link/anchor-text guidance. citeturn8search12turn32search1 | Operational compliance reference | Useful for external crawler identity, link interpretation, and webmaster-facing expectations. | No detailed public internals of Google’s ranking/crawl scheduler. |
| **Bing public docs** | Bing publishes webmaster guidelines and crawler-identification help pages. citeturn5search11turn5search15 | Compliance reference | Helpful for identification and webmaster policy alignment. | Limited algorithmic detail in public docs. |
| **Alibaba Cloud public docs** | Alibaba Cloud publishes allowed-crawler and anti-crawler/bot-management behavior. citeturn8search21turn8search1 | Operational traffic classification reference | Useful for understanding how enterprise services distinguish legitimate crawlers from hostile bots. | Not a public blueprint for Alibaba/Baidu-style internal search crawling. |

### Recommended base architecture

For a new engine, the most robust starting point is:

1. **Fetcher workers** implemented in Scrapy or StormCrawler for developer velocity.
2. **External frontier service** with host-level politeness and schedule state, ideally URLFrontier-like in interface design.
3. **State store** for URL metadata, host metadata, fetch history, signatures, and labels.
4. **Content pipeline** for parsing, boilerplate removal, relevance scoring, noise filtering, and deduplication.
5. **Search/analytics layer** for lexical and vector retrieval over page text, anchors, and link context, using a system such as OpenSearch for retrieval experiments and offline analytics. OpenSearch explicitly supports k-NN and semantic search and is practical for hybrid lexical-vector ranking pipelines. citeturn29view0turn37view1turn29view3turn13search2turn13search3turn13search10turn13search11

### System blueprint

```mermaid
flowchart LR
    Seeds[Seed URLs and seed documents] --> Frontier[Distributed URL frontier]
    Frontier --> Fetchers[Fetcher workers]
    Fetchers --> Parser[HTML/DOM parser]
    Parser --> Extract[Link extraction and content extraction]
    Extract --> Scoring[Importance + relevance + freshness + noise scoring]
    Scoring --> Frontier
    Extract --> Dedup[Duplicate and near-duplicate detection]
    Dedup --> Frontier
    Extract --> Index[Index and feature store]
    Index --> Models[Offline and online model training]
    Models --> Scoring
    Fetchers --> HostState[Host politeness and rate-limit state]
    HostState --> Frontier
```

The blueprint above follows the crawler/frontier separation emphasized by Mercator, the front-queue/back-queue logic from large-scale IR references, and the modern framework practice of keeping crawl decisions outside individual fetcher threads. citeturn30view5turn29view1turn29view0

## Link importance scoring

Link importance should answer two different questions: **“Is this destination intrinsically important?”** and **“Is following this link a good use of crawl budget right now?”** Classic graph algorithms mainly solve the first question; focused-crawling and learning-to-rank methods move toward the second. The right design is therefore a **stacked scorer** with graph priors, context features, and learned target-dependent ranking. citeturn30view1turn30view3turn30view4turn10search1turn10search2turn30view14

### Architecture diagram

```mermaid
flowchart LR
    Parent[Parent page and host state] --> Feats[Feature builder]
    Link[Candidate outlink] --> Feats
    SiteGraph[Host/page graph priors] --> Feats
    History[Historical fetch outcomes] --> Feats
    Feats --> GraphPrior[PageRank or HITS prior]
    Feats --> LTR[Learning-to-rank model]
    Feats --> GNN[Optional graph neural scorer]
    GraphPrior --> Fusion[Fused importance score]
    LTR --> Fusion
    GNN --> Fusion
    Fusion --> Frontier[Frontier priority]
```

### Candidate algorithms

| Method | What it captures | Strengths | Weaknesses | Recommended role |
|---|---|---|---|---|
| **PageRank** | Global importance from incoming links; Google’s original public system made heavy use of hypertext structure. citeturn32search4turn9search11 | Stable and interpretable prior; useful at host/page level | Topic-agnostic; expensive to maintain continuously at full page granularity | Host-level or page-level prior |
| **Topic-sensitive / personalized PageRank** | Importance biased toward topic distributions or query context. citeturn9search13turn9search10 | Better for focused crawling than vanilla PageRank | Requires topic priors and periodic recomputation | Topic-aware graph prior |
| **HITS** | Authority and hub structure in a topical subgraph. citeturn30view1 | Useful when directories/hubs lead to authorities | Query/subgraph dependent; can drift toward tightly linked communities | Local expansion around promising subgraphs |
| **Focused crawler heuristics** | Link priority from boundary analysis and exemplary-document similarity. citeturn30view3 | Cheap and historically effective | Limited long-path credit assignment | Strong baseline |
| **Context graphs** | Path-aware credit assignment for links that are not immediately relevant. citeturn30view4 | Better exploration of “bridge” pages | More complex training/state | Recommended for hard topics |
| **RankNet / LambdaMART** | Supervised ranking over rich features. citeturn10search1turn10search2 | Strong practical workhorse; handles mixed numeric/categorical features well | Needs labels; drift requires retraining | Primary learned importance ranker |
| **GNN / GraphSAGE-style methods** | Neighborhood-aware inductive graph embeddings for unseen nodes. citeturn11search2turn11search6turn11search22 | Can fuse text and graph attributes naturally | Higher serving/training complexity; web-scale online inference is nontrivial | Research/advanced production option at host-level or sampled local subgraph level |

### Features that matter most

The weight of evidence strongly supports a feature set centered on **anchor text, link context, URL/host patterns, DOM position, site structure, and history**.

Google’s public guidance explicitly says descriptive anchor text helps Google understand what a linked page is about. That makes anchor text useful not only for retrieval later, but for crawler prioritization now. citeturn32search1

Focused-crawling research also showed that the **crawl boundary** and **context around links** are highly informative, and that links along non-obvious paths can eventually lead to relevant pages, which is why context-graph methods outperform purely greedy document-level relevance propagation on some topics. citeturn30view3turn30view4

Nutch’s CrawlDatum and scoring interfaces are a good practical reminder of which historical features should be persisted: score, fetch interval, fetch time, modified time, retries, status, signature, and metadata. These are exactly the features needed to support freshness-aware importance scoring and online recalibration. citeturn36view0turn17search3

A recommended importance feature schema is shown below.

| Feature family | Examples | Why it helps |
|---|---|---|
| **Anchor and surrounding text** | anchor text, tokens around anchor, parent sentence, heading ancestry | Strong topical hint for unseen target pages. citeturn32search1turn30view3 |
| **URL and host patterns** | path depth, file extension, query count, host/domain, TLD, repeated segments | Helps detect directories, APIs, traps, and likely topical sections. citeturn26view0 |
| **DOM location** | nav/footer/sidebar/main-content placement, depth in DOM tree, near-content block | Distinguishes editorial links from template/navigation noise. citeturn30view9turn30view10 |
| **Site structure** | in-degree/out-degree at host and path level, section hubs, breadcrumb depth | Captures authority and hub structure. citeturn30view1turn32search4 |
| **Historical fetch data** | status stability, redirect history, not-modified rate, change frequency, response size, latency | Essential for recrawl value and crawl-cost estimation. citeturn29view1turn30view6turn36view0 |
| **Host quality / trust** | average relevance yield, duplicate yield, error rate, robots blocks, spam/parked-page rate | Prevents overinvestment in noisy hosts. citeturn26view0turn29view2 |

### Implementation considerations

At large scale, page-level graph scoring is often too expensive to recompute continuously. A better engineering compromise is to compute **host-level PageRank-like priors globally**, **section/path-level aggregates nightly**, and **page/link-level LTR online** from cheap features. This respects Mercator’s emphasis on bounded-memory disk-backed data structures while keeping online decisions tractable. citeturn30view5

For dynamic or JavaScript-heavy sites, do not run a headless browser indiscriminately. Browser fetches should be gated by host policy, page-type predictions, language/topic likelihood, and historical value. Crawlee and Katana are particularly useful as **specialized fetch modes** rather than as the universal worker backend. citeturn25view0turn26view0

### Evaluation metrics and datasets

For link-importance ranking, the best metrics are **success@k** and **NDCG/ERR-style ranking metrics**, measured over the URLs selected from the crawl frontier and labeled by eventual topical utility. Learning-to-rank literature is directly relevant here. citeturn10search2turn21search3turn21search15

Useful datasets and sources include **ClueWeb12**, **ClueWeb22**, **GOV2**, and **TREC** tasks; ClueWeb22 is especially valuable because it includes raw HTML, cleaned text, parsed structure, visual information, and inlink data-like rich page information. citeturn22search0turn22search1turn23search2turn23search20turn22search12

A good offline experiment is: build a candidate frontier from a corpus graph, label URLs by whether they lead to relevant pages within one to three hops, then compare **PageRank prior alone**, **context heuristics**, and **LambdaMART fusion** on harvest rate and unique relevant pages found per 1,000 fetches.

## Topic relevance and noise detection

Topic relevance is the core focused-crawling objective: maximize the rate at which fetched pages are on-topic or lead into on-topic regions. The literature shows three complementary families: **lexical retrieval**, **supervised classification**, and **semantic representation learning**. In practice, the highest-yield system is a **cascade**: rules and BM25 first, then a stronger classifier, then embeddings for lexical-mismatch recovery. citeturn30view3turn12search0turn31view0turn30view12turn13search11

### Architecture diagram

```mermaid
flowchart LR
    HTML[Fetched HTML] --> Boiler[Boilerplate removal]
    Boiler --> Text[Clean text and blocks]
    HTML --> LinkCtx[Anchor and DOM context]
    Text --> Lexical[Keyword / TF-IDF / BM25]
    Text --> Classifier[Supervised topic classifier]
    Text --> Embed[Embedding model]
    LinkCtx --> Features[Context features]
    Lexical --> Fusion[Fused relevance score]
    Classifier --> Fusion
    Embed --> Fusion
    Features --> Fusion
    Fusion --> Decision[Accept, defer, or drop]
```

### Candidate relevance models

| Method | Strengths | Weaknesses | Recommended role |
|---|---|---|---|
| **Keyword / rules** | Fast, transparent, strong when topic vocabulary is stable | Brittle to paraphrase and polysemy | Seed expansion, first-pass filters |
| **TF-IDF / BM25** | Excellent lexical baseline; robust and cheap; still highly competitive out of domain. citeturn12search0turn13search5 | Misses semantic paraphrase | Primary online lexical score |
| **Supervised classifiers** | Usually best cost/quality tradeoff once labels exist | Need labels and drift monitoring | Main topical accept/reject model |
| **Transformer classifiers** | Strong semantic generalization; BERT fine-tunes well across tasks. citeturn31view0turn31view2 | More expensive; calibration matters | Deferred or second-stage scoring |
| **Semantic embeddings** | Efficient similarity search; SBERT reduces pairwise search cost dramatically compared with vanilla BERT. citeturn30view12 | Can overgeneralize without lexical anchors | Recall booster; cluster/diversity control |
| **Topic models such as LDA** | Good for corpus exploration and latent-topic summaries. citeturn30view13 | Weaker for fine-grained online decisions | Weak labeling, diagnostics, diversity quotas |
| **Hybrid lexical + semantic** | Best production pattern; now explicitly supported in OpenSearch semantic/hybrid tooling. citeturn13search3turn13search10turn13search11 | More moving parts | Recommended production design |

A recommended fusion formula is:

```text
relevance(url) =
  0.40 * bm25(clean_text, topic_profile)
+ 0.25 * classifier_prob(clean_text)
+ 0.15 * embedding_similarity(clean_text, topic_seeds)
+ 0.10 * anchor_context_similarity(parent_anchor, topic_profile)
+ 0.10 * path_section_prior(url_path, host_history)
```

This weighting is a recommended starting point, not a literature constant.

### Noise detection techniques

Noise should be suppressed at three levels: **URL-level**, **DOM/content-level**, and **site/host-level**.

At content level, boilerplate-removal research found that surprisingly shallow features can achieve near-perfect accuracy on identifying main content vs short navigational boilerplate. CETR showed that simple tag-ratio profiles can locate content/non-content regions from HTML structure alone. These methods are powerful because they are cheap enough to run on every page before expensive semantic scoring. citeturn30view9turn30view10

At URL level, modern crawler tools reinforce long-standing practical heuristics: collapse or ignore exploding query parameters when appropriate, bucket similar-looking paths such as `/user/123` versus `/user/456`, and detect recurring page types such as captcha, errors, or parked pages. Katana exposes explicit controls for query-parameter ignoring, similar-URL filtering, and page-type filtering, which are directly useful as crawler-engine heuristics even if the engine itself is custom. citeturn26view0

At host level, maintain rolling statistics for **yield**: topical hit rate, duplicate rate, redirect rate, robots denial rate, error rate, and parked/captcha frequency. A host that consistently produces low-value or blocked pages should be down-weighted even if its local graph centrality is high. This is an engineering inference supported by frontier, politeness, and retry/state designs in Heritrix, Nutch, and Scrapy. citeturn29view2turn36view0turn37view1

### Necessary metadata

For reliable relevance and noise decisions, persist at least the following metadata per URL or page record:

| Metadata | Purpose |
|---|---|
| Canonicalized URL, host, registrable domain, path tokens | Normalization and host accounting |
| Discovery source and parent URL | Link-context attribution |
| Anchor text and local DOM context | Predictive relevance features citeturn32search1turn30view3 |
| Fetch timestamps, latency, status, retries, redirect chain | Cost/freshness modeling citeturn36view0turn29view2 |
| Content hash, shingles, simhash/minhash signatures | Deduplication citeturn30view8turn30view7 |
| Clean text, block-level text, language, MIME type | Relevance scoring and filtering |
| Boilerplate/content segmentation features | Noise suppression citeturn30view9turn30view10 |
| Topic-model/classifier scores and calibration | Continuous monitoring |
| Robots/sitemap/crawl-delay observations | Compliance and scheduling citeturn29view3turn29view2 |

### Evaluation metrics and datasets

For relevance/noise, measure **precision, recall, F1, PR-AUC**, and especially **harvest rate**: the proportion of fetched pages that are relevant. Focused-crawling work explicitly treats the key objective as collecting as many relevant pages as possible while avoiding irrelevant ones. citeturn30view14turn30view3

For datasets, use a mix of **ClueWeb12/22** and **Common Crawl** for realism, plus topic-specific weak labels from curated seed sets. Common Crawl stores data in WARC and provides a practical source for large-scale crawl experiments. citeturn22search6turn22search10turn27search1

## Duplicate detection and recrawl scheduling

Duplicate management and scheduling are best treated together, because duplicate families distort both **coverage** and **freshness**. Google’s near-duplicate work observed that when a newly crawled page is a near-duplicate, its outgoing links are also likely to be duplicates of already explored neighborhoods; ignoring those pages therefore saves bandwidth, storage, host load, and index quality. citeturn30view7

### Architecture diagram

```mermaid
flowchart LR
    Fetch[Fetch result] --> Canon[Canonicalization]
    Canon --> Exact[Exact duplicate hash]
    Canon --> NearDup[Shingles / MinHash / SimHash]
    Exact --> State[Duplicate clusters and signatures]
    NearDup --> State
    State --> Frontier[Frontier suppress / merge]
    History[Change history] --> Fresh[Recrawl estimator]
    State --> Fresh
    Fresh --> Schedule[Next-fetch time]
    Schedule --> Frontier
```

### Duplicate-detection algorithms

| Method | Strengths | Weaknesses | Recommended role |
|---|---|---|---|
| **Exact hash** | Fast, cheapest first filter | Misses formatting/template changes | Always-on first pass |
| **Shingling + resemblance/containment** | Classic, principled near-duplicate measure for documents. citeturn30view8 | Pairwise comparisons expensive without sketching | Offline or cluster-level reference signal |
| **MinHash / sketching** | Efficient Jaccard approximation from shingles. citeturn30view8turn15search0 | Less direct for cosine-like similarity | Large-scale candidate generation |
| **SimHash** | Very compact; shown by Google to be practical at web scale for 8B-page repositories. citeturn30view7turn15search0 | Sensitive to feature engineering and thresholding | Primary large-scale online near-dup check |
| **Cluster-level canonicalization** | Group URLs/pages that map to one content family | Needs stable canonical keys | Strong cost-saving add-on |

A proven practical pattern is:

1. Canonicalize the URL.
2. Exact-hash the normalized body.
3. Compute SimHash on cleaned main content.
4. Optionally compute shingles/MinHash for high-value or ambiguous pages.
5. Cluster duplicates and propagate suppression to outgoing-link expansion policy.

### Scheduling and frontier strategy

The URL frontier literature is unambiguous: scheduling is constrained by both **priority** and **politeness**. The IR book’s front-queue/back-queue design remains one of the clearest production-ready abstractions: front queues represent priority, back queues enforce host politeness, and a heap keyed by next-allowed-fetch time prevents bursts to the same host. It explicitly recommends combining page quality with change rate, because rapidly changing spam pages are not necessarily worth recrawling. citeturn29view1

Heritrix operationalizes the same logic with configurable `delayFactor`, `minDelayMs`, `maxDelayMs`, retry delays, max retries, and bandwidth limits, while ensuring only one URI from a host is processed at a time. citeturn29view2

Scrapy shows the lower-level mechanics of an overridable scheduler with priority queues and duplicate filtering; for a given crawl, it uses priority-queue structures with one internal queue per priority value and a configurable duplicate filter. citeturn37view1turn37view2turn37view4turn37view5

StormCrawler and URLFrontier show the modern distributed pattern: separate the web frontier from worker processes, with explicit API calls for next URLs, processed-item updates, crawl-rate changes, active-host lists, and statistics. citeturn29view0turn29view3

### Recommended scheduling formula

A practical scheduling score for URL `u` is:

```text
priority(u) =
  host_budget(host(u))
* politeness_feasible(u)
* freshness_need(u)
* [
    0.35 * importance(u)
  + 0.35 * relevance(u)
  + 0.10 * exploration_bonus(u)
  + 0.10 * change_likelihood(u)
  - 0.10 * duplicate_risk(u)
  - 0.10 * noise_risk(u)
  ]
```

And the next recrawl time can be estimated as:

```text
next_fetch(u) = now + f(estimated_change_interval(u), host_pressure, recent_yield, SLA)
```

This is a recommended engineering policy grounded in Cho and Garcia-Molina’s freshness framing, not a direct quotation. Their work formalized freshness and age metrics and studied refresh policies under resource constraints. citeturn30view6

### Recrawl policy choices

| Policy | When it works | Weakness |
|---|---|---|
| **Uniform recrawl** | Simple baseline | Wastes budget on static pages |
| **Age/freshness-optimized recrawl** | Good when change rates can be estimated | Needs robust update modeling citeturn30view6 |
| **Host-level SLA budgeting** | Good for topic portals and known sources | Can miss emerging sites |
| **Yield-adaptive recrawl** | Strong for topic-focused engines | Needs stable host statistics |
| **Event-sensitive recrawl** | Strong for news/trending topics | Requires temporal signals and drift handling |

### Evaluation metrics and datasets

Use **freshness**, **average age**, **stale fraction**, **requests per fresh relevant page**, **duplicate suppression rate**, and **unique relevant pages per unit bandwidth**. Cho and Garcia-Molina explicitly formalized freshness/age for incremental crawling, and those definitions remain the right basis for evaluation. citeturn30view6

ClueWeb and Common Crawl are suitable for offline scheduling simulation; WARC is the right archival/exchange format for storing fetched content and request/response control information. ISO 28500 defines WARC as storing payload content plus control information from protocols such as HTTP, DNS, and FTP, plus arbitrary linked metadata. citeturn22search1turn22search6turn27search1

## Online learning and feedback loops

A crawler that never updates its judgments will drift. Topics evolve, site templates change, spam adapts, and relevant regions migrate. The strongest long-term design is an **online feedback loop** that continuously improves relevance scoring, link ranking, host trust priors, and recrawl policies using a mix of active learning, online ranking, and controlled exploration. citeturn30view15turn30view14turn21search3turn21search15turn21search19

### Architecture diagram

```mermaid
flowchart LR
    Crawl[Crawl outcomes] --> Logs[Outcome logs and features]
    Logs --> Labeler[Human and weak-label pipeline]
    Logs --> Trainer[Incremental model training]
    Labeler --> Trainer
    Trainer --> Ranker[Updated relevance and importance models]
    Ranker --> Frontier[Frontier scoring]
    Frontier --> Explore[Bandit exploration policy]
    Explore --> Crawl
```

### Candidate feedback strategies

| Strategy | Strengths | Weaknesses | Good use |
|---|---|---|---|
| **Active learning** | Maximizes labeling efficiency by querying uncertain/high-value examples. citeturn30view15 | Needs annotation workflow | Topic classifier improvement |
| **Incremental / periodic model refresh** | Operationally simple | Can lag behind drift | Most production deployments |
| **Reinforcement learning** | Optimizes long-term crawl-path value rather than myopic page relevance. Focused crawling via RL has shown improved efficiency in selecting profitable links over the long run. citeturn30view14turn20search0 | Harder state/action design; riskier to productionize | Frontier-policy research or limited deployment |
| **Contextual bandits** | Balances exploitation and exploration with partial feedback | Assumptions can be fragile | Host/section exploration budgeting |
| **Online learning to rank** | Directly updates ranking under top-k or click-like feedback. citeturn21search3turn21search15turn21search19 | Requires careful feedback design | Re-ranking frontier candidates |

### What to label

The most valuable labels are not generic page labels; they are **decision-support labels**. Recommended label types:

| Label | Why it matters |
|---|---|
| **Is page on-topic?** | Primary relevance target |
| **Did this page lead to relevant descendants within 1–3 hops?** | Trains path-aware link importance |
| **Is this page mostly boilerplate/noise?** | Improves content extraction and discard policies |
| **Is this host trustworthy/high-yield?** | Improves host priors and budget allocation |
| **Is this a duplicate family representative?** | Improves dedup cluster decisions |
| **Should this page be recrawled sooner/later?** | Calibrates freshness model |

Weak labels can come from seed exemplars, lexical matches, curated site lists, or downstream user interactions with the resulting search/index products. Human labeling should focus on **high-uncertainty**, **high-frontier-centrality**, and **high-cost** pages—exactly the active-learning regime where marginal label value is highest. citeturn30view15

### Implementation considerations

Use a two-speed training loop:

- **Fast loop** every few hours or daily for calibration layers, host priors, and threshold tuning.
- **Slow loop** weekly for retraining heavier classifiers, embeddings, and ranking ensembles.

For safety and stability, deploy online learning behind **guardrails**: minimum exploration quotas, per-host caps, and shadow evaluation against a frozen baseline. RL-based systems for focused crawling are promising, but their reward design should explicitly include duplicate penalties, host politeness violations, and stale-page costs, not just immediate relevance. citeturn30view14

### Evaluation metrics and experiments

Evaluate feedback loops with:

| Metric | Meaning |
|---|---|
| **Harvest rate uplift** | Gain in relevant fetched pages per budget unit |
| **Label efficiency** | Improvement per 100 human labels |
| **Time-to-adaptation** | How fast models recover after topic drift |
| **Exploration regret** | Cost of exploration relative to hindsight best policy |
| **Fresh relevant coverage** | Relevant pages found that are also current |

A strong experiment suite includes:

1. **Active-learning ablation**: uncertainty sampling vs random sampling for topic labels.
2. **Frontier-ranking ablation**: static BM25/LambdaMART vs online-updated ranker.
3. **Exploration test**: epsilon-greedy or contextual-bandit frontier slices versus pure exploitation.
4. **RL path test**: one-hop relevance scorer vs path-aware RL scorer on sparse-topic discovery. citeturn30view15turn30view14turn21search19

## Evaluation plan and phased roadmap

A rigorous evaluation program should separate **algorithm quality** from **systems efficiency**. Search-style crawler systems often look good on relevance alone while quietly failing on politeness, duplicate waste, or freshness. Public datasets and WARC-based replayable corpora make it possible to measure all four together: relevance, coverage, freshness, and cost. citeturn22search0turn22search1turn23search2turn22search6turn27search1

### Recommended benchmark stack

| Need | Recommended dataset/source | Why |
|---|---|---|
| Large web corpus for retrieval | **ClueWeb12** citeturn22search1 | Standard academic web benchmark with 733M English pages |
| Modern large-scale corpus with richer page signals | **ClueWeb22** citeturn23search2turn23search20 | Modern web distribution; raw HTML, cleaned text, structure, visual information |
| Government-domain partial web corpus | **GOV2** citeturn22search12 | Useful for domain-bound focused crawling experiments |
| Reproducible broad crawl source | **Common Crawl** WARC snapshots citeturn22search6turn22search10 | Real crawl artifacts and easy replay into pipelines |
| Shared evaluation tasks | **TREC** citeturn22search0 | Established IR measurement framework |

### Sample end-to-end experiments

| Experiment | Setup | Primary metrics | Success criterion |
|---|---|---|---|
| **Focused discovery baseline** | Seeds + BM25 + dupefilter + host politeness | harvest rate, precision@1000, unique relevant URLs | Establish stable baseline |
| **Importance fusion** | Add PageRank/HITS priors and LambdaMART | NDCG on frontier candidates, coverage gain | Clear gain over lexical-only baseline |
| **Noise suppression** | Add boilerplate removal + URL-noise filters | false-fetch rate, content density, cost per relevant page | Reduced waste without coverage loss |
| **Near-duplicate suppression** | Exact hash vs SimHash vs MinHash stack | duplicate rate, storage saved, yield preserved | Major bandwidth/storage savings |
| **Recrawl optimization** | Uniform vs freshness-aware policy | freshness, average age, stale fraction | Better freshness under same budget |
| **Online learning** | Random labeling vs active learning | label efficiency, harvest uplift over time | Faster improvement with same labeling budget |

### Phased roadmap

#### Phase alpha

Build a single-topic, single-language crawler with seed URLs, canonicalization, exact duplicate hashing, BM25 relevance, host politeness, and a basic score field in the frontier. Scrapy or StormCrawler are both workable; Scrapy is usually faster for initial model iteration, while StormCrawler is better if a distributed topology is certain from day one. citeturn38view0turn29view3

**Milestone:** stable crawl loop with replayable WARC/HTML storage, measurable harvest rate, and no major politeness failures.  
**Typical team:** 2–3 engineers, 1 applied scientist.  
**Main risk:** overfitting to toy topics and underestimating storage/frontier state growth.

#### Phase beta

Add boilerplate removal, SimHash/near-duplicate clustering, host statistics, and supervised topic classification. Introduce an external frontier service or at least a clearly separated frontier module so that scheduling logic is not embedded inside fetch workers. citeturn30view9turn30view10turn30view7turn29view0

**Milestone:** duplicate-aware focused crawling with per-host yield dashboards and offline evaluation on ClueWeb/Common Crawl subsets.  
**Typical team:** 4–6 engineers, 1–2 applied scientists, part-time data labeling support.  
**Main risk:** insufficient metadata capture for later learning.

#### Phase gamma

Deploy learned link ranking with LambdaMART or equivalent, add topic-sensitive graph priors, and implement freshness-aware recrawl based on observed change patterns and host SLAs. Nutch’s score/fetch metadata and the classical frontier design are good references for required state. citeturn10search2turn9search13turn36view0turn29view1

**Milestone:** material improvement in unique relevant fresh pages per bandwidth unit.  
**Typical team:** 6–8 engineers, 2 applied scientists, SRE support.  
**Main risk:** model complexity outruns observability.

#### Phase delta

Add active learning, online ranking adjustments, and limited exploration using contextual bandits or RL in carefully sandboxed frontier slices. Keep a frozen baseline and run shadow-mode comparisons continuously. citeturn30view15turn30view14turn21search19

**Milestone:** demonstrable faster adaptation to topic drift without compliance regressions.  
**Typical team:** 8–10 engineers, 2–3 scientists, annotation ops and SRE.  
**Main risk:** unstable policies and hard-to-debug regressions.

### Recommended next steps

The strongest next steps are:

| Priority | Next step | Why |
|---|---|---|
| **Highest** | Build the metadata schema first | Most crawler projects fail later because fetch history, anchor context, and duplicate signatures were not persisted early enough. citeturn36view0turn30view7 |
| **Highest** | Keep the frontier as a distinct service/interface | It enables scaling, A/B testing, and language-agnostic fetchers. citeturn29view0turn29view1 |
| **High** | Start with BM25 + boilerplate removal + SimHash before deep models | This gives the best early cost/benefit ratio. citeturn12search0turn30view9turn30view10turn30view7 |
| **High** | Add host-level yield dashboards and freshness dashboards from day one | They are required to prevent silent waste. citeturn30view6turn29view2 |
| **Medium** | Introduce LambdaMART before GNNs | Learning-to-rank is easier to operate and usually wins first. citeturn10search2 |
| **Medium** | Use browser-based crawling only on gated hosts/pages | It controls cost and operational risk. citeturn25view0turn26view0 |

### Open questions and limitations

Public documentation from Google, Bing, and Alibaba Cloud is valuable for **operational signals and external controls**, but it does not disclose the internal scoring or scheduling details of their production search crawlers. Accordingly, sections on industrial methods above rely primarily on classic public papers, framework documentation, and high-confidence engineering inference rather than undisclosed commercial internals. citeturn8search12turn5search11turn5search15turn8search21turn8search1

The exact best weighting between importance, relevance, freshness, and exploration depends heavily on the target domain mix, languages, and whether the engine is news-like, archival, enterprise, or broad-web. The roadmap and formulas above are therefore **recommended starting points**, not fixed universal constants.