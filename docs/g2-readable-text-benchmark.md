# G2 Readable Text Benchmark

This benchmark evaluates the G2 page-quality inputs with the raw Dragnet HTML and
the official corrected text. It is deliberately separate from the template-tree
codec benchmark: no synthetic DOM slots, LLM, network access, or topic profile is
used.

## Scope

The primary gold is the text before Dragnet's `!@#$%^&*()  COMMENTS` marker
(article/content). A second diagnostic score compares the same prediction with
article plus comments. The second score is not a failure when comments are
omitted: `readable_text_preview` currently documents comments and utility blocks
as template noise.

The benchmark reports:

- pooled and macro token precision, recall, F1, unique-token F1, character P/R/F1;
- normalized exact match, token ROUGE-L, sequence similarity, missing-token rate,
  unmatched/noise-token rate, and predicted/gold length ratio;
- empty output and raw-HTML fallback rates;
- split, language, corrected-text length, and HTML-size slices;
- p50/p95 extraction and readability-signal cost, pages/sec, and MB/sec;
- positive-page readability coverage (Dragnet has no labeled negative pages);
- deterministic quality/reward probes for clean, noisy, noise-only, duplicate,
  hub-credit, malformed-evidence, and layout-class cases.

Because Dragnet does not contain topic labels, downstream discovery gain, fetch
cost, or duplicate pairs, it cannot validate the full frontier reward. Those
limits are stated in every JSON report and the synthetic probes only check reward
algebra and ordering invariants.

## Reproduction

The local artifact is expected at `.artifacts/codec-benchmark/dragnet_data`.
If it is absent, obtain `seomoz/dragnet_data` using the proxy documented in
`docs/codec-dataset-benchmark.md`.

```bash
rtk python3 scripts/benchmark_g2_readable_text.py \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --split both --limit 100 --reward-probe-limit 12 \
  --output .artifacts/g2-benchmark/readable-text-report.json
```

Use `--all` for the complete official train/test manifests and
`--include-rows` when page-level evidence is needed.

## 2026-07-14 baseline

The reproducible before-fix sample report is
`.artifacts/g2-benchmark/readable-text-before-fix.json` (train/test, 100 pages
each, 200 evaluated pages). The official test-manifest baseline is retained at
`.artifacts/g2-benchmark/readable-text-baseline.json` (415 requested, 412
evaluated before the encoding-repair retry). The table below is the 200-page
sample so that the initial diagnosis remains stable:

| Measure | Result |
| --- | ---: |
| article token precision / recall / F1 | 0.288 / 0.884 / 0.435 |
| article+comments token precision / recall / F1 | 0.389 / 0.675 / 0.494 |
| raw HTML fallback | 8.0% |
| empty output | 0.0% (fallback masks these failures) |
| positive-page readable coverage | 92.0% |
| extraction + signal throughput | 95.4 pages/s, 6.50 MB/s |
| reward algebra branches | 100% (hub, duplicate, malformed evidence) |
| sidebar layout-class clean-page invariant | 0/12 (known failure) |

The high recall and low precision are not a contradiction: the current parser
usually retains the labeled article but also retains large navigation, script,
recommendation, and utility regions. The eight percent fallback rate is more
severe: when all visible nodes are skipped, `readable_text_preview` returns the
original HTML string, allowing tag names and attributes to enter topic scoring.
The layout probe also shows that applying the `sidebar` suppression token to a
`body` layout class can suppress an otherwise clean article.

The benchmark emits machine-readable improvement records. The baseline's P0
items are to make empty HTML parsing explicit (never return raw HTML as readable
text) and to scope template-attribute suppression away from `html`/`body` layout
containers. P1 items are block-density/boilerplate suppression and threshold
calibration by length/layout slices. A project-owned, time-split crawl replay
set remains necessary to validate topic relevance and frontier utility reward.

After the fail-closed raw-HTML and root-layout attribute-scope changes, the same official 415-page test run is
`.artifacts/g2-benchmark/readable-text-after-fix.json`. Raw-HTML fallback falls
from 5.34% to 0%; all 415 pages evaluate, with 0.72% requiring replacement
decoding for surrogate-escaped bytes. Article token precision/recall/F1 becomes
0.482/0.730/0.581. The lower recall is expected: returning raw markup had been
counting script and attribute tokens that happened to overlap the gold. The
root-layout scope probe is fixed in the current runtime. The complete
train+test report is `.artifacts/g2-benchmark/readable-text-full-after-fix.json`:
1,381/1,381 pages, article P/R/F1 `0.489/0.749/0.592`, raw fallback `0`,
positive readable coverage `99.49%`, surrogate handling `0.80%`, zero replacement
retry, and 80.0 pages/s (5.70 MB/s). All 48 quality/reward probe sets pass, including hub credit, duplicate
override, malformed evidence, and layout-class protection. The latest runtime
revision preserves surrogate-escaped bytes for hashing and reports an explicit
`surrogateescape-preserved` diagnostic: 11/1,381 pages (0.80%) used that path,
zero required replacement retry, and throughput is 80.0 pages/s (5.70 MB/s).
The remaining priorities are boilerplate precision/block-density and recall
calibration; a project-owned crawl replay gold set is still needed for topic
relevance and frontier utility.

The full-report slices make the P1 target concrete. Pages with fewer than 50
gold tokens have token P/R/F1 `0.049/0.975/0.093` and an 88.5% unmatched-token
rate; 50--199-token pages are `0.203/0.976/0.336` with a 69.3% unmatched-token
rate. Pages with 200--799 tokens reach F1 0.606, while pages with at least 800
tokens reach precision 0.657 but recall falls to 0.620. Short and medium pages
therefore need stronger block selection and long pages need recall-oriented
boundary handling; a single global readability threshold will not optimize all
four slices.
