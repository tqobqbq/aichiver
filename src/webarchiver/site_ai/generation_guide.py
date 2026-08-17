"""Progressively disclosed rules for Site-AI package authoring."""

from __future__ import annotations

from webarchiver.site_ai.limits import LIFECYCLE_LIMIT_NAMES

GENERATION_GUIDE_VERSION = "site-ai-generation-guide-v128"
_LIMIT_NAMES = ", ".join(f"`{name}`" for name in LIFECYCLE_LIMIT_NAMES)

_GUIDES: dict[str, str] = {
    "index": (
        "Read no guide by default. Name the single contract gap blocking implementation or validation, read its matching topic, then return to code. "
        "Topics: package, lifecycle, data, content, codec, recurrence, evidence, knowledge, validate, finish. Prompt and tool schemas are already injected; do not reread their source or browse topics for completeness."
    ),
    "package": (
        "The candidate is one arbitrary safe Python source tree. Required public entries are synchronous router.py:run(ctx, request), lifecycle.py:prepare(ctx), lifecycle.py:trial(ctx), and literal lifecycle.py:LIMITS. "
        "Use relative imports and any safe support filenames. There is no package manifest, crawler/codec pairing, plans module or declaration object. Runtime code is deterministic and never calls an LLM. "
        "ctx.apex_domain_id and ctx.apex_hostname are host-bound identity; the request mirrors them and conflicting identity is rejected. "
        "Draft-tool schemas already provide copyable read and patch shapes; after invalid_tool_arguments, correct the call directly instead of guessing alternate field names or trying a parameter-shape matrix."
    ),
    "lifecycle": (
        f"Prefer literal `LIMITS={{\"validation\":{{}},\"runtime\":{{}}}}`; supported override names are {_LIMIT_NAMES}. Empty sections inherit platform defaults. "
        "prepare installs idempotent accepted state and may register recurrence. trial is a real rollback-only execution against prior uncommitted prepare/plan work. "
        "With supplied entry URLs, trial must request each exact original URL through helpers and exercise representative listing, detail, media, persistence and readback paths. Required failures raise; returning an error object is success to the host. A target-free package may have an evidence-backed empty trial."
    ),
    "data": (
        "ctx.db exposes execute(sql, parameters=None), scalar(...), and scalars(...), using psycopg %s or %(name)s placeholders; there is no cursor, connection, commit or rollback. Prefer set-oriented statements. "
        "ctx.http.get/post and ctx.browser.fetch return HelperResponse(body, status_code, content_type, final_url, headers, cookies). ctx.ensure_crawl_plan(entrypoint, interval_seconds), ctx.submit_url(url), ctx.store_artifact(bytes, content_type=None), and ctx.archive_capture(...) are the only additional persistence helpers. "
        "archive_capture returns capture/artifact metadata and finished_at but not response bytes. Normal return proves only that an archival operation completed; verify status, final identity, MIME and content separately. "
        "Runtime helpers expose no route selector. Direct sockets and host-network egress are unavailable. DB/helper protocol, capability, integrity and limit errors must escape. Non-rollback artifacts and captures require a durable association in the same logical unit."
    ),
    "content": (
        "Model semantic entities rather than page layout. Preserve stable source-namespaced identity, primary text, reader-facing media, authorship/relations, public source identity and actual observation time. "
        "Omit navigation, boilerplate, reconstructible markup, duplicate raw payloads and unrelated recommendations. Listing summaries and previews are discovery evidence, not complete primary content. "
        "Use full request and carrier identity, structural URL parsing and evidence-backed type/cardinality checks. Missing fields preserve prior richer state; explicit deletion closes or versions it. Re-observation never downgrades richer detail or media. "
        "For each exposed primary media kind, prove one representative real byte response: bounded non-empty bytes, successful status, admitted final URL, exact MIME and signature/decoder agreement. Preserve the feasible highest-fidelity primary and keep incomplete variants due rather than silently narrowing support."
    ),
    "codec": (
        "Template-tree codecs are optional HTML-structure aids, not package identity or proof of useful extraction. Prefer a documented structured endpoint or a small parser when clearer. "
        "Induce from several representative response handles only when shared stable markup materially reduces parser complexity; validate extraction and render round-trip afterward. Map extracted values into the package's semantic model and still prove identity, pagination, persistence and completeness independently."
    ),
    "recurrence": (
        "Create recurrence only when observed ordering/change behavior and scan cost justify periodic discovery. prepare calls ctx.ensure_crawl_plan(entrypoint, interval_seconds); registration is host-bound, idempotent and create-only, so an existing plan may retain its prior interval/status. "
        "Plan requests include the host-owned budget. Count every network/archive attempt, stop before max_fetches/max_seconds, rotate fairly among due units and checkpoint only completed atomic work. "
        "Use a newest probe plus resumable backfill, stable deduplication and first-seen/change history. A cursor never passes failed or omitted work; partial scans prove no absence. Only verified terminal coverage closes stale membership. Unresolved-only work raises so scheduler failure remains visible."
    ),
    "evidence": (
        "Use current live evidence for one concrete uncertainty. fetch_live_url returns a session-only response_handle and bounded body chunk; reuse it, batch up to the schema limit of exact body queries, and continue only with returned offsets. "
        "list_fetch_routes exposes opaque route IDs; never infer endpoint, port or credentials. Retry a different advertised route only for a real connection/TLS/timeout/proxy-sensitive failure. "
        "Web Search may find public protocol documentation or mature crawlers, but current target responses remain authoritative. For one unresolved production API question, search the clean-room reference for an exact symbol and read only that definition."
    ),
    "knowledge": (
        "Approved notes are optional read-only input. Inspect the index and one matching topic only for a named reusable gap. Propose a compact replacement under candidate/principles/<topic>.md or candidate/site-types/<type>/<topic>.md only when current evidence yields a new cross-site or site-type lesson. "
        "Exclude current host, URLs, subject, IDs, selectors, schema names, credentials, run details and candidate code. Human promotion alone makes a proposal future input."
    ),
    "validate": (
        "Call validate_candidate({}) only after the complete tree exists. It checks the frozen static contract and permanently seals the candidate on success; it does not prove dynamic behavior. "
        "After finish, the host runs supervised prepare, registered plan routes and trial in one rollback transaction, then returns bounded same-round failure evidence for repair. Preserve proven work and patch the smallest causal issue."
    ),
    "finish": (
        "After successful static validation, call no more tools. Finish with action=finish, a concise evidence-backed reason and payload_json exactly `{}`. Finish neither publishes nor accepts. "
        "Human review may modify, reject or accept; acceptance alone activates the package. Refuse with a concrete reason and `{}` only when a reliable useful implementation is not feasible, not as a shortcut around an available fix."
    ),
}


def canonical_generation_guide_topic(topic: str) -> str:
    return str(topic or "").strip().lower()


def read_generation_guide(topic: str = "index") -> dict[str, object]:
    normalized = canonical_generation_guide_topic(topic or "index")
    content = _GUIDES.get(normalized)
    if content is None:
        return {
            "status": "error",
            "error": "unknown_topic",
            "topic": normalized,
            "topics": list(_GUIDES),
            "version": GENERATION_GUIDE_VERSION,
        }
    return {
        "status": "ok",
        "version": GENERATION_GUIDE_VERSION,
        "topic": normalized,
        "content": content,
    }


__all__ = [
    "GENERATION_GUIDE_VERSION",
    "canonical_generation_guide_topic",
    "read_generation_guide",
]
