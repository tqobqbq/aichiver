# G2 Readable Text Benchmark

This benchmark measures the readable-text and page-quality inputs used by G2 against Dragnet raw HTML and corrected text. It is deterministic and does not use an LLM, network access, topic profile, or template-tree codec.

## Data

Use `seomoz/dragnet_data` under `.artifacts/codec-benchmark/dragnet_data`. The primary gold is the text before Dragnet's `!@#$%^&*()  COMMENTS` marker; article-plus-comments is reported only as a diagnostic because comments and utility blocks are intentionally treated as template noise.

Third-party data and generated JSON reports are gitignored. When publishing results, record the upstream revision alongside the report. The report retains complete parameters and exact selected inputs without computing a second dataset identity.

The report stores each page once in `dataset.inputs[page_id]`, with its original `html` and `corrected_text`. `dataset.selection` records the ordered split/page pairs. A page shared by both splits reuses that input; conflicting content for the same page ID is rejected. JSON escaping preserves undecodable source bytes through UTF-8 surrogateescape.

## Reproduction

Run from the repository root so the module entry point can import `benchmarks`.

```bash
rtk proxy python3 -m scripts.benchmark_g2_readable_text \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --split both --limit 100 --seed 0 --reward-probe-limit 12 \
  --output .artifacts/g2-benchmark/readable-text-report.json
```

Use `--all` for the complete official manifests and `--include-rows` only when page-level evidence is needed.
`--seed` is an integer, defaulting to `0`. Selection shuffles sorted page IDs with this explicit seed; it does not hash page names or use a text seed.

## Metrics

- pooled/macro token precision, recall and F1; character and unique-token scores
- exact match, ROUGE-L, sequence similarity, missing/noise rates and length ratio
- empty output and raw-HTML fallback rates
- split/language/size slices and extraction throughput
- positive-page readability coverage
- deterministic reward probes for clean, noisy, duplicate, hub-credit, malformed-evidence and layout-class cases

Dragnet has no topic labels, negative pages, duplicate pairs or downstream crawl outcomes. Reward probes therefore validate algebra and ordering only; they do not prove frontier utility.

## Historical Result

The earlier complete train+test run recorded the figures below and named `.artifacts/g2-benchmark/readable-text-full-after-fix.json` as its report. That file is absent from the current workspace, so these are retained historical figures, not independently reverified results. They predate the input-record and integer-seed cleanup, and the complete corpus has not been rerun for the current implementation:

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

That historical run showed poor precision on short pages: pages below 50 gold tokens have F1 0.093 and an 88.5% unmatched-token rate; 50-199-token pages have F1 0.336. Pages with at least 800 tokens reach precision 0.657 but recall falls to 0.620. A single global threshold will not optimize every length slice.

Remaining work is block-density/boilerplate precision and long-page boundary recall. A project-owned, time-split crawl replay set is still required to measure topic relevance and actual frontier reward.
