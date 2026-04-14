# WebArchiver External Benchmarking and Roadmap Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Produce a deep research document that benchmarks WebArchiver’s target architecture against mature external systems across archiving/replay, iterative crawling/frontier, and AI rule/DSL/compiler systems, then turns those findings into layered improvement recommendations.

**Architecture:** Use the approved design spec as the contract, treat current code as reference only, and build one polished benchmark document in incremental passes: baseline and matrix first, then one capability line at a time, then cross-project synthesis, gap analysis, and a layered roadmap. Prioritize mature commercial or big-company products whenever their public material exposes enough architecture and workflow detail; when it does not, explicitly say coverage is partial and anchor the section on the strongest open-source systems instead.

**Tech Stack:** Markdown documentation, repository docs/code for internal context, WebSearch/WebFetch/Read for external research, Python 3.11 for lightweight verification snippets

---

## Scope Note

This workspace is not currently a git repository in this environment. Replace the usual commit steps with explicit checkpoint verification after each task. If the project is later moved under git, you can optionally commit after each task using the suggested message at the end of the task.

## File Structure

### Modified files

- `docs/competitive-benchmark-and-improvement-roadmap.md`
  - final architecture-heavy benchmark, comparison matrix, mechanism synthesis, WebArchiver gap analysis, and layered improvement roadmap

### Existing files to inspect during execution

- `README.md`
- `docs/architecture.md`
- `docs/crawler-engine.md`
- `docs/script-authoring.md`
- `docs/requirements-and-framework.md`
- `docs/superpowers/specs/2026-04-15-webarchiver-external-benchmark-design.md`
- `docs/external-project-comparison.md`
- `src/webarchiver/ai/providers/claude.py`
- `src/webarchiver/generated_workflow.py`
- `src/webarchiver/api/routes_generated_scripts.py`
- `src/webarchiver/api/routes_frontier.py`
- `scripts/system/baseline_script_base.py`
- `src/webarchiver/frontier_runner.py`

## Task 1: Reset the Benchmark Document Around the Approved Baseline

**Files:**
- Modify: `docs/competitive-benchmark-and-improvement-roadmap.md`
- Inspect: `docs/superpowers/specs/2026-04-15-webarchiver-external-benchmark-design.md`
- Inspect: `README.md`
- Inspect: `docs/requirements-and-framework.md`

- [ ] **Step 1: Run a heading verification script and confirm the current document is missing the approved structure**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "## 1. Research Goal and Baseline",
    "## 2. WebArchiver Target Architecture Summary",
    "## 3. Prioritized Comparison Matrix",
    "## 4. Capability Line A — Archiving / Snapshot / Replay",
    "## 5. Capability Line B — Iterative Crawling / Frontier / Scheduling",
    "## 6. Capability Line C — AI Generation / Rules / DSL / Compiler Systems",
    "## 7. Cross-Project Mechanism Synthesis",
    "## 8. WebArchiver Gap Analysis",
    "## 9. Layered Improvement Roadmap",
    "## 10. References",
]
missing = [item for item in required if item not in text]
assert not missing, missing
PY
```

Expected: FAIL with a list of missing headings.

- [ ] **Step 2: Replace the top of the document with the approved framing and numbered skeleton**

Write this markdown skeleton at the top of `docs/competitive-benchmark-and-improvement-roadmap.md` and keep the numbering exactly as shown:

```md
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

## 2. WebArchiver Target Architecture Summary

## 3. Prioritized Comparison Matrix

## 4. Capability Line A — Archiving / Snapshot / Replay

## 5. Capability Line B — Iterative Crawling / Frontier / Scheduling

## 6. Capability Line C — AI Generation / Rules / DSL / Compiler Systems

## 7. Cross-Project Mechanism Synthesis

## 8. WebArchiver Gap Analysis

## 9. Layered Improvement Roadmap

## 10. References
```

- [ ] **Step 3: Fill Sections 1 and 2 with the internal baseline before any external benchmarking**

Add these exact bullet anchors so later tasks can build on them:

```md
## 1. Research Goal and Baseline

- Analyze WebArchiver against its documented target architecture rather than the current incomplete implementation snapshot.
- Benchmark external systems across three capability lines: archiving/replay, frontier/scheduling, and AI generation / rules / DSL / compiler systems.
- Extract reusable mechanisms instead of treating any one external system as a template to copy wholesale.
- Favor mature commercial or big-company products when public material is concrete enough; otherwise say coverage is partial and rely on open-source systems for architecture depth.

## 2. WebArchiver Target Architecture Summary

- Script-driven archival crawler with a thin control plane and site-specialized execution logic.
- PostgreSQL plus artifact storage as the core persistence model.
- `crawl_frontier` as the iterative discovery and scheduling surface.
- `script_render(capture_id)` as the render surface.
- AI-assisted generation of site-specific logic with trial, review, and progressive trust.
- Current code is evidence of direction, not a ceiling on future design.
```

- [ ] **Step 4: Run the heading verification script again and confirm the skeleton now passes**

Run the same command from Step 1.

Expected: PASS with no output.

- [ ] **Step 5: Run a checkpoint script to confirm the document now contains the baseline framing**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
assert "documentation is the source of truth" in text
assert "Current code is evidence of direction, not a ceiling on future design." in text
print("checkpoint-ok", len(text.splitlines()))
PY
```

Expected: PASS and print `checkpoint-ok` with a non-zero line count.

Optional git commit if the workspace is under version control at execution time:

```bash
git add docs/competitive-benchmark-and-improvement-roadmap.md
git commit -m "docs: reset benchmark around approved baseline"
```

## Task 2: Build the Prioritized Source Queue and Comparison Matrix

**Files:**
- Modify: `docs/competitive-benchmark-and-improvement-roadmap.md`
- Inspect: `docs/external-project-comparison.md`

- [ ] **Step 1: Collect candidate systems using the exact search prompts below**

Use these search prompts as written and record only sources that expose real architecture, workflow, or operator detail:

```text
web archiving product architecture WARC WACZ replay crawler workflow
Wayback Machine Heritrix architecture browser crawling workflow
Apify request queue autoscaled pool architecture crawler platform
Google Search crawling scheduling recrawl budget paper architecture
Bing crawl budget scheduling architecture webmaster
Diffbot architecture automatic extraction classification workflow
Zyte automatic extraction browser api architecture
Firecrawl crawl map extract interact architecture docs
Crawl4AI deep crawling extraction strategy architecture
Airbyte declarative connectors manifest architecture validation runtime
wrapper induction semi-structured data extraction rules paper
constrained code generation intermediate representation sandbox execution paper
```

Success condition: a working shortlist of systems with enough detail to analyze, not a long unfiltered list.

- [ ] **Step 2: Write the comparison matrix in Section 3 with the exact columns below**

Insert this table header and then add one row per selected system:

```md
## 3. Prioritized Comparison Matrix

| Capability Line | System | Type | Public Detail | Priority | Why It Matters |
| --- | --- | --- | --- | --- | --- |
| A | Internet Archive / Heritrix ecosystem | product + open source | High | High | Mature archival workflow, replay and crawl-job controls |
| A | Browsertrix Cloud / browsertrix-crawler | product + open source | High | High | Browser-native archival capture, WARC/WACZ, QA and replay fidelity |
| A | ArchiveBox | open source | High | Medium | Multi-artifact evidence model and operator-friendly archive outputs |
| B | Apify Request Queue / AutoscaledPool / Actors | product | High | High | Mature queueing, autoscaling, actor runtime, and crawl workflow boundaries |
| B | Scrapy | open source | High | High | Clear engine/scheduler/downloader architecture and adaptive throttling |
| B | Apache Nutch | open source | High | Medium | Rich URL-state and batch crawl lifecycle |
| B | Apache StormCrawler | open source | High | Medium | Streaming crawl topology and observable pipeline stages |
| B | Google Search public papers | product + papers | Medium | Medium | Crawl-budget and scheduling ideas, even if system detail is incomplete |
| C | Diffbot | product | High | High | Mature automatic extraction product with classification and structured output workflow |
| C | Firecrawl | product + open source | High | High | Clean separation between map, crawl, extract, and interact surfaces |
| C | Zyte automatic extraction / browser products | product | Medium | Medium | Managed extraction and browser workflow design |
| C | Crawl4AI | open source | High | High | Separation of deep crawling, extraction strategy, and session strategy |
| C | Airbyte declarative sources | open source adjacent | High | Medium | Manifest-driven spec, validation, and controlled runtime pattern |
```

- [ ] **Step 3: Apply the priority rule aggressively instead of padding weak commercial coverage**

Use these exact decision rules while refining the matrix:

```text
- Keep a mature product first in a capability line only if public material shows concrete workflow, architecture, or operator boundaries.
- If a commercial system is mostly marketing copy after 10 minutes of research, drop it from the main narrative and keep it out of the matrix.
- If Google or Bing materials stay too high-level, keep them as context only and anchor the actual architecture analysis on Apify, Scrapy, Nutch, StormCrawler, and Crawl4AI.
- For the AI line, prefer Diffbot, Firecrawl, Zyte, Crawl4AI, and Airbyte-style declarative systems over generic LLM-agent projects.
```

- [ ] **Step 4: Verify the matrix covers all three capability lines and includes at least two high-priority systems in line C**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
for prefix in ["| A |", "| B |", "| C |"]:
    assert prefix in text, prefix
assert text.count("| C |") >= 4
assert text.count("| High | High |") >= 4
print("matrix-ok")
PY
```

Expected: PASS and print `matrix-ok`.

- [ ] **Step 5: Run a checkpoint script and confirm Section 3 is no longer empty**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
section = text.split("## 3. Prioritized Comparison Matrix", 1)[1].split("## 4. Capability Line A", 1)[0]
assert section.count("| ") >= 8
print("checkpoint-ok", section.count("\n"))
PY
```

Expected: PASS and print `checkpoint-ok` with a non-zero count.

Optional git commit if the workspace is under version control at execution time:

```bash
git add docs/competitive-benchmark-and-improvement-roadmap.md
git commit -m "docs: add benchmark source matrix"
```

## Task 3: Write Capability Line A — Archiving / Snapshot / Replay

**Files:**
- Modify: `docs/competitive-benchmark-and-improvement-roadmap.md`
- Inspect: `README.md`
- Inspect: `docs/architecture.md`
- Inspect: `docs/crawler-engine.md`

- [ ] **Step 1: Run a section verification script and confirm the Archiving section is still empty or incomplete**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 4.1 Mature product or ecosystem references",
    "### 4.2 Open-source architecture references",
    "### 4.3 Papers and methods",
    "### 4.4 Borrowable mechanisms for WebArchiver",
]
missing = [item for item in required if item not in text]
assert not missing, missing
PY
```

Expected: FAIL with missing subsection headings.

- [ ] **Step 2: Write the section using the exact subsection structure below**

Insert this structure under Section 4 and replace each bullet with evidence-backed analysis:

```md
## 4. Capability Line A — Archiving / Snapshot / Replay

### 4.1 Mature product or ecosystem references

- Internet Archive / Wayback Machine / Heritrix ecosystem
  - capture and replay workflow
  - crawl-job controls and operator model
  - evidence preservation vs access surface
- Browsertrix Cloud / Webrecorder ecosystem
  - browser-native archival workflow
  - WARC/WACZ orientation
  - replay QA and capture fidelity boundaries
- If a compliance-archiving product such as Pagefreezer does not expose concrete architecture after 10 minutes of research, omit it entirely instead of filling the section with marketing summaries.

### 4.2 Open-source architecture references

- ArchiveBox
- browsertrix-crawler
- Heritrix 3
- Brozzler + warcprox

For each system, cover:
- storage/evidence model
- replay architecture
- capture modalities
- operator workflow
- what is directly borrowable versus only conceptually useful

### 4.3 Papers and methods

Cover only papers or technical writeups that clarify:
- archival evidence formats such as WARC or WACZ
- replay fidelity boundaries
- browser-based archival QA or deduplication methods

### 4.4 Borrowable mechanisms for WebArchiver

- Keep a sharper boundary between raw archival evidence, derived structured outputs, and render surfaces.
- Decide whether WebArchiver should stay artifact-native or also add export-grade archival bundles such as WARC/WACZ.
- Strengthen replay-quality thinking around `script_render(capture_id)` without letting replay design erase the script-driven model.
- Borrow QA, dedupe, and browser-profile ideas where they improve fidelity.
```

- [ ] **Step 3: Make the narrative explicitly compare external replay models to WebArchiver’s `script_render(capture_id)` goal**

Use these exact comparison prompts while drafting the prose:

```text
- What does the external system treat as the archival truth: raw bytes, WARC records, browser capture bundles, or a mixed evidence set?
- How does it separate evidence from user-facing replay?
- What would map cleanly to WebArchiver’s artifact model?
- What would conflict with a script-driven render surface?
```

- [ ] **Step 4: Verify Section 4 contains the required subsections and named systems**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 4.1 Mature product or ecosystem references",
    "### 4.2 Open-source architecture references",
    "### 4.3 Papers and methods",
    "### 4.4 Borrowable mechanisms for WebArchiver",
    "ArchiveBox",
    "browsertrix",
    "Heritrix",
]
missing = [item for item in required if item not in text]
assert not missing, missing
print("archiving-section-ok")
PY
```

Expected: PASS and print `archiving-section-ok`.

- [ ] **Step 5: Run a checkpoint script and confirm the section is substantive**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
section = text.split("## 4. Capability Line A — Archiving / Snapshot / Replay", 1)[1].split("## 5. Capability Line B", 1)[0]
assert len(section.splitlines()) >= 40
print("checkpoint-ok", len(section.splitlines()))
PY
```

Expected: PASS and print `checkpoint-ok` with at least 40 lines.

Optional git commit if the workspace is under version control at execution time:

```bash
git add docs/competitive-benchmark-and-improvement-roadmap.md
git commit -m "docs: add archiving benchmark analysis"
```

## Task 4: Write Capability Line B — Iterative Crawling / Frontier / Scheduling

**Files:**
- Modify: `docs/competitive-benchmark-and-improvement-roadmap.md`
- Inspect: `docs/crawler-engine.md`
- Inspect: `src/webarchiver/frontier_runner.py`
- Inspect: `scripts/system/baseline_script_base.py`

- [ ] **Step 1: Run a section verification script and confirm the Frontier section is still empty or incomplete**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 5.1 Mature product or public-system references",
    "### 5.2 Open-source architecture references",
    "### 5.3 Papers and methods",
    "### 5.4 Borrowable mechanisms for WebArchiver",
]
missing = [item for item in required if item not in text]
assert not missing, missing
PY
```

Expected: FAIL with missing subsection headings.

- [ ] **Step 2: Write the section using the exact subsection structure below**

Insert this structure under Section 5 and replace each bullet with evidence-backed analysis:

```md
## 5. Capability Line B — Iterative Crawling / Frontier / Scheduling

### 5.1 Mature product or public-system references

- Apify platform
  - Request Queue
  - AutoscaledPool
  - Actors runtime
  - dataset and run lifecycle boundaries
- Google Search public papers and crawl-budget material
  - use only if the material exposes concrete scheduling ideas
  - if it stays too high-level, keep it as context rather than a primary architecture anchor
- If Bing public material is similarly high-level, mention it briefly or omit it.

### 5.2 Open-source architecture references

- Scrapy
- Apache Nutch
- Apache StormCrawler
- Crawl4AI deep crawling

For each system, cover:
- frontier or URL-state model
- scheduling and execution boundaries
- politeness / throttling / fairness
- retry and recrawl handling
- observability and operator controls

### 5.3 Papers and methods

Cover only papers or technical writeups that clarify:
- crawl-budget thinking
- recrawl scheduling
- adaptive politeness or host pacing
- trap detection or URL-state signatures

### 5.4 Borrowable mechanisms for WebArchiver

- Separate URL identity/state from queue items more cleanly.
- Distinguish discovery, eligibility, fetch, retry, and recrawl state instead of relying on one thin frontier table shape.
- Move host-budget and fairness logic into a clearer scheduler policy surface.
- Treat traversal strategy as platform infrastructure, not only script behavior.
```

- [ ] **Step 3: Force the analysis to map external queue models back to `crawl_frontier` and execution boundaries**

Use these exact prompts while drafting:

```text
- What state lives on URL identity versus queue entry versus crawl job?
- Where does the system separate scheduler, downloader/fetcher, parser, and state updates?
- What is the equivalent of host budget, cooldown, politeness, or crawl cost?
- Which ideas belong in WebArchiver platform infrastructure instead of per-site scripts?
```

- [ ] **Step 4: Verify Section 5 contains the required subsections and named systems**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 5.1 Mature product or public-system references",
    "### 5.2 Open-source architecture references",
    "### 5.3 Papers and methods",
    "### 5.4 Borrowable mechanisms for WebArchiver",
    "Apify",
    "Scrapy",
    "Apache Nutch",
    "StormCrawler",
]
missing = [item for item in required if item not in text]
assert not missing, missing
print("frontier-section-ok")
PY
```

Expected: PASS and print `frontier-section-ok`.

- [ ] **Step 5: Run a checkpoint script and confirm the section is substantive**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
section = text.split("## 5. Capability Line B — Iterative Crawling / Frontier / Scheduling", 1)[1].split("## 6. Capability Line C", 1)[0]
assert len(section.splitlines()) >= 45
print("checkpoint-ok", len(section.splitlines()))
PY
```

Expected: PASS and print `checkpoint-ok` with at least 45 lines.

Optional git commit if the workspace is under version control at execution time:

```bash
git add docs/competitive-benchmark-and-improvement-roadmap.md
git commit -m "docs: add frontier benchmark analysis"
```

## Task 5: Write Capability Line C — AI Generation / Rules / DSL / Compiler Systems

**Files:**
- Modify: `docs/competitive-benchmark-and-improvement-roadmap.md`
- Inspect: `docs/script-authoring.md`
- Inspect: `src/webarchiver/ai/providers/claude.py`
- Inspect: `src/webarchiver/generated_workflow.py`
- Inspect: `src/webarchiver/api/routes_generated_scripts.py`

- [ ] **Step 1: Run a section verification script and confirm the AI/DSL section is still empty or incomplete**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 6.1 Mature product references",
    "### 6.2 Open-source and adjacent-system references",
    "### 6.3 Papers and methods",
    "### 6.4 Borrowable mechanisms for WebArchiver",
]
missing = [item for item in required if item not in text]
assert not missing, missing
PY
```

Expected: FAIL with missing subsection headings.

- [ ] **Step 2: Write the section using the exact subsection structure below**

Insert this structure under Section 6 and replace each bullet with evidence-backed analysis:

```md
## 6. Capability Line C — AI Generation / Rules / DSL / Compiler Systems

### 6.1 Mature product references

- Diffbot
  - page classification and structured extraction workflow
  - how the product exposes confidence, reviewability, and output schemas
- Firecrawl
  - separation between map, crawl, extract, and interact surfaces
  - what is productized versus left to user logic
- Zyte products
  - managed browser and extraction workflow boundaries
  - keep only if the public material exposes process detail beyond marketing
- Apify Actors platform
  - controlled runtime, input schemas, run lifecycle, and operator review surfaces

### 6.2 Open-source and adjacent-system references

- Crawl4AI
- Airbyte declarative sources
- Any tightly relevant open-source rule or manifest system discovered during research that has a clearer spec/validation/runtime split than generic agent tools

For each system, cover:
- expression power
- constraint model
- reviewability
- validation or compilation stages
- runtime boundaries
- trust or promotion workflow

### 6.3 Papers and methods

Cover only papers or technical writeups that clarify:
- wrapper induction or semi-structured extraction rules
- constrained generation or IR-driven execution
- sandboxed or capability-limited program synthesis/execution

### 6.4 Borrowable mechanisms for WebArchiver

- Evolve from direct Python generation toward a site profile -> crawl spec -> validator -> compiler/planner -> restricted runtime pipeline.
- Make review diffable at the rule/spec level rather than only at the generated Python level.
- Treat trust escalation as a first-class workflow from draft to trial to approved execution.
- Keep an escape hatch for unusual sites, but make the default path structured and constrained.
```

- [ ] **Step 3: Force the analysis to answer the six approved AI evaluation questions explicitly**

Use these exact prompts while drafting:

```text
- What can the representation describe?
- How does the system constrain dangerous or unreviewable behavior?
- Can a human review it comfortably?
- Is there a clean boundary between spec, validation, planning, and runtime?
- How does trust or promotion work?
- How naturally could this attach to WebArchiver’s routing, frontier, artifact, and render model?
```

- [ ] **Step 4: Verify Section 6 contains the required subsections and named systems**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 6.1 Mature product references",
    "### 6.2 Open-source and adjacent-system references",
    "### 6.3 Papers and methods",
    "### 6.4 Borrowable mechanisms for WebArchiver",
    "Diffbot",
    "Firecrawl",
    "Crawl4AI",
    "Airbyte",
]
missing = [item for item in required if item not in text]
assert not missing, missing
print("ai-section-ok")
PY
```

Expected: PASS and print `ai-section-ok`.

- [ ] **Step 5: Run a checkpoint script and confirm the AI section is the deepest section in the document**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
sec4 = text.split("## 4. Capability Line A — Archiving / Snapshot / Replay", 1)[1].split("## 5. Capability Line B", 1)[0]
sec5 = text.split("## 5. Capability Line B — Iterative Crawling / Frontier / Scheduling", 1)[1].split("## 6. Capability Line C", 1)[0]
sec6 = text.split("## 6. Capability Line C — AI Generation / Rules / DSL / Compiler Systems", 1)[1].split("## 7. Cross-Project Mechanism Synthesis", 1)[0]
assert len(sec6.splitlines()) >= len(sec4.splitlines())
assert len(sec6.splitlines()) >= len(sec5.splitlines())
print("checkpoint-ok", len(sec6.splitlines()))
PY
```

Expected: PASS and print `checkpoint-ok` with a line count greater than or equal to the other capability sections.

Optional git commit if the workspace is under version control at execution time:

```bash
git add docs/competitive-benchmark-and-improvement-roadmap.md
git commit -m "docs: add ai benchmark analysis"
```

## Task 6: Write Cross-Project Synthesis and the WebArchiver Gap Analysis

**Files:**
- Modify: `docs/competitive-benchmark-and-improvement-roadmap.md`
- Inspect: `docs/architecture.md`
- Inspect: `docs/crawler-engine.md`
- Inspect: `docs/script-authoring.md`

- [ ] **Step 1: Run a section verification script and confirm Sections 7 and 8 are still empty or incomplete**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 7.1 Evidence, artifact, and render layering",
    "### 7.2 Frontier, scheduler, and execution boundaries",
    "### 7.3 Generated site logic lifecycle",
    "### 7.4 Governance and trust escalation",
    "### 8.1 Structural gaps against the target design",
    "### 8.2 What current code hints at without constraining the design",
]
missing = [item for item in required if item not in text]
assert not missing, missing
PY
```

Expected: FAIL with missing subsection headings.

- [ ] **Step 2: Write the synthesis section with the exact subsection structure below**

Insert this structure under Sections 7 and 8:

```md
## 7. Cross-Project Mechanism Synthesis

### 7.1 Evidence, artifact, and render layering

### 7.2 Frontier, scheduler, and execution boundaries

### 7.3 Generated site logic lifecycle

### 7.4 Governance and trust escalation

## 8. WebArchiver Gap Analysis

### 8.1 Structural gaps against the target design

### 8.2 What current code hints at without constraining the design
```

- [ ] **Step 3: Populate Sections 7 and 8 by mapping external mechanisms back to specific WebArchiver concerns**

Use these exact mapping anchors while writing:

```md
### 7.1 Evidence, artifact, and render layering
- raw evidence versus derived interpretation versus user-facing render
- what `script_render(capture_id)` should own and what it should not own

### 7.2 Frontier, scheduler, and execution boundaries
- URL identity versus frontier item versus crawl job versus worker execution
- which policies belong to platform infrastructure instead of scripts

### 7.3 Generated site logic lifecycle
- site profile
- crawl spec or rule layer
- validation and review
- compile/planning step
- restricted runtime execution
- promotion path

### 7.4 Governance and trust escalation
- human review
- trial workflows
- progressive capability unlock
- auditability and rollback expectations

### 8.1 Structural gaps against the target design
- gaps in archival evidence/replay layering
- gaps in frontier and scheduler modeling
- gaps in AI generation workflow and safety boundaries

### 8.2 What current code hints at without constraining the design
- script-driven execution as a useful starting point
- trial/review ideas worth keeping
- current code patterns that are promising but should not define the long-term boundary
```

- [ ] **Step 4: Verify Sections 7 and 8 contain the required subsection headings**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 7.1 Evidence, artifact, and render layering",
    "### 7.2 Frontier, scheduler, and execution boundaries",
    "### 7.3 Generated site logic lifecycle",
    "### 7.4 Governance and trust escalation",
    "### 8.1 Structural gaps against the target design",
    "### 8.2 What current code hints at without constraining the design",
]
missing = [item for item in required if item not in text]
assert not missing, missing
print("synthesis-gap-ok")
PY
```

Expected: PASS and print `synthesis-gap-ok`.

- [ ] **Step 5: Run a checkpoint script and confirm the document now contains explicit mechanism synthesis**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
for phrase in [
    "crawl spec or rule layer",
    "restricted runtime execution",
    "raw evidence versus derived interpretation versus user-facing render",
]:
    assert phrase in text, phrase
print("checkpoint-ok")
PY
```

Expected: PASS and print `checkpoint-ok`.

Optional git commit if the workspace is under version control at execution time:

```bash
git add docs/competitive-benchmark-and-improvement-roadmap.md
git commit -m "docs: add benchmark synthesis and gap analysis"
```

## Task 7: Write the Layered Improvement Roadmap and References

**Files:**
- Modify: `docs/competitive-benchmark-and-improvement-roadmap.md`

- [ ] **Step 1: Run a section verification script and confirm the roadmap subsections and references are still missing or incomplete**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 9.1 Target-architecture gaps",
    "### 9.2 Capability enhancements",
    "### 9.3 Evolution path",
    "## 10. References",
]
missing = [item for item in required if item not in text]
assert not missing, missing
PY
```

Expected: FAIL with missing subsection headings.

- [ ] **Step 2: Write the roadmap section using the exact structure below**

Insert this structure under Section 9 and then turn each subsection into concrete recommendations:

```md
## 9. Layered Improvement Roadmap

### 9.1 Target-architecture gaps

- stronger evidence / replay layering
- richer frontier and scheduler model
- site-specialization pipeline that can move beyond direct Python generation
- review, trust, and promotion boundaries that operate on rules/specs as well as code

### 9.2 Capability enhancements

- crawl-budget and host-fairness policy improvements
- browser workflow and session-management improvements
- richer extraction and structured-output surfaces
- better observability and operator-facing controls

### 9.3 Evolution path

- short term: strengthen baseline architecture without overfitting to unfinished code
- medium term: introduce rule/spec validation and clearer scheduler boundaries
- long term: move toward a constrained DSL/IR/compiler-style specialization platform
```

- [ ] **Step 3: Add the references section and group sources by capability line**

Use this exact grouping model:

```md
## 10. References

### Archiving / Replay
- [Title](URL)

### Frontier / Scheduling
- [Title](URL)

### AI / Rules / DSL / Compiler Systems
- [Title](URL)

### Papers and Methods
- [Title](URL)
```

Do not leave empty categories. If a category has no strong sources, merge it into the nearest populated category instead of leaving a blank heading.

- [ ] **Step 4: Verify the roadmap and references now exist and include enough external links**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required = [
    "### 9.1 Target-architecture gaps",
    "### 9.2 Capability enhancements",
    "### 9.3 Evolution path",
    "## 10. References",
]
missing = [item for item in required if item not in text]
assert not missing, missing
assert text.count("http://") + text.count("https://") >= 15
print("roadmap-ok")
PY
```

Expected: PASS and print `roadmap-ok`.

- [ ] **Step 5: Run a checkpoint script and confirm the document now reads like a complete benchmark rather than a notes dump**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
assert "## Executive Summary" in text
assert "## 9. Layered Improvement Roadmap" in text
assert "## 10. References" in text
assert len(text.splitlines()) >= 180
print("checkpoint-ok", len(text.splitlines()))
PY
```

Expected: PASS and print `checkpoint-ok` with at least 180 lines.

Optional git commit if the workspace is under version control at execution time:

```bash
git add docs/competitive-benchmark-and-improvement-roadmap.md
git commit -m "docs: add benchmark roadmap and references"
```

## Task 8: Final Fact, Scope, and Priority Review

**Files:**
- Modify: `docs/competitive-benchmark-and-improvement-roadmap.md`
- Inspect: `docs/superpowers/specs/2026-04-15-webarchiver-external-benchmark-design.md`

- [ ] **Step 1: Run a red-flag scan for placeholders, weak claims, and spec drift**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
for banned in ["TBD", "TODO", "placeholder", "fill in later"]:
    assert banned not in text, banned
required = [
    "documentation is the source of truth",
    "rules, DSLs, or intermediate representations",
    "mature commercial or big-company product",
    "Current code is evidence of direction, not a ceiling on future design.",
]
missing = [item for item in required if item not in text]
assert not missing, missing
print("red-flag-scan-ok")
PY
```

Expected: PASS and print `red-flag-scan-ok`.

- [ ] **Step 2: Do a manual consistency pass using this exact checklist**

Read the full document top to bottom and verify all of the following are true:

```text
- The benchmark is anchored on WebArchiver’s documented target architecture, not a code-status report.
- The AI/DSL/compiler line is the deepest capability line.
- Mature products are prioritized only when the public material is concrete enough to justify the priority.
- Open-source systems carry the architecture depth where commercial coverage is incomplete.
- Recommendations are mechanism-level and layered, not a flat feature wishlist.
- The prose never implies that unfinished code limits future design.
```

If any item fails, edit the document immediately before moving on.

- [ ] **Step 3: Run a final structure-and-depth verification script**

Run:

```bash
python - <<'PY'
from pathlib import Path
text = Path("docs/competitive-benchmark-and-improvement-roadmap.md").read_text(encoding="utf-8")
required_sections = [
    "## Executive Summary",
    "## 1. Research Goal and Baseline",
    "## 2. WebArchiver Target Architecture Summary",
    "## 3. Prioritized Comparison Matrix",
    "## 4. Capability Line A — Archiving / Snapshot / Replay",
    "## 5. Capability Line B — Iterative Crawling / Frontier / Scheduling",
    "## 6. Capability Line C — AI Generation / Rules / DSL / Compiler Systems",
    "## 7. Cross-Project Mechanism Synthesis",
    "## 8. WebArchiver Gap Analysis",
    "## 9. Layered Improvement Roadmap",
    "## 10. References",
]
missing = [item for item in required_sections if item not in text]
assert not missing, missing
assert len(text.splitlines()) >= 220
print("final-review-ok", len(text.splitlines()))
PY
```

Expected: PASS and print `final-review-ok` with at least 220 lines.

- [ ] **Step 4: Run a final checkpoint script and confirm the document is ready for handoff**

Run:

```bash
python - <<'PY'
from pathlib import Path
p = Path("docs/competitive-benchmark-and-improvement-roadmap.md")
text = p.read_text(encoding="utf-8")
assert p.exists()
assert "## 10. References" in text
print("handoff-ready", p.stat().st_size)
PY
```

Expected: PASS and print `handoff-ready` with a non-zero byte count.

Optional git commit if the workspace is under version control at execution time:

```bash
git add docs/competitive-benchmark-and-improvement-roadmap.md
git commit -m "docs: finish benchmark and improvement roadmap"
```
