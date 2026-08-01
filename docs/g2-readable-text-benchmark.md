# G2 Readable Text Benchmark

This benchmark measures the readable-text and page-quality inputs used by G2 against Dragnet raw HTML and corrected text. It is deterministic and does not use an LLM, network access, topic profile, or template-tree codec.

## Data

Use `seomoz/dragnet_data` under `.artifacts/codec-benchmark/dragnet_data`. The primary gold is the text before Dragnet's `!@#$%^&*()  COMMENTS` marker; article-plus-comments is reported only as a diagnostic because comments and utility blocks are intentionally treated as template noise.

Third-party data and generated JSON reports are gitignored. Record the upstream revision or dataset fingerprint with any published result.

## Reproduction

```bash
python3 scripts/benchmark_g2_readable_text.py \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --split both --limit 100 --reward-probe-limit 12 \
  --output .artifacts/g2-benchmark/readable-text-report.json
```

Use `--all` for the complete official manifests and `--include-rows` only when page-level evidence is needed.

## Metrics

- pooled/macro token precision, recall and F1; character and unique-token scores
- exact match, ROUGE-L, sequence similarity, missing/noise rates and length ratio
- empty output and raw-HTML fallback rates
- split/language/size slices and extraction throughput
- positive-page readability coverage
- deterministic reward probes for clean, noisy, duplicate, hub-credit, malformed-evidence and layout-class cases

Dragnet has no topic labels, negative pages, duplicate pairs or downstream crawl outcomes. Reward probes therefore validate algebra and ordering only; they do not prove frontier utility.

## Current Result

The current complete train+test report is `.artifacts/g2-benchmark/readable-text-full-after-fix.json`:

| Measure | Result |
|---|---:|
| evaluated pages | 1,381 / 1,381 |
| article token precision / recall / F1 | 0.489 / 0.749 / 0.592 |
| raw-HTML fallback | 0 |
| positive readable coverage | 99.49% |
| surrogateescape-preserved path | 11 pages (0.80%) |
| replacement retry | 0 |
| throughput | 80.0 pages/s, 5.70 MB/s |
| deterministic quality/reward probes | 48 / 48 passed |

The important correction is fail-closed readable extraction: empty parsing never returns raw markup, and root layout classes no longer suppress a clean article merely because `html`/`body` contains a sidebar-like token.

## Limitations

Precision remains poor on short pages: pages below 50 gold tokens have F1 0.093 and an 88.5% unmatched-token rate; 50-199-token pages have F1 0.336. Pages with at least 800 tokens reach precision 0.657 but recall falls to 0.620. A single global threshold will not optimize every length slice.

Remaining work is block-density/boilerplate precision and long-page boundary recall. A project-owned, time-split crawl replay set is still required to measure topic relevance and actual frontier reward.
