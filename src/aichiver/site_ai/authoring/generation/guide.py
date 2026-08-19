"""Progressively disclosed rules for trusted Site-AI package authoring."""

from __future__ import annotations

GENERATION_GUIDE_VERSION = "site-ai-generation-guide-v131"

_GUIDES: dict[str, str] = {
    "index": (
        "Guide topics provide additional examples and explanations for package, "
        "lifecycle, data, content, codec, recurrence, evidence, knowledge, validate, "
        "and finish. Read whichever topics are useful to the current authoring task."
    ),
    "package": (
        "A package is an arbitrary trusted Python source tree. Required entries "
        "are synchronous router.py:route(ctx, url), lifecycle.py:prepare(ctx), "
        "and lifecycle.py:trial(ctx). route only selects and returns a handler; "
        "the handler supplies can_admit_url(url) -> bool, process_url(ctx, "
        "ProcessUrlRequest) -> ProcessUrlResult, and render(ctx, url, CaptureRef) "
        "-> RenderResult. The default process HookChain runs build-request, fetch-url, "
        "response-postprocess, decode-parse, discover-links, archive-response, then "
        "learning-metrics; a package may edit that chain or replace the handler. "
        "periodic.py:TASKS and frontend.py:handle(ctx, FrontendActionRequest) are "
        "optional and never pass through the router. There is "
        "no manifest, LIMITS object, numbered crawler registry, or inheritance "
        "requirement. Prefer site_package_sdk types, but custom handlers are valid."
    ),
    "lifecycle": (
        "prepare installs idempotent accepted state and may register periodic "
        "tasks or one frontend root with ctx.frontend.register; unregister is also "
        "available only in prepare. trial exercises the candidate after prepare. "
        "Validation runs prepare then trial in one disposable worker and always "
        "rolls its root transaction back. Activation runs prepare alone and commits "
        "its effects with activation settlement. Both functions must return None; "
        "rollback cannot undo HTTP, files, subprocesses, or separately committed "
        "connections."
    ),
    "data": (
        "The package is fully trusted. It can use the application DSN, network, "
        "filesystem, subprocesses, internal aichiver modules, and third-party "
        "libraries directly. Standard ctx.db is bound to the current root "
        "transaction and omits commit/rollback conveniences. ctx.http, ctx.browser, "
        "ctx.archive, ctx.urls, ctx.periodic, ctx.packages, ctx.store_artifact, and "
        "ctx.scratch are direct in-process helpers; ctx.url_blacklist provides "
        "matches/list/add/remove. Lifecycle prepare alone also receives ctx.frontend. "
        "These are not capability brokers or a security boundary. Source discovery "
        "filters and scores candidates before ctx.urls.submit_many; that helper "
        "resolves each target apex/current package and executes its route plus exact-"
        "bool can_admit_url in this worker and root transaction. Keep ordinary "
        "package effects in the root transaction when atomic settlement matters."
    ),
    "content": (
        "Model semantic entities rather than page layout. Preserve stable source-"
        "namespaced identity, primary text, reader-facing media, authorship, "
        "relations, public source identity, and actual observation time. Omit "
        "navigation, boilerplate, reconstructible markup, duplicate raw payloads, "
        "and unrelated recommendations. Missing fields preserve prior richer state; "
        "explicit deletion closes or versions it."
    ),
    "codec": (
        "Template-tree codecs are optional HTML structure aids, not package "
        "identity or proof of useful extraction. A documented structured endpoint "
        "or a small parser may be clearer. Keep CaptureRef kind and ID together: "
        "archive stores the selected postprocessed response body as Artifact bytes, "
        "not a packet-level copy of HTTP headers, framing, or transfer encoding. "
        "Return explicit ProcessUrlResult and RenderResult values, and never expose "
        "a capture ID as an untyped JavaScript number. Standard RenderContext is a "
        "read-only, rollback-only API convention, not an enforced boundary for "
        "trusted code."
    ),
    "recurrence": (
        "Define optional periodic.py:TASKS as stable name-to-callable mappings. "
        "prepare registers schedules with ctx.periodic.register(name, interval, "
        "apex_id=None). Tasks are package-owned; apex is only an optional execution "
        "context. A task is def task(ctx) -> None, is invoked directly without the "
        "router, and must tolerate at-least-once external effects. Do not generate "
        "periodic work unless it has durable product value."
    ),
    "evidence": (
        "Persisted URL, Capture, and Artifact tools expose archived target evidence. "
        "Capture summaries are optional interpretations of stored bytes; text and "
        "JSON modes require a textual media type and successful decoding, while "
        "base64 only transports arbitrary byte ranges through JSON. Live authoring "
        "fetch tools provide separate session-only observations and textual response "
        "handles without creating archive rows. Public documentation may guide "
        "protocol choices, but current target responses remain authoritative."
    ),
    "knowledge": (
        "Approved notes are optional human-reviewed read-only input and may be used "
        "whenever relevant. Candidate notes are current-session review proposals. "
        "Proposals should capture reusable cross-site lessons and exclude current "
        "hosts, URLs, IDs, selectors, credentials, run details, and candidate code."
    ),
    "validate": (
        "Call validate_candidate({}) only after the complete tree exists. Static "
        "validation compiles all Python and checks the route/prepare/trial entry "
        "shape; it is not a security review. Dynamic validation pins the sealed "
        "candidate, runs prepare then trial in one worker and root transaction, and "
        "accepts success only after rollback is confirmed."
    ),
    "finish": (
        "After successful static validation, call no more tools. Finish with "
        "action=finish, a concise evidence-backed reason, and payload_json exactly "
        "{}. Human review may modify, reject, or accept; acceptance alone activates "
        "the package."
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
