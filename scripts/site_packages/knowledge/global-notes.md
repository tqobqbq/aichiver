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

Successful transport, declared attributes, usability and fidelity are distinct claims.
Verify saved content with an independent consumer: a recognizable surface may conceal an
unusable interior. When choosing among source representations, resolve uncertainties that could
change required information, quality or cost; a representative comparison may suffice. Names,
dimensions and decoding alone do not prove equivalence, and equivalence need not be the requirement.
Derive integrity requirements from the selected representation's contract; a parent or sibling
may describe a different valid form. Before enforcing an inferred invariant, seek legitimate
source variation it would reject as well as corruption it should detect. One agreeing sample
does not establish that different representations share every property.
Validate every independently fallible component needed for a whole-object claim; a reduced case cannot distinguish sampling
from complete validation. Reuse evidence only within its content and contract scope.
Known absence can resolve availability without completing reconstruction; unknown is not absent.
When repairing a failed runtime assertion, evaluate whether the failure reflects a broader class of
legitimate source variations—such as empty archive slices, user-customized layouts, external media or
redirect targets, alternate page states, or legacy templates—rather than exempting only the single
failing URL or host. Narrowing an invariant one sample at a time turns normal source diversity into
repeated repair loops.

Compare evidence only after establishing identity, units, scope, authority and observation/change
semantics. Differently timed views may legitimately disagree on mutable facts; shared names
or one agreeing sample do not establish a simultaneous invariant. Distinguish an integrity
contradiction from an older observation requiring reassessment. If uncertainty requires waiting,
the continuation must be able to refresh its blocking premise and finish when the source permits.
A negative observation applies to the
request and representation tested: failure of an inferred locator does not establish
source absence or justify a lower-quality substitute for a whole content class. Use
accessible source relationships or independent implementations to distinguish an incorrect
request hypothesis from a real availability limit before narrowing the promised result.

Admission, stored content and the current operation are separate facts. Classification can
complete without content, while an older complete version can coexist with unfinished work.
For a retriable entry, compare valid histories that reach the same persisted representation
but require different next actions. Preserve the missing distinction or use a continuation
valid for both. A due time or the absence of partial payload is not itself a completion proof.
Derive checks from those state distinctions and commit boundaries, including before the first
acquired payload, rather than only from failure categories.

## Changes and storage

Cached decisions need the premises that make them valid, not only identity and age.
For reused content, keep observed properties distinct from current requirements.
Before it enters a result, compare the retained proof with that consumer's required
claims; changing an expectation must not relabel an old observation as verified.
Reuse a proof that still covers the claim, but invalidate or surface a contradiction
even within its freshness window. Check fresh and reused paths with the same
contract-changing counterexample; unrelated metadata and intentionally historical
views do not impose a new content requirement.
Those premises can change through policy or relationships while source bytes stay the same.
Derive affected entities from incoming authoritative evidence as well as stored knowledge:
earlier observations may not yet contain the relationship that now changes a decision.
Vary evidence arrival order when it changes what an earlier decision could know.
Reassessment must remain reachable through the ordinary consumer's selection rules from
the relevant prior states; changing a date or recording an action alone does not prove this.
A future expiry does not account for a premise already known to have changed. Apply this
only to decision-relevant changes. Locators and freshness hints do not prove permanent content or absence.
Reassess the facts selecting unfinished dependencies rather than only retrying an old
action. A changed parent does not by itself invalidate the evidence for every child.

Deduplication follows the retained representation, not business identity: a changed wrapper
can recopy an unchanged payload even when extracted-content versions reuse it. Trace the
payload through all persistent stores, including retained source evidence. Compare physical
rows and bytes across unchanged observations, metadata edits and return to earlier content.
A separate content identity lets versions share payloads and ordered relationships. Trace
each stored field to its fact, canonical home and consumer: aliases, derived views and volatile
observations should not silently become independent content. An additional representation
needs an independent use to justify its cost.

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

Derive expected outcomes from the source contract and intended consumer result before checking
implementation branches. For deferred work, verify both a justified wait and completion after
its cause changes. Derive final checks from persistent transitions and consumer selection rules,
not only from tests already written. Seek reachable
histories that would falsify each material claim, including histories a consumer ignores:
skipped work may produce neither a request nor an error. Trace the producing action through that
consumer. Evidence transfers between paths only where their implementation and invariant are shared.

Include deployment transformations when they change the consumer context. A substitute
path cannot certify connections it bypasses; record those limits. For optimizations or
observability, measure the property claimed rather than requiring a functional failure
when the mechanism is removed.

Choose observations that distinguish the claimed behavior: presence need not mean readiness,
and intermittent samples can miss brief states. Exercise semantically distinct choices with
distinguishable results. Identify intentionally different consistency and evidence scopes.
Where a transition replaces a state, verify both the new result and the superseded state's
visibility or effects at the consumer. Assigned flags and configuration express intent;
composition can change their effective behavior. Intentionally coexisting views are not
superseded states.
For asynchronous consumers, check delivery order as well as data state. A result belongs
to the intent and snapshot that requested it; delayed completion must not replace a newer
selected view. Independent views and intentionally selected historical snapshots retain
their own scopes.
The verdict inherits the check or source argument's
scope, not the report's title or intended behavior.

Exploration evidence and regression fixtures have different purposes. A large live sample
can establish a source contract while a smaller source-shaped case distinguishes the same
regression. Reduce unrelated content and repetition, preserving the structure and bytes
whose integrity is being tested; retain the full sample only when the claimed property
depends on it.
