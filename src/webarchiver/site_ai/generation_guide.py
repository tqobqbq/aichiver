from __future__ import annotations


GENERATION_GUIDE_VERSION = "site-ai-generation-guide-v48"

_GUIDE_TOPIC_ALIASES = {
    "crawler": "package",
    "maximal_templates": "codec",
    "validation": "finish",
}

_GUIDES: dict[str, str] = {
    "index": (
        "Use tools in whatever order the evidence requires and load only a topic that resolves a current uncertainty; do "
        "not front-load every topic. The evidence tools expose "
        "stored and live data "
        "discovery and coverage. knowledge: progressive approved cross-site notes and review-gated candidate output. "
        "codec: induction, semantic fields, maximal "
        "templates, and codec checks. package: crawler scaffold and routing. plans: periodic incremental work and media "
        "storage. finish: full-draft validation, live checks, and the final artifacts contract. When guides and tool schemas "
        "leave one concrete public-interface question unresolved, use list_reference_files for the small catalog, then "
        "read_reference_file for only the smallest relevant range; repository implementation and the guide source itself "
        "are unavailable."
    ),
    "evidence": (
        "Stored captures are authoritative evidence. Compact query and summary tools can inspect them alongside live "
        "exploration. fetch_capture_summary gives bounded document links, API/media hints, metadata, embedded carriers, "
        "schema paths, and identifier samples. When a carrier schema path needs values, use fetch_artifact_content with "
        "json_path (including [] array wildcards) for a compact structured projection before literal search or raw bytes. "
        "Only a real unified-exec tool call counts as execution; never print tool syntax or patch/command text as prose. "
        "Raw reads are for one exact gap that compact evidence leaves unresolved, never arbitrary offset sampling or "
        "whole-page reconstruction. list_fetch_routes "
        "supplies the valid direct, pool:auto, or opaque route IDs. Representative success can justify reusing a route for "
        "similar requests; after connect, timeout, TLS, or blocking failure, retry through another available route. "
        "Prefer transport http, using browser only when raw content proves that rendered DOM is "
        "materially different. Each live fetch stores a real capture, artifact, URL, status, content type, and fetched_at "
        "provenance. Public cross-origin APIs and media are valid when they supply scoped content. The host may enforce an "
        "exploration-fetch budget; use the safe used/limit/remaining values returned by list_fetch_routes and fetch_live_url, "
        "avoid equivalent requests, and reserve attempts for route fallback. The budget limits request count, not the required "
        "semantic coverage: map server HTML, embedded state, APIs, entities, relationships, "
        "stable IDs, details, lists, pagination, freshness ordering, primary content, metadata, timestamps, media URLs, "
        "and retrievable media bytes, but avoid repeated equivalent requests. Verify at least one detail instance for "
        "each independent entity/schema. For a detail route, locate the reader-facing primary body, structured content, "
        "or core media itself; title, excerpt, description, OpenGraph/Twitter fields, JSON-LD summaries, and other document "
        "metadata do not substitute for it. If entry HTML omits the primary content, continue through public API, embedded "
        "state, or materially different rendered DOM evidence. Retain at least two different successful capture IDs from "
        "one same-structure HTML group for each codec; query/fragment and obvious ID variants may share a group, while "
        "literal route families or DOM variants remain separate. Never repeat an ID or combine groups to satisfy induction. "
        "JSON/API captures guide active plans but are not HTML codec induction input. Keep capture IDs, URLs, statuses, "
        "and fetch times attached to every conclusion; a missing, failed, or mismatched capture is not valid provenance."
    ),
    "knowledge": (
        "The knowledge directory is the progressive global prompt library. read_notes exposes its small approved entry "
        "index and current local assets. Only approved topics are generation input. They are a frozen, read-only snapshot: "
        "use list_knowledge with one "
        "scope-relative prefix, then paged read_knowledge only for files that resolve a current uncertainty. Do not load the "
        "whole library. Organize proposals under candidate/principles/<topic>.md for universal guidance or "
        "candidate/site-types/<type>/<topic>.md for reusable category guidance such as forums or search engines.\n\n"
        "Candidate topics are unreviewed outputs of this session, never input from a prior run. Do not list or read "
        "candidate/all to recover prior-run proposals; the host exposes only a topic created or changed after this session's "
        "baseline. A later generation may receive it only after human review, de-noising, generalization, and explicit "
        "promotion into approved. update_notes requires an explicit categorized candidate path and fully replaces that "
        "current-apex Markdown topic. When replacing a "
        "topic again in this same session, merge only still-useful ideas, deduplicate, shorten, and replace it instead of "
        "appending a run log. Keep reusable cross-site lessons separate from site-specific facts. A useful principle states when it applies, "
        "the efficient tactic, how to verify it, and important limits. Generalize from verified evidence, but never record "
        "current-site URLs/hosts/paths, entity or capture IDs, literal selectors or schema keys, brands, subject terms, exact "
        "timestamps, transient failures, raw pages, or credentials. If no genuinely new reusable lesson remains after "
        "deduplication, write nothing and give a concrete no_candidate_reason at finish; never manufacture a candidate."
    ),
    "codec": (
        "Use one N.codec.html per semantically coherent HTML page structure; do not mix unrelated list, detail, or entity "
        "contracts into one generic record, and keep JSON/API contracts in plans or custom storage. Call induce_page_codec "
        "with at least two different representative capture_ids from one group exposed by inspect_apex_evidence and draft-relative "
        "output_path:'N.codec.html'; it atomically writes a mechanical round-trip draft and returns bounded identity and "
        "structural summaries. Induce each output path once: if that codec already exists, edit it in place and use focused "
        "profile, relation, canonicalize, and validate calls instead of regenerating it. The induced file is not proof of "
        "semantic completeness. Use profile_codec_holes on the same "
        "captures, focusing named fields when compact evidence is "
        "insufficient. Every useful value needs a semantic field name derived from page evidence. Names derived only from "
        "markup mechanics, including region_N, meta_content, generic tag/attribute names, *_items, and CSS-like tokens, "
        "remain provisional: rename useful leaves, and make navigation, layout, analytics, authentication, challenge, or "
        "other boilerplate non-stored or opaque while preserving exact round trip. Never keep a whole embedded state blob "
        "under a generic field when meaningful paths can be projected; exclude credential, cookie, token, session, and "
        "transport metadata paths. Retain one semantically named rich boundary only when focused evidence proves the "
        "residue indivisible.\n\n"
        "Maximize the shared literal template across observed pages. Stable DOM literals stay in the skeleton; changing "
        "text and attribute values are vars. Repeated actual-DOM markup inside a var must be lifted, with independently "
        "identifiable presence/absence represented by opt. Only repeated incompatible DOM structures justify oneof arms; "
        "a singleton is not an arm. Tag-like strings inside script, style, raw text, or embedded data remain data, never "
        "DOM. Do not infer adjacency or nesting from common_tags alone; honor ordered common_shape, its total/truncated "
        "flags, and the supplied codec span. Preserve observed literals and changing leaves exactly. Use opaque only for "
        "an explicitly irrelevant bounded subtree and volatile only for full-sample nonce/CSRF evidence, never for URLs, "
        "content, markup, or drift avoidance.\n\n"
        "Use scan_codec_relations to check structural and field relations while editing. For every proven full-sample equal "
        "pair, keep the earlier occurrence stored and identity-derive the later one; use unique addresses for coexisting "
        "holes. Use edit_codec_contract for page_type, record_schema/runtime contract, semantic renames, explicitly irrelevant "
        "opaque/noextract/volatile holes, and verified equal derives; it parses and atomically validates the result, so do not "
        "hand-edit the serialized config JSON. Batch independent verified field_actions from one validation page into one "
        "edit, then validate once; do not re-induce or revalidate once per hole. If a compact report counts thousands of "
        "generic fields, do not expand the whole report; inspect only named "
        "content-bearing fields and bound irrelevant layout or state subtrees. validate_codec must pass against every relevant capture: iterate until status is ok, every check is true, every page "
        "passes, extraction is meaningful, and byte-exact round trip holds. A successful round trip does not override "
        "shared_markup=false: lift the reported common DOM out of rich fields; "
        "an entire page or content region stored as one rich variable is not semantic coverage. "
        "If validate_codec reports a codec text fixed-point failure after editing, run canonicalize_codec on that draft "
        "codec and validate it again. "
        "Project a known embedded JSON schema path before requesting raw artifact content. Fetch raw bytes only when "
        "compact summary, projection, and profile evidence "
        "leave one exact uncertainty; read the smallest range that resolves it, never sweep or reconstruct an artifact "
        "through paged reads."
    ),
    "package": (
        "Create matching N.py/N.codec.html pairs plus router.py. The standard N.py is: from pathlib import Path as _Path; "
        "from scripts.system.site_script_base import SiteScript; class Crawler(SiteScript): "
        "package_dir=str(_Path(__file__).resolve().parent); "
        "script_provenance_path=str(_Path(__file__).resolve()); codec_records=True; _SCRIPT=Crawler(); "
        "simulate_schema=_SCRIPT.simulate_schema; apply_schema=_SCRIPT.apply_schema; receive_url=_SCRIPT.receive_url; "
        "capture_url=_SCRIPT.capture_url; analyze_html=_SCRIPT.analyze_html; render_url=_SCRIPT.render_url; "
        "render_capture=_SCRIPT.render_capture. Keep these bindings at module scope; use the standard scaffold for HTML "
        "codec capture, and add deterministic custom runtime methods only when evidence-backed API or media work requires "
        "them. When HTML omits a field supplied by deterministic API/media work, declare that name in codec meta "
        "runtime_enrichment.fields and record_schema, then override "
        "site_ai_record_view(self, *, script_id, url, capture_result, artifact_id): call the same method on super with "
        "those keyword arguments, preserve its record, and add only declared runtime-only fields. Use fetch_http for "
        "structured responses and store_artifact for every required binary; a media URL is not media bytes, and each "
        "stored artifact_id belongs in that record's artifact_refs. Runtime enrichment fields must not overlap "
        "codec-extracted fields; codec-owned same-name values remain authoritative. Generated runtime code is deterministic "
        "and never calls an LLM.\n\n"
        "router.py route_url must parse scheme, hostname, and path, returning package-relative 'N.py' only for each "
        "evidence-backed host and stable path shape or prefix. Treat supplied target strings as immutable: copy entry URLs "
        "and subject terms exactly when needed, but never make the subject term a router literal. Generalize an "
        "evidence-proven dynamic path segment so another neutral value with the same path shape selects the same crawler; "
        "an empty or failed near-miss URL is not a new schema. Query and fragment do not change a proven page structure. "
        "Unseen prefixes, unrelated apex roots, foreign hosts, and static assets return ''. Never route the whole apex "
        "unless evidence covers it. Keep distinct semantic structures on distinct crawler/codec pairs. Existing packages "
        "are append-only: create the next unused numbered pairs, leave published files unchanged, and map each replacement "
        "to its prior non-negative database script_id in supersedes. Preserve complete primary content, useful metadata, "
        "source URLs, media references, and capture-time provenance with meaningful record and field names. Passive "
        "records stay linked to the real capture and its fetched_at value; never invent crawl timestamps from page data. "
        "A passive HTML capture stores the source response, not arbitrary media bytes. If reader-facing media is core, the "
        "crawler or active plan must use the public runtime fetch/store_artifact interface, persist the returned artifact_id "
        "in that record's artifact_refs, and validate the binary content type; a media URL alone is not a stored binary."
    ),
    "plans": (
        "Create plans.py when evidence shows an efficient recurring entry such as a listing, archive, feed, sitemap, or "
        "API with pagination/freshness signals. Do not leave plans empty when such evidence can reliably discover new or "
        "updated entities. Omit it when periodic work would only repeat an exhaustive crawl without a sound completeness "
        "strategy. Each declared synchronous function receives one injected ScriptContext; never construct it. Import only "
        "used public helpers from webarchiver.script_api. ctx offers ensure_custom_table, select_custom_rows, "
        "write_custom_rows, and update_custom_rows for cursors and records. Persist stable entity IDs, source URLs, fetched_at "
        "crawl time, source update timestamps, necessary content/metadata, and progress before budget exits; let "
        "BudgetExhausted propagate.\n\n"
        "Use fetch_http for plain responses and fetch_playwright only for required rendered DOM. Both return "
        "FetchResponse.body bytes, status_code, content_type, and cookies; neither automatically creates URL/capture rows. "
        "Use store_artifact for required media binaries and persist its artifact id plus bounded metadata, never inline large "
        "bytes. Active requests are not automatically rate limited: when using shared policy, call "
        "require_rate_limit(reserve_rate_limit(...)); denial defers the plan with prior progress saved and must never become "
        "an empty successful result. Use submit_url or capture_routed_url only when deliberately entering the passive "
        "capture path. Traverse pagination without silent gaps, deduplicate by stable identity, and make writes idempotent. "
        "Any newest-page shortcut must verify its ordering/completeness premise every run and fall back conservatively when "
        "the premise fails. A slice that only advances a cursor or collects URLs without storing entity content, a record, "
        "or a durable table write is a failed slice, not a success; persist failure/backoff state durably so the next slice "
        "resumes instead of re-fetching. Declare each entry as plans.py:function with null for one-shot or a positive interval."
    ),
    "finish": (
        "validate_draft is available throughout the work; use it iteratively and treat failures as actionable evidence. "
        "Inspect the reported files/captures, gather missing evidence when needed, edit in place, and rerun in the same "
        "session. Finish only when validate_draft reports success and every codec separately passes validate_codec on "
        "all relevant captures. Confirm that each independent route/entity/schema has a semantic record contract and at "
        "least one representative live check; lists alone do not prove detail completeness. Confirm primary content, useful "
        "metadata, source URL, crawl timestamp, media URLs and required media binaries, paging, deduplication, and active-plan "
        "behavior where applicable. The validator projects codec extraction onto record_schema: do not add mechanical layout/state "
        "paths to optional_fields merely to silence an undeclared-field error. Use edit_codec_contract to set the semantic "
        "contract, rename proven fields, mark a bounded irrelevant region opaque/noextract, or apply a verified equal derive; "
        "then rerun validate_codec. A codec with unexplained residual bytes is not complete.\n\n"
        "The final payload_json encodes exactly scripts, codecs, router, supersedes, plans, live_checks, and knowledge. Every live check "
        "declares an evidence-backed URL, page_type, page_role (listing, detail, or other), crawler filename, real successful "
        "source_capture_ids, exact record_types, meaningful required_fields, primary_content_fields, min_records, expect_media, "
        "media_fields, and a short reason. A detail check must name at least one primary_content_field from required_fields or "
        "media_fields and prove the reader-facing body, structured content, or core media itself; metadata-only fields fail. "
        "source_capture_ids may include both page captures routed by the declared crawler and directly fetched API/media "
        "captures that substantiate its runtime enrichment; the latter need not route as HTML pages, but must be successful "
        "and attributable to the same record. Set expect_media=true only when the authored execution path really stores each required binary artifact and exposes "
        "its artifact reference; a URL field without bytes is not media completeness. "
        "For record_types, required_fields, primary_content_fields, and media_fields, copy only names from the flat "
        "validate_codec.live_contract declarations; codec extraction paths and undeclared nested paths are invalid. "
        "Include one useful content "
        "or metadata field beyond provenance unless media is explicitly checked. Use plans={} when no active entry is "
        "justified. supersedes values are prior non-negative database script_id integers, never filenames. Before the finish "
        "envelope, run execute_live_check once per declared live check and fix every reported issue; the host finish gate "
        "reruns the same live audit and rejects otherwise. The artifacts object must carry a knowledge declaration: "
        'knowledge={"updated_topics":[...]} naming candidate topics you actually changed with update_notes in this session '
        '(rewriting identical bytes does not count), or '
        'knowledge={"no_candidate_reason":"..."} explaining concretely why no new cross-site or site-type principle '
        "survived deduplication and de-noising. Validation reports "
        "are intentionally bounded; follow their counts/omitted markers and resolve the shown actionable targets instead of "
        "requesting or echoing a whole codec/report. Return the identical full artifacts object passed to the latest "
        "validate_draft call whose result status is ok, with no reconstruction, summary, risks, wrapper, or extra keys."
    ),
}


def canonical_generation_guide_topic(topic: str) -> str:
    normalized = str(topic or "").strip().lower()
    return _GUIDE_TOPIC_ALIASES.get(normalized, normalized)


def read_generation_guide(topic: str) -> dict[str, object]:
    normalized = canonical_generation_guide_topic(topic)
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
