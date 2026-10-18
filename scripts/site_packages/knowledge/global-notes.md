# Global Site-AI authoring notes

Keep methods that improve decisions on an unfamiliar site. Preserve sound principles,
merge overlap and omit prompt/SDK repetition. A working method is not necessarily the
only valid method. Review inherited advice as well as additions: state its premise,
look for a different source contract under which the advice would fail or waste work,
and narrow or remove unsupported requirements. Keep the local reasoning in candidate
evidence; shared notes contain only the resulting concise, conditional lesson.
Do not manufacture a lesson when no useful change is supported.

## Meaning and evidence

Infer entities and relationships before tables. Scope identities by the source's entity
namespace, not the shape of a locator. Separate identity, content, versions, observations
and availability by their lifetimes; preserve authoritative relations when child details
are unavailable. Trace excluded fields for dependencies and integrity claims before
discarding them as presentation noise.

Define what a completion claim promises to its consumer. Successful transport, declared
attributes and stored bytes establish different facts; agreement among them alone may
not establish usable content. Read the retained result through an appropriate independent
consumer or source contract, including plausible contradictory evidence. Keep expected
meaning independent of parser-generated fixtures. Known absence can resolve availability
without completing reconstruction; unknown is not absent. Keep verified portions and
prior complete versions while unmet dependencies remain explicit and reachable.

Evidence is comparable only after its identity, units, scope and change semantics are
established. Different views can share a contract or describe different facts; their
names or similar values alone do not decide this. Interpret failures under the relevant
request/access contract, and distinguish environmental failure from source absence.
Probe alternate context only when evidence makes it relevant.

## Changes and storage

Cached success, failure and absence each need a validity scope and a reachable way to
reassess it. Locators and freshness hints alone do not prove permanent content or absence.
Exercise changed evidence under stable identities through the real next invocation.
Reassess the facts selecting unfinished dependencies rather than only retrying an old
action; preserve verified versions when a new path remains incomplete. Invalidate the
evidence affected by a change, not unrelated children merely because a parent changed.

Give reusable payloads and ordered relationships their own content identity, apart from
the versions selecting them. Check physical rows and bytes across unchanged observations,
metadata edits and return to earlier content; top-level uniqueness alone does not prove
dependency deduplication. Small ordinary fields can stay inline. Remove presentation only
when meaning and relationships remain reconstructible.

## Coverage and progress

Choose a coverage proof supported by the source: stable identities, comparable totals,
authoritative exhaustion or another justified contract. Establish visibility and time
scope first. Direct count addition requires disjoint coverage; a deduplicated union need
not. Totals and boundary rereads are not universal prerequisites. Verify that filters or
ranges are honored before using them to divide a capped listing. An unexplained empty or
repeated page does not establish exhaustion.

Preserve confirmed state while collecting a replacement; reconcile removals only within
a completed, comparable scope. Keep older gaps independently of newer watermarks, extend
scheduled coverage with the source, and account for changes listing hints cannot reveal.
Demonstrate interrupted refresh and recovery while retaining valid independent work.

Continuation requires a reachable next call that advances durable state. Account for
elapsed work, shared waiting and time to commit; request counts alone do not prove progress.
Check independent pending work when one dependency fails or is not yet due. Assess both
capacity and timeliness against the workload and freshness requirement, including backlog
and bursts; average throughput alone establishes neither. Public outcomes must match the
retained state after deferral and the next invocation.

## Efficient investigation

Build a small public path through the real runtime early. Use current focused interface
help for call shapes, and inspect implementation only for an unanswered semantic question.
Preserve concise evidence so resolved questions do not trigger repeated large reads.
Choose probes that distinguish explanations and challenge different assumptions; a larger
homogeneous scan may add no coverage. Diagnose the failing layer before changing another.
Serialize trials sharing mutable state and rerun only the scope affected by a change.

Follow evidence through production decisions, deployment transformations and the actual
consumer's result. When operations share mutable state, validate composed transitions and
the consumer context each operation promises to preserve.
A successful substitute path cannot certify the connections it bypasses;
record what each replaced boundary leaves unverified. For critical correctness mechanisms,
use a counterexample the check must reject; for optimizations or observability, measure the
property they claim to improve instead of demanding a functional failure when removed.
Stop when supported requirements and discriminating checks hold; cosmetic rewrites and
extra notes are not additional proof.
