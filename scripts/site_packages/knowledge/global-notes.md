# Global Site-AI authoring notes

These supplemental lessons apply under the source contracts described below. Design
and notes-maintenance requirements live in script-design-principles.md; tool procedure
and interface semantics live in the quickstart and SDK reference.

## Meaning and evidence

Scope identities by the source's entity namespace, not the shape of a locator. Identity,
content, versions, observations and availability can have different lifetimes;
authoritative relations remain useful when child details
are unavailable. Trace excluded fields for dependencies and integrity claims before
discarding them as presentation noise.

Successful transport, declared attributes and stored bytes establish different facts;
agreement among them alone may not establish usable content. Known absence can resolve
availability without completing reconstruction; unknown is not absent.

Evidence is comparable only after its identity, units, scope and change semantics are
established. Different views can share a contract or describe different facts; their
names or similar values alone do not decide this. Interpret failures under the relevant
request/access contract, and distinguish environmental failure from source absence.
Probe alternate context only when evidence makes it relevant.

## Changes and storage

Cached success, failure and absence each need a validity scope and a reachable way to
reassess it. Locators and freshness hints alone do not prove permanent content or absence.
Reassess the facts selecting unfinished dependencies rather than only retrying an old
action. A changed parent does not by itself invalidate the evidence for every child.

Top-level uniqueness can coexist with duplicated payloads or ordered relationships.
Comparing physical rows and bytes across unchanged observations, metadata edits and return
to earlier content exposes this. A separate content identity lets multiple versions select
the same payload or relationship sequence.

## Coverage and progress

Choose a coverage proof supported by the source: stable identities, comparable totals,
authoritative exhaustion or another justified contract. Establish visibility and time
scope first. Direct count addition requires disjoint coverage; a deduplicated union need
not. Totals and boundary rereads are not universal prerequisites. Verify that filters or
ranges are honored before using them to divide a capped listing. An unexplained empty or
repeated page does not establish exhaustion.

Only a completed, comparable replacement scope supports reconciling removals. A listing
hint may cover membership changes without revealing edits to the listed content; its
contract determines which changes require another observation path.

Account for elapsed work, shared waiting and time to commit; request counts alone do not
prove progress.
Check independent pending work when one dependency fails or is not yet due. Assess both
capacity and timeliness against the workload and freshness requirement, including backlog
and bursts; average throughput alone establishes neither.

## Composed validation

When operations share mutable state, each can pass alone while breaking another's consumer
context. Composed transitions, including deployment transformations, expose this interaction.
A successful substitute path cannot certify the connections it bypasses;
record what each replaced boundary leaves unverified. For optimizations or observability, measure the
property they claim to improve instead of demanding a functional failure when removed.
