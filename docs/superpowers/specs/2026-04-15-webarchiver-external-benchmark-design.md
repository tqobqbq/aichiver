# WebArchiver External Benchmarking and Improvement Analysis Design

## Goal

Produce a research-driven comparative analysis for WebArchiver that:

- uses the documented WebArchiver vision as the primary baseline
- treats current code only as secondary reference material
- benchmarks external systems across three capability lines
- extracts architecture-level lessons from high-quality external projects
- identifies which ideas are suitable for WebArchiver
- identifies what WebArchiver should improve next without letting unfinished code constrain long-term potential

The output is a written analysis document, not an implementation patch.

## Confirmed Baseline and Constraints

The user explicitly confirmed:

- WebArchiver should be analyzed primarily against its documented target architecture, not its current incomplete implementation
- unfinished code may be used as reference, but must not constrain future architecture potential
- external comparison should be organized into three capability lines rather than as one undifferentiated project list
- sources should be comprehensive: open-source projects first, with supporting papers, engineering writing, and commercial products where useful
- the strongest emphasis should be on AI generation systems, especially rule/DSL/compiler-style approaches rather than unrestricted code generation
- the final deliverable should favor architecture depth over a shallow checklist

## Scope

This research design covers:

- reading current project documentation and enough code to understand major gaps between the documented vision and the implementation snapshot
- external benchmarking across three capability lines
- extracting reusable mechanisms from external systems
- mapping those mechanisms back to WebArchiver’s target architecture
- producing architecture-level improvement recommendations

This design does not include:

- implementing the recommendations
- changing the current codebase beyond writing research/design documents
- treating current code structure as an architectural constraint
- evaluating external projects only by GitHub popularity

## Research Structure

The external analysis will be split into three capability lines.

### Capability Line A: Archiving / Snapshot / Replay

Focus areas:

- preservation format and evidence model
- artifact storage, content addressing, and deduplication
- replay or render architecture
- separation between archival evidence, transformed data, and user-facing rendering

Questions to answer:

- what architectural patterns best support long-term archival evidence and replay fidelity
- what boundaries should exist between raw capture, structured interpretation, and render surfaces
- what ideas are relevant to WebArchiver’s `script_render(capture_id)`-centric model

### Capability Line B: Iterative Crawling / Frontier / Scheduling

Focus areas:

- frontier data model and state transitions
- link discovery, priority, recrawl, retry, and backoff
- host or domain fairness, politeness, and crawl-budget style mechanisms
- separation between scheduling, orchestration, and execution

Questions to answer:

- what frontier and scheduling boundaries are most useful for a search-engine-inspired iterative crawler
- what mechanisms should WebArchiver adopt for budget, cooldown, selection, retry, and recrawl policy
- what parts of these systems belong in platform infrastructure versus script-level specialization

### Capability Line C: AI Generation / Rules / DSL / Compiler Systems

This is the primary emphasis line.

Focus areas:

- whether external systems generate unrestricted code, structured rules, DSLs, or intermediate representations
- validation, review, trial, rollback, and trust-escalation mechanisms
- compiler or planner stages between generation and execution
- restricted runtimes, sandboxing, and capability boundaries
- how generated logic connects to crawling, extraction, storage, and rendering

Questions to answer:

- what is the strongest long-term architecture for WebArchiver’s AI-generated site specialization
- should WebArchiver evolve from direct Python script generation toward rule/DSL/IR-driven execution
- what review and safety boundaries are needed for generated site logic to become progressively trusted

## External Source Strategy

### Source Priority

For each capability line, sources will be selected in this order:

1. high-quality open-source projects with architecture worth borrowing
2. papers, engineering articles, or technical reports that clarify methods not obvious from code alone
3. commercial systems used only to understand platform-level capabilities, governance, and workflow design

### Selection Criteria

Candidate external systems should satisfy as many of these criteria as possible:

- architecture is clear enough to analyze at component and data-flow level
- project has real engineering depth, not just a demo surface
- mechanisms overlap meaningfully with WebArchiver’s goals
- there is at least one distinctive design idea worth extracting
- the project teaches something reusable even if it is not a perfect category match

The research should avoid over-weighting projects that are merely popular but architecturally uninformative.

## Analysis Method

### Mechanism Extraction Instead of Whole-Project Imitation

Each external system will be decomposed into reusable mechanisms rather than treated as an all-or-nothing reference.

Examples of mechanism categories:

- storage and replay mechanisms
- frontier and scheduling mechanisms
- extension and specialization mechanisms
- safety and governance mechanisms
- generation, validation, IR, and runtime mechanisms

This is important because WebArchiver is a composite system whose future architecture will likely combine lessons from multiple external projects rather than imitate one of them.

### Target-Architecture Mapping

Every important external mechanism should be mapped back to a specific WebArchiver architectural concern, such as:

- raw evidence and artifact model
- `script_render(capture_id)` and render/replay layering
- `crawl_frontier`, budgeting, retry, and recrawl policy
- route and script specialization model
- generated site logic workflow
- review, trial, and trust-escalation pipeline

The analysis should explain not only what an external project does, but also where that idea fits into WebArchiver’s target design and what it would replace, strengthen, or formalize.

### Recommendation Types

Each reusable idea should be classified as one of:

- directly borrowable
- borrowable after adaptation
- conceptually useful but not suitable to implement directly

This prevents the final document from collapsing into shallow recommendations.

## AI-Focused Evaluation Lens

Because the user prioritized rule/DSL/compiler-style approaches, the AI generation line will evaluate each relevant external system across these dimensions:

1. expression power — what the generated or authored representation can describe
2. constraint model — how the system limits dangerous or unreviewable behavior
3. reviewability — whether humans can understand and diff generated logic
4. compile boundary — whether spec, validation, planning, and runtime are clearly separated
5. trust escalation — how the system moves from draft to approved execution
6. fit for WebArchiver — whether the model can attach naturally to routing, frontier, artifacts, and render

## Final Deliverable Structure

The final research document should be organized roughly as follows:

1. research goal and baseline
2. WebArchiver target-architecture summary
3. comparison matrix of selected external systems
4. deep analysis for each of the three capability lines
5. cross-project synthesis of reusable mechanisms
6. WebArchiver gap analysis against its documented target design
7. architecture-level improvement recommendations
8. references and appendix material

## Recommendation Layering in the Final Document

Improvement recommendations should be layered rather than presented as one flat list.

### Layer 1: Target-Architecture Gaps

Structural capabilities or boundaries that appear necessary for WebArchiver’s intended future shape.

### Layer 2: Capability Enhancements

Mechanisms that strengthen the chosen architecture without changing its overall direction.

### Layer 3: Evolution Path

A staged view of which ideas are appropriate in the short term, which belong to medium-term architectural consolidation, and which point toward a longer-term platform model.

This layered presentation is important because current code incompleteness should not drive the architecture, but implementation maturity still matters when sequencing change.

## Expected Output Characteristics

The final written analysis should:

- be architecture-heavy rather than feature-list-heavy
- explicitly distinguish between current implementation snapshot and target design
- avoid being constrained by unfinished code
- favor reusable mechanisms over superficial comparison
- give extra depth to rule/DSL/compiler-style AI specialization systems
- remain grounded enough that recommendations can later inform planning and implementation

## Success Criteria

This research design is successful if the final benchmark document:

- clearly identifies the strongest external architectural ideas relevant to WebArchiver
- explains why those ideas matter in WebArchiver’s context
- differentiates between what should shape the target architecture versus what is only implementation detail
- gives a coherent future direction for AI-generated specialization, especially around rule/DSL/compiler-oriented designs
- leaves the user with a prioritized architectural understanding rather than just a list of links
