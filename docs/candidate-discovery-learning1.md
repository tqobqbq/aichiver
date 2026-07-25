# Candidate Discovery Learning

最后更新：2026-07-24

本文是当前实现的运行契约。主题相关性只读取来源页面的可见 anchor 文本、
可见上下文和有限 DOM 结构；URL 仍由抓取层保存和规范化，但不进入主题词、
规则分、FTRL 特征或 term mining。

## 流程

```text
source HTML captured
  -> readable page_topic_score (正文 + 当前词表)
  -> extract a[href] + embedded resource candidates
  -> simple DOM text/context extraction
       (skip script/style/noscript/template and non-body head/title)
  -> URL safety/identity gate and canonical de-duplication
  -> visible-link rule score + DOM discovery score
  -> visible DOM/text hashed FTRL prediction + confidence attenuation
  -> probability admission into get_urls + pre-insert durable-history snapshot
  -> partition trainable anchors by hard priority:
       EXISTING_UNFETCHED > NEW > EXISTING_FETCHED
  -> draw once for the highest non-empty class; rejection never falls through
  -> at most one admitted HTML candidate enters fast-feedback
  -> pending prediction snapshot is registered before the lane id is published
  -> fetch attempt token + feature vector + served prediction stay paired
  -> successful HTML fetch -> page_topic_score -> shaped reward -> FTRL update
```

The safety/identity gate may use protocol, credentials, local-address, malformed
encoding, canonicalization, tracking/session cleanup, request routing and resource
handling. Path/query policy gates are independent crawl-safety decisions; their
reasons never become a topic penalty or model feature. A URL rewrite therefore
cannot change a scored link's visible evidence.

## Evidence Contract

`UrlCandidate` contains the fetch identity and a separate `LinkDomContext`:

- normalized anchor node text;
- surrounding text from the nearest meaningful DOM container and siblings;
- region bucket (`main`, `article`, `nav`, `aside`, `footer`, `comment`, `related`, ...);
- bounded ancestor tag path;
- container tag, link position, link-count bucket and text-length bucket.

The parser deliberately does not inspect `hidden`, `aria-hidden`, CSS, computed
style, `title`, `aria-label`, `rel`, `data-*`, href text, host, path or query text.
Class/id/role values are reduced to a finite layout-region bucket; raw attribute
tokens are never hashed or mined as vocabulary.

The hashed feature vector uses recoverable high-bit namespaces and contains only:

```text
anchor/context-left/context-right/context word, phrase and 2-6 grapheme n-gram,
generic context when the anchor cannot be located,
dom_region, bounded tag-only dom_path, container_tag,
link_position, container_link_count, container_text_length,
anchor/context presence and length buckets,
source_topic_bucket, approved-term signals and bounded structure-text interactions
```

Each text channel has separate word/phrase/ngram budgets and deterministic
channel/stratum-salted bottom-k sampling. The high three bits identify the
`structure`, `anchor`, left/right/generic `context`, `lexicon` or `interaction`
namespace without changing the sparse integer-tuple persistence shape.

For fixed DOM and visible text, changing scheme, host, path, query, fragment,
suffix, title, aria-label or rel leaves the rule score, feature vector and
confidence-weighted priority unchanged.

## Scoring And Confidence

The deterministic rule score is the sum of visible anchor/context term matches,
approved-term matches, DOM region bonuses/penalties and the source-page prior.
Discovery value is also DOM-only. No `/article/`, `/thread/`, `/tag/`, suffix or
same-domain bonus exists.

The FTRL model returns:

```text
expected_reward       # 0.5 before training
confidence             # exactly 0 before training
estimated_accuracy     # 0 until there is supported evidence
evidence_count
feature_coverage
```

Priority fusion is:

```text
priority = clamp(rule_score
                 + (expected_reward - 0.5) * confidence * ml_priority_scale)
uncertainty_score = round((1 - confidence) * 100)
```

Confidence is based on prequential outcomes, feature observation counts and
per-namespace coverage. A high-frequency structural feature cannot make a mostly
unseen text context look familiar. WAFT stores weights and global prequential
state; a versioned calibration sidecar stores prediction-time reward and direction
bins. The sidecar is bound to the feature schema, update count and exact WAFT
SHA-256 digest, and fails closed on mismatch. Rule strength does not lower model
uncertainty: a cold model reports confidence 0 and uncertainty 100 even when a
deterministic topic rule matches strongly.

## Fast-Feedback Selection

Fast-feedback history is scheduling metadata, not model evidence. Immediately
before a URL batch is inserted, the URL pool records whether each canonical
identity already has a durable `get_urls` row and whether that row has ever
succeeded. This produces three classes:

1. `EXISTING_UNFETCHED`: the row existed and `last_success_at` was null;
2. `NEW`: no durable row existed before this batch;
3. `EXISTING_FETCHED`: the row existed and `last_success_at` was non-null.

Only admitted, accepted `a[href]` candidates with a positive persisted URL id
and a non-empty feature vector are trainable. The selector chooses the highest
non-empty trainable class in the strict order above, reads one immutable
probability snapshot, and makes exactly one gate draw for that class. A rejected
draw ends the page decision; it never falls through to a lower class. Candidates
inside the winning class use the bounded weighted reservoir, and the entire
source page can publish at most one ticket.

The three probabilities are independent runtime policy values. The
`GET /api/frontier/fast-feedback-policy` endpoint reads them, while
`PATCH /api/frontier/fast-feedback-policy` atomically replaces the merged
generation snapshot. One page observes one complete generation—never a mixture
of old and new class probabilities—and its decision diagnostics retain that
generation. Updating this sampling policy does not rebuild or update FTRL. This
controller is intentionally process-local and volatile; the API response reports
`scope=single_process_memory` and `persistent=false`. It does not broadcast to a
separate crawler process or survive restart.

## Labels And Training

There is one online training path. A candidate is eligible only when all of the
following hold:

1. It was selected for fast-feedback and the same attempt token still owns its
   pending feature vector and served prediction snapshot.
2. The fetch succeeded and the response is HTML.
3. The captured readable body produced an integer `page_topic_score`.

The reward is the bounded combination of page topic score, readability quality
and relevant-child/hub credit. Failure, challenge, timeout, non-HTML responses,
pending misses and expired entries are discarded rather than turned into topic
negative labels. This prevents transport failures from teaching the relevance
model the wrong lesson.

The only label is the reward produced by the immediately fetched target tied to
that pending attempt. Historical capture rewards are not replayed onto newly
observed link contexts, and old/current predictions are never averaged into a
pseudo-label. Discovery, history classification, probability rejection and ticket
publication alone perform no model update and add no calibration evidence.

## Term Mining

The offline content miner loads readable capture text and buckets pages by the
same `page_topic_score` thresholds. It never joins `ApexDomain`, reads host/path
text, or stores host evidence.

- Unicode word extraction handles Latin, Cyrillic, Greek and other spaced scripts.
- CJK/Japanese/Korean/Thai/Lao/Khmer/Myanmar runs produce bounded 2-8 grapheme
  n-grams with NFKC normalization and learned boundary evidence; online link
  features use the separate 2-6 range.
- Spaced scripts produce word unigrams and 2-3 word phrases; phrase/no-space
  candidates use length-normalized split PMI as internal cohesion evidence.
- Weighted log-odds uses one presence vote per document; raw occurrence counts
  remain diagnostic evidence only.
- Positive document frequency prevents repeated template occurrences on one page
  from masquerading as independent support; explicit positive/background document
  rates and document-rate lift reject terms that are common outside the topic.
- Each immutable URL/capture identity votes independently; page-body hashes do
  not merge captures. Human strong/irrelevant labels override rule buckets,
  while WEAK remains grey.
- Boundary entropy rejects fixed-context substrings in no-space scripts.
- A candidate needs positive support and positive contrast; grey-band pages are
  ignored.
- Two distinct low-overlap capture windows with stable positive log-odds normally
  establish `review_ready`; deterministic fixed folds are an explicit fallback
  only after a later high-overlap run. Rerunning the same semantic corpus/label
  manifest is idempotent.
- Every existing PENDING term receives a reason-coded qualified, missing or
  rejected outcome. `outside_top_k` is qualified evidence, never a negative run.
- Page-body SHA/SimHash and duplicate reward gates are intentionally absent.
- Only human `APPROVED` candidates enter the runtime profile; `REJECTED` terms do
  not automatically return.

The review API calls this same content miner. The former URL-path term miner no
longer exists, so there is one vocabulary source and no hidden path leakage.

## Persistence Boundaries

- `get_urls` stores URL identity and the latest operational scores only.
- Pending cache stores a short-lived visible feature vector, attempt token and
  served expected-reward/confidence snapshot; it stores no source-target edge or
  host profile.
- The process-local fast-feedback policy stores one immutable generation of the
  three class probabilities. A hot update swaps the whole snapshot atomically;
  it is sampling policy, not training data or durable site state.
- FTRL uses one `frontier-visible-dom-v1.waft` file. Its format and feature schema
  versions are checked before loading; calibration bins live in the digest-bound
  sidecar rather than being reconstructed after training.
- `TopicTermCandidate.evidence_json` stores document/occurrence frequencies,
  log-odds, boundary entropy and run history, never host coverage.

No site-type model, page-role model, long-term site adaptation or apex-specific
learning state is part of this path. DOM region buckets are local evidence, not a
site identity.
