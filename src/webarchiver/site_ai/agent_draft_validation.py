from __future__ import annotations

import ast
import copy
import hashlib
import html as html_lib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from webarchiver.site_ai.agent_lease import FinishArtifacts
from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.codec_span_evidence import (
    CodecSpanEvidenceError,
    codec_literal_span,
    codec_marker_spans,
)
from webarchiver.site_ai.package_crawlers import (
    observe_codec_round_trip_samples,
    sample_html,
)
from webarchiver.site_ai.path_safety import PathSafetyError, resolve_under
from webarchiver.site_ai.contracts import (
    NextUrlPagination,
    OneOfRecordSchemaContract,
    TemplateContract,
)
from webarchiver.site_ai.induction_groups import induction_capture_groups
from webarchiver.site_ai.induction_state import (
    INDUCTION_COMPLETION_PROFILE,
    InductionStateError,
    audit_induction_completion,
)
from webarchiver.site_ai.runtime_assertions import (
    SiteAiAssertionError,
    assert_record_view,
    assert_render_contains_record,
    project_record_view,
)
from webarchiver.site_ai.round_trip_samples import (
    ROUND_TRIP_SAMPLE_LIMIT,
    historical_html_samples_for_apex,
    preferred_round_trip_capture_ids,
    route_samples_to_codecs,
    script_codec_names,
)
from webarchiver.site_ai.source_capture_provenance import (
    capture_evidence_rows,
    validate_source_capture_provenance,
)
from webarchiver.site_ai.target_routing import (
    audit_code_owned_target_routing,
    target_routing_issue_messages,
)
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.lex import tokenize
from webarchiver.site_ai.template_tree.markup_audit import (
    SHARED_MARKUP_PAGE_SIZE,
    audit_shared_markup_rows,
)
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import Plan, compile_codec_html
from webarchiver.site_ai.template_tree.record_addresses import (
    MAX_DUPLICATE_STORED_ADDRESS_TARGETS,
    MAX_REPORTED_DUPLICATE_ADDRESSES,
    StoredAddressCollisionError,
    validate_stored_record_addresses,
)
from webarchiver.site_ai.template_tree.relations import collapse_exact_equal_fields
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.safety import sanitize
from webarchiver.site_ai.template_tree.tool import profile_codec_holes

REQUIRED_CRAWLER_EXPORTS = frozenset(
    {
        "simulate_schema",
        "apply_schema",
        "receive_url",
        "capture_url",
        "analyze_html",
        "render_url",
        "render_capture",
    }
)
_GENERIC_FIELD_RE = re.compile(r"region_(\d+)\Z")
_GENERIC_HTML_FIELD_RE = re.compile(
    r"(?:"
    r"(?:meta_content|link_href|a_href|img_(?:src|alt)|"
    r"(?:script|head|body|html|li|ul|ol|p|div|span|section|main|nav|"
    r"header|footer|button|input|form|svg|path)_(?:items|opt|structure|"
    r"id|defer|class|href|src|alt|content))"
    r"(?:_\d+)?"
    r"|(?:script)(?:_\d+)?"
    r"|(?:sc|text|size|border|flex|grid)-[A-Za-z0-9_.-]+"
    r")\Z"
)
_PROVISIONAL_PAGE_TYPE_RE = re.compile(r"type-\d+\Z", re.IGNORECASE)
_MARKUP_KINDS = frozenset({"open", "close", "void"})
_MAX_PLAIN_REVIEW_FIELDS = 24
_MAX_MARKUP_REVIEW_FIELDS = 8
_MAX_DISPLAY_REVIEW_FIELDS = 4
_MAX_VALIDATION_ISSUE_CHARS = 300
_MAX_REPAIR_TARGETS = 128
_MAX_REPAIR_VALUE_CHARS = 160
_MAX_REPAIR_MARKUP_SAMPLE_CHARS = 200
_MAX_REPAIR_MARKUP_SAMPLES = 2
_REPAIR_DIFF_CONTEXT_CHARS = 48
_PRIMARY_METADATA_TAGS = frozenset({"base", "link", "meta", "style", "title"})
_PRIMARY_METADATA_FIELD_LEAVES = frozenset(
    {"title", "headline", "summary", "excerpt", "label"}
)
_PRIMARY_METADATA_FIELD_PREFIXES = frozenset(
    {"meta", "metadata", "og", "opengraph", "open_graph", "twitter", "head"}
)
_NON_DOM_RAW_TEXT_TAGS = frozenset({"pre", "script", "style", "textarea", "title"})
_CODEC_MARKER_FIELD_RE = re.compile(
    r"(?<!\\)\{\{\{?([A-Za-z0-9_.-]+)\}?\}\}"
)
_CODEC_CONTROL_FIELD_RES = (
    re.compile(r"(?<!\\)\{\{#(?:each|if|oneof)\s+([A-Za-z0-9_.-]+)\}\}"),
    re.compile(r"(?<!\\)\{\{@(?:opaque|default|volatile):([A-Za-z0-9_.-]+)\}\}"),
)
_LIVE_PROVENANCE_FIELDS = frozenset(
    {
        "source_url",
        "url",
        "record_key",
        "crawl_time",
        "crawl_timestamp",
        "captured_at",
        "fetched_at",
        "created_at",
        "updated_at",
    }
)
_OVERMASK_PAGE_RATIO = 0.95
_MAX_OVERMASK_FIELD_EVIDENCE = 4
_GENERATED_CODE_POLICY_PROFILE = "webarchiver-generated-code-capabilities-v2"
_PASSIVE_FLOW_SUBMISSION_CALLS = frozenset(
    {"capture_routed_url", "submit_url", "submit_urls"}
)
_FORBIDDEN_IMPORT_ROOTS = frozenset(
    {
        "builtins",
        "ctypes",
        "ftplib",
        "httpx",
        "importlib",
        "inspect",
        "multiprocessing",
        "os",
        "requests",
        "resource",
        "shutil",
        "signal",
        "smtplib",
        "socket",
        "sqlite3",
        "sqlalchemy",
        "subprocess",
        "sys",
        "telnetlib",
        "tempfile",
        "webbrowser",
    }
)
_FORBIDDEN_CALL_NAMES = frozenset(
    {
        "__import__",
        "breakpoint",
        "compile",
        "delattr",
        "eval",
        "exec",
        "getattr",
        "globals",
        "input",
        "locals",
        "open",
        "setattr",
        "vars",
    }
)
_FORBIDDEN_ATTRIBUTE_NAMES = frozenset(
    {
        "__bases__",
        "__code__",
        "__globals__",
        "__mro__",
        "__subclasses__",
        "connect",
        "connection",
        "db",
        "environ",
        "execute",
        "exists",
        "expanduser",
        "getenv",
        "glob",
        "group",
        "hardlink_to",
        "is_block_device",
        "is_char_device",
        "is_dir",
        "is_fifo",
        "is_file",
        "is_mount",
        "is_socket",
        "is_symlink",
        "iterdir",
        "lchmod",
        "link_to",
        "lstat",
        "mkdir",
        "open",
        "owner",
        "popen",
        "query",
        "read_bytes",
        "readlink",
        "read_text",
        "rename",
        "replace",
        "rglob",
        "rmdir",
        "runtime",
        "samefile",
        "session",
        "stat",
        "symlink_to",
        "system",
        "touch",
        "unlink",
        "walk",
        "write_bytes",
        "write_text",
    }
)

# Generated modules are imported into a process that owns an isolated database
# and artifact store.  A blacklist alone is not a capability boundary: an
# otherwise innocent-looking project helper can re-export a session, filesystem
# handle, or networking client under any alias.  Keep imports default-deny and
# expose only the deterministic helpers each generated role actually needs.
_GENERATED_CODE_ROLES = frozenset({"crawler", "router", "plans"})
_PLATFORM_OWNED_CRAWLER_RENDER_METHODS = frozenset(
    {"render_capture", "render_url"}
)
_UNRELIABLE_PAGE_LENGTH_BOUNDARY_FINDING = (
    "current-page length multiplied by page number is not a reliable "
    "total-count pagination boundary; use an explicit next/last-page/cursor "
    "signal or a proven fixed page size"
)
_CRAWLER_AND_PLAN_MODULE_IMPORTS = frozenset(
    {
        "base64",
        "hashlib",
        "html",
        "json",
        "math",
        "re",
    }
)
_COMMON_GENERATED_FROM_IMPORTS: dict[str, frozenset[str]] = {
    "__future__": frozenset({"annotations"}),
    "re": frozenset(
        {
            "compile",
            "escape",
            "findall",
            "finditer",
            "fullmatch",
            "match",
            "search",
            "split",
            "sub",
        }
    ),
    "typing": frozenset(
        {
            "Any",
            "Iterable",
            "Mapping",
            "Sequence",
        }
    ),
    "urllib.parse": frozenset(
        {
            "parse_qs",
            "parse_qsl",
            "quote",
            "quote_plus",
            "unquote",
            "unquote_plus",
            "urlencode",
            "urljoin",
            "urlsplit",
            "urlunsplit",
        }
    ),
}
_CRAWLER_AND_PLAN_FROM_IMPORTS: dict[str, frozenset[str]] = {
    **_COMMON_GENERATED_FROM_IMPORTS,
    "collections": frozenset({"Counter", "OrderedDict", "defaultdict", "deque"}),
    "datetime": frozenset(
        {"UTC", "date", "datetime", "time", "timedelta", "timezone"}
    ),
    "hashlib": frozenset({"md5", "sha1", "sha256", "sha512"}),
    "html": frozenset({"escape", "unescape"}),
    "json": frozenset({"JSONDecodeError", "dumps", "loads"}),
    "math": frozenset(
        {
            "ceil",
            "floor",
            "isfinite",
            "isnan",
            "log",
            "log10",
            "sqrt",
        }
    ),
    "webarchiver.script_api": frozenset(
        {
            "BudgetExhausted",
            "FetchResponse",
            "RateLimitDecision",
            "capture_routed_url",
            "database_pool_status",
            "fetch_http",
            "fetch_playwright",
            "flush_database_writes",
            "lookup_url",
            "plan_progress",
            "render_routed_url",
            "require_rate_limit",
            "reserve_rate_limit",
            "store_artifact",
            "submit_url",
            "submit_urls",
            "table_delete",
            "table_ensure",
            "table_insert",
            "table_select",
            "table_update",
        }
    ),
}
_ALLOWED_GENERATED_MODULE_IMPORTS_BY_ROLE: dict[str, frozenset[str]] = {
    "crawler": _CRAWLER_AND_PLAN_MODULE_IMPORTS,
    "plans": _CRAWLER_AND_PLAN_MODULE_IMPORTS,
    # A router is a pure URL-to-relative-script decision. Regex and URL parsing
    # cover that job without exposing storage, filesystem, or runtime helpers.
    "router": frozenset({"re"}),
}
_ALLOWED_GENERATED_FROM_IMPORTS_BY_ROLE: dict[
    str, dict[str, frozenset[str]]
] = {
    "crawler": {
        **_CRAWLER_AND_PLAN_FROM_IMPORTS,
        "pathlib": frozenset({"Path"}),
        "scripts.system.script_base": frozenset({"ScriptBase", "ScriptRequestSpec"}),
        "scripts.system.site_script_base": frozenset(
            {"ScriptBase", "ScriptRequestSpec", "SiteScript"}
        ),
    },
    "plans": _CRAWLER_AND_PLAN_FROM_IMPORTS,
    "router": _COMMON_GENERATED_FROM_IMPORTS,
}
_FORBIDDEN_NAME_REFERENCES = frozenset(
    {
        *_FORBIDDEN_CALL_NAMES,
        *_FORBIDDEN_IMPORT_ROOTS,
        "__builtins__",
        "builtins",
    }
)


class DraftValidationError(RuntimeError):
    def __init__(
        self, issues: list[str], report: dict[str, object] | None = None
    ) -> None:
        self.issues = tuple(issues)
        self.report = dict(report or {})
        super().__init__("; ".join(issues))


def _session_has_bind(db: Any) -> bool:
    if not isinstance(db, Session):
        return False
    try:
        return db.get_bind() is not None
    except Exception:
        return False


def validate_agent_draft(
    *,
    draft_root: str | Path,
    artifacts: FinishArtifacts,
    apex_hostname: str,
    db: Any = None,
    apex_domain_id: int | None = None,
    storage_factory: Callable[[], Any] | None = None,
    semantic_review_targets: dict[str, tuple[str, ...]] | None = None,
    strict_live_contract: bool = False,
    induction_state: Mapping[str, object] | None = None,
) -> dict[str, object]:
    root = Path(draft_root)
    issues: list[str] = []
    scripts = _paths(root, artifacts.scripts, "script", issues)
    codecs = _paths(root, artifacts.codecs, "codec", issues)
    router = _path(root, artifacts.router, "router", issues)
    plans = _path(root, "plans.py", "plans", issues) if artifacts.plans else None

    induction_holdout: dict[str, object] = {
        "profile": INDUCTION_COMPLETION_PROFILE,
        "declared_codec_count": len(artifacts.codecs),
        "required_codec_count": 0,
        "certified_codec_count": 0,
        "repair_codec_count": 0,
        "repair_codec_names": [],
        "violation_count": 0,
        "category_counts": {},
        "passed": True,
    }
    if induction_state is not None:
        try:
            induction_holdout = audit_induction_completion(
                root,
                artifacts.codecs,
                induction_state,
            )
        except InductionStateError:
            induction_holdout = {
                **induction_holdout,
                "repair_codec_count": len(artifacts.codecs),
                "repair_codec_names": sorted(Path(name).name for name in artifacts.codecs),
                "violation_count": 1,
                "category_counts": {"state_invalid": 1},
                "passed": False,
            }
        if induction_holdout.get("passed") is not True:
            repair_names = induction_holdout.get("repair_codec_names")
            names = (
                [str(name) for name in repair_names]
                if isinstance(repair_names, list)
                else []
            )
            if names:
                issues.extend(
                    f"{name}: induced codec requires validate_codec success on its independent holdout after the latest mutation"
                    for name in names
                )
            else:
                issues.append("induction holdout completion validation failed")

    script_stems = {
        path.stem for path in scripts if path.suffix == ".py" and path.stem.isdigit()
    }
    codec_stems = {
        path.name.removesuffix(".codec.html")
        for path in codecs
        if path.name.endswith(".codec.html")
    }
    if len(scripts) != len(script_stems):
        issues.append("crawler scripts must be unique numbered N.py files")
    if len(codecs) != len(codec_stems):
        issues.append("codecs must be unique numbered N.codec.html files")
    if script_stems != codec_stems:
        issues.append("numbered crawler/codec stems must form an exact bijection")

    declared_python_files = _declared_python_files(
        root,
        scripts=scripts,
        router=router,
        plans=plans,
    )
    undeclared_python_files = _undeclared_python_files(
        root,
        declared=declared_python_files,
    )
    generated_code_path_issues = [
        "undeclared Python file in agent draft is not allowed: " + relative
        for relative in undeclared_python_files
    ]
    issues.extend(generated_code_path_issues)

    generated_code_capability_issues: dict[str, list[str]] = {}
    for path in scripts:
        issues.extend(_validate_crawler_script(path))
        policy_issues = validate_generated_code_capabilities(path, role="crawler")
        if policy_issues:
            generated_code_capability_issues[path.name] = policy_issues
            issues.extend(policy_issues)
    if router is not None:
        issues.extend(_validate_module_exports(router, {"route_url"}, label="router"))
        policy_issues = validate_generated_code_capabilities(router, role="router")
        if policy_issues:
            generated_code_capability_issues[router.name] = policy_issues
            issues.extend(policy_issues)
    if plans is not None:
        required_plans = {entry.split(":", 1)[1] for entry in artifacts.plans}
        issues.extend(_validate_module_exports(plans, required_plans, label="plans"))
        policy_issues = validate_generated_code_capabilities(plans, role="plans")
        if policy_issues:
            generated_code_capability_issues[plans.name] = policy_issues
            issues.extend(policy_issues)

    plans_by_codec: dict[str, Plan] = {}
    templates_by_codec: dict[str, Template] = {}
    codec_sources: dict[str, str] = {}
    live_check_contract_issues: list[str] = []
    live_check_contracts: list[dict[str, object]] = []
    duplicate_stored_addresses: dict[str, list[dict[str, object]]] = {}
    duplicate_stored_address_targets: dict[str, list[str]] = {}
    duplicate_stored_address_counts: dict[str, int] = {}
    for path in codecs:
        try:
            raw = path.read_text(encoding="utf-8")
            codec_sources[path.name] = raw
            parsed = from_codec_html(raw)
            if to_codec_html(parsed) != raw:
                issues.append(f"{path.name}: codec text fixed-point failed")
            validate_stored_record_addresses(parsed)
            prepared = prepare_codec_template(parsed, apex_hostname=apex_hostname)
            templates_by_codec[path.name] = prepared
            plans_by_codec[path.name] = compile_codec_html(
                to_codec_html(prepared), cache=False
            )
        except StoredAddressCollisionError as exc:
            issues.append(f"{path.name}: {exc}")
            duplicate_stored_addresses[path.name] = [
                duplicate.to_json()
                for duplicate in exc.duplicates[:MAX_REPORTED_DUPLICATE_ADDRESSES]
            ]
            duplicate_stored_address_targets[path.name] = [
                duplicate.address for duplicate in exc.duplicates
            ]
            duplicate_stored_address_counts[path.name] = len(exc.duplicates)
        except Exception as exc:
            issues.append(f"{path.name}: {type(exc).__name__}: {str(exc)[:240]}")

    if strict_live_contract and templates_by_codec:
        passive_submission_calls: dict[str, bool] = {}
        for path in scripts:
            result = _generated_crawler_has_passive_submission_call(path)
            if result is not None:
                passive_submission_calls[path.name] = result
        live_check_contract_issues, live_check_contracts = _validate_live_check_contracts(
            artifacts,
            templates_by_codec,
            passive_submission_calls=passive_submission_calls,
        )
        issues.extend(live_check_contract_issues)

    target_routing: dict[str, object] = {
        "profile": "webarchiver-target-routing-v1",
        "status": "not_run",
        "passed": None,
        "reason": "strict_live_contract_disabled",
    }
    authored_route_url: Callable[[str], object] | None = None
    if strict_live_contract:
        target_routing["reason"] = "validation_prerequisites_failed"
        if (
            router is not None
            and router.name not in generated_code_capability_issues
            and not generated_code_path_issues
        ):
            try:
                from webarchiver.script_runtime.loader import load_script_module

                router_module = load_script_module(str(router))
                candidate = getattr(router_module, "route_url", None)
                if not callable(candidate):
                    raise RuntimeError("router route_url is not callable")
                authored_route_url = candidate
                target_routing = audit_code_owned_target_routing(
                    db,
                    apex_hostname=apex_hostname,
                    route_url=authored_route_url,
                    live_check_urls=(check.url for check in artifacts.live_checks),
                    query_identity_urls=(
                        check.url
                        for check in artifacts.live_checks
                        if check.page_role == "detail" and urlsplit(check.url).query
                    ),
                )
                target_routing["status"] = (
                    "ok" if target_routing.get("passed") is True else "failed"
                )
                if target_routing.get("passed") is not True:
                    issues.extend(target_routing_issue_messages(target_routing))
            except Exception as exc:
                issue = f"target routing validation error: {type(exc).__name__}"
                issues.append(issue)
                target_routing = {
                    "profile": "webarchiver-target-routing-v1",
                    "status": "failed",
                    "passed": False,
                    "issues": [issue],
                }

    source_capture_provenance: dict[str, object] = {
        "profile": "webarchiver-source-capture-provenance-v1",
        "status": "not_run",
        "passed": None,
        "reason": "strict_live_contract_disabled",
    }
    if strict_live_contract:
        source_capture_provenance["reason"] = "database_unavailable"
        provenance_prerequisites = (
            _session_has_bind(db)
            and isinstance(apex_domain_id, int)
            and not isinstance(apex_domain_id, bool)
            and apex_domain_id > 0
            and router is not None
            and router.name not in generated_code_capability_issues
            and not generated_code_path_issues
            and authored_route_url is not None
            and target_routing.get("passed") is True
            and len(templates_by_codec) == len(codecs)
        )
        if provenance_prerequisites:
            try:
                runtime_fields_by_crawler = {
                    f"{Path(codec_name).name.removesuffix('.codec.html')}.py": tuple(
                        TemplateContract.from_template(template)
                        .runtime_enrichment.fields
                    )
                    for codec_name, template in templates_by_codec.items()
                }
                source_capture_provenance = validate_source_capture_provenance(
                    db,
                    checks=artifacts.live_checks,
                    apex_domain_id=int(apex_domain_id),
                    route_url=authored_route_url,
                    capture_rows=capture_evidence_rows,
                    runtime_enrichment_fields_by_crawler=runtime_fields_by_crawler,
                )
                source_capture_provenance["status"] = (
                    "ok"
                    if source_capture_provenance.get("passed") is True
                    else "failed"
                )
                if source_capture_provenance.get("passed") is not True:
                    provenance_issues = source_capture_provenance.get("issues", ())
                    issues.extend(
                        f"source capture provenance: {str(item)[:300]}"
                        for item in provenance_issues
                    )
                    if not provenance_issues:
                        issues.append("source capture provenance validation failed")
            except Exception as exc:
                issue = (
                    "source capture provenance validation error: "
                    f"{type(exc).__name__}"
                )
                issues.append(issue)
                source_capture_provenance = {
                    "profile": "webarchiver-source-capture-provenance-v1",
                    "status": "failed",
                    "passed": False,
                    "issues": [issue],
                }
        elif (
            _session_has_bind(db)
            and isinstance(apex_domain_id, int)
            and apex_domain_id > 0
        ):
            source_capture_provenance["reason"] = "validation_prerequisites_failed"

    historical_sample_count = 0
    review_targets: dict[str, list[str]] = {}
    exact_equal_relation_targets: dict[str, list[dict[str, str]]] = {}
    exact_equal_relation_counts: dict[str, int] = {}
    shared_markup_targets: dict[str, list[dict[str, object]]] = {}
    shared_markup_counts: dict[str, int] = {}
    shared_markup_audits: dict[str, dict[str, object]] = {}
    shared_markup_evidence: dict[str, list[dict[str, object]]] = {}
    semantic_review_evidence: dict[str, list[dict[str, object]]] = {}
    historical_round_trip_failures: dict[str, list[dict[str, object]]] = {}
    runtime_contract_checks: list[dict[str, object]] = []
    runtime_contract_issues: list[dict[str, object]] = []
    overmask_issues: list[str] = []
    overmask_evidence: dict[str, dict[str, object]] = {}
    router_repair_targets: list[dict[str, object]] = []
    primary_content_evidence: list[dict[str, object]] = []
    primary_content_issues: list[str] = []
    if (
        isinstance(db, Session)
        and isinstance(apex_domain_id, int)
        and apex_domain_id > 0
        and storage_factory is not None
        # Never import or execute a generated router after its capability
        # policy failed.  Continue the data-only codec checks so the model gets
        # a useful combined report, but make this branch a real pre-import gate.
        and router is not None
        and router.name not in generated_code_capability_issues
        and not generated_code_path_issues
        and codecs
        and len(plans_by_codec) == len(codecs)
        and len(templates_by_codec) == len(codecs)
    ):
        samples: list[dict[str, object]] = []
        script_codecs: dict[str, str] = {}
        try:
            preferred_capture_ids = preferred_round_trip_capture_ids(
                artifacts.live_checks
            )
            samples = historical_html_samples_for_apex(
                db,
                apex_domain_id=apex_domain_id,
                storage_factory=storage_factory,
                limit=ROUND_TRIP_SAMPLE_LIMIT,
                preferred_capture_ids=preferred_capture_ids,
            )
            historical_sample_count = len(samples)
            if not samples:
                raise RuntimeError("no historical HTML samples")
            script_codecs = script_codec_names(
                scripts=[str(path) for path in scripts],
                codecs=[str(path) for path in codecs],
            )
            grouped = route_samples_to_codecs(
                samples,
                script_codecs=script_codecs,
                router_path=str(router),
            )
            missing = sorted(set(script_codecs.values()) - set(grouped))
            if missing:
                raise RuntimeError(
                    f"router left codec(s) without historical samples: {missing}"
                )
        except Exception as exc:
            issues.append(
                f"historical validation: {type(exc).__name__}: {str(exc)[:300]}"
            )
            router_repair_targets.append(
                _router_repair_target(
                    error=str(exc),
                    router_name=artifacts.router,
                    samples=samples,
                    script_codecs=script_codecs,
                    declared_routes=(
                        {"url": check.url, "script": check.crawler}
                        for check in artifacts.live_checks
                    ),
                )
            )
        else:
            if strict_live_contract:
                primary_content_issues, primary_content_evidence = (
                    _validate_primary_content_samples(
                        artifacts,
                        plans_by_codec,
                        grouped,
                        source_capture_provenance=source_capture_provenance,
                    )
                )
                issues.extend(primary_content_issues)
            for codec_name in sorted(grouped):
                codec_samples = grouped[codec_name]
                observations = observe_codec_round_trip_samples(
                    plans_by_codec[codec_name],
                    codec_samples,
                )
                failures = [row for row in observations if row.get("passed") is not True]
                if failures:
                    failures = _diagnose_codec_underfit_literal_anchors(
                        observations,
                        codec_samples,
                    )
                    historical_round_trip_failures[codec_name] = failures
                    issues.append(_historical_round_trip_issue(codec_name, failures))
                    continue

                if strict_live_contract:
                    overmask_issue, overmask_row = _overmask_audit(
                        codec_name,
                        templates_by_codec[codec_name],
                        plans_by_codec[codec_name],
                        codec_samples,
                    )
                    overmask_evidence[codec_name] = overmask_row
                    if overmask_issue:
                        overmask_issues.append(overmask_issue)
                        issues.append(overmask_issue)

                    contract_checks, contract_failures = (
                        _validate_runtime_contract_samples(
                            codec_name,
                            templates_by_codec[codec_name],
                            plans_by_codec[codec_name],
                            codec_samples,
                        )
                    )
                    runtime_contract_checks.extend(contract_checks)
                    runtime_contract_issues.extend(contract_failures)
                    issues.extend(
                        _runtime_contract_issue(row)
                        for row in contract_failures
                    )

                profile_rows: list[dict[str, object]] = []
                must_lift: list[dict[str, object]] = []
                try:
                    profile = profile_codec_holes(
                        to_codec_html(templates_by_codec[codec_name]),
                        codec_samples,
                    )
                    profile_rows = [
                        row
                        for row in profile.get("holes", [])
                        if isinstance(row, dict)
                    ]
                    markup_audit = audit_shared_markup_rows(
                        profile_rows,
                        page_size=SHARED_MARKUP_PAGE_SIZE,
                    )
                    raw_must_lift = markup_audit.get("must_lift_shared_markup")
                    must_lift = (
                        [row for row in raw_must_lift if isinstance(row, dict)]
                        if isinstance(raw_must_lift, list)
                        else []
                    )
                    shared_markup_audits[codec_name] = {
                        key: value
                        for key, value in markup_audit.items()
                        if key != "must_lift_shared_markup"
                    }
                    if must_lift:
                        shared_markup_targets[codec_name] = must_lift
                        shared_markup_counts[codec_name] = len(must_lift)
                        shared_markup_evidence[codec_name] = _profile_evidence(
                            profile_rows,
                            [str(row.get("field") or "") for row in must_lift],
                            contexts=_leaf_literal_contexts(
                                templates_by_codec[codec_name]
                            ),
                        )
                        issues.append(_shared_markup_issue(codec_name, must_lift))
                except Exception as exc:
                    issues.append(
                        f"{codec_name}: historical profile: {type(exc).__name__}: {str(exc)[:240]}"
                    )

                try:
                    relation_probe = copy.deepcopy(templates_by_codec[codec_name])
                    existing_derives = {
                        hole.field
                        for hole in relation_probe.walk_holes()
                        if hole.derive is not None
                    }
                    collapse_exact_equal_fields(
                        relation_probe,
                        [sample_html(sample) for sample in codec_samples],
                    )
                    exact_targets = [
                        {
                            "source": str(hole.derive[1]["field"]),
                            "target": hole.field,
                        }
                        for hole in relation_probe.walk_holes()
                        if hole.field not in existing_derives
                        and isinstance(hole.derive, list)
                        and len(hole.derive) == 2
                        and hole.derive[0] == "identity"
                        and isinstance(hole.derive[1], dict)
                        and isinstance(hole.derive[1].get("field"), str)
                    ]
                    if exact_targets:
                        exact_equal_relation_targets[codec_name] = exact_targets
                        exact_equal_relation_counts[codec_name] = len(exact_targets)
                        issues.append(
                            _exact_equal_relation_issue(codec_name, exact_targets)
                        )
                except Exception as exc:
                    issues.append(
                        f"{codec_name}: historical relations: {type(exc).__name__}: {str(exc)[:240]}"
                    )

                frozen_targets = (
                    semantic_review_targets.get(codec_name)
                    if semantic_review_targets is not None
                    else None
                )
                try:
                    semantic_review = review_generic_stored_fields(
                        codec_name,
                        templates_by_codec[codec_name],
                        plans_by_codec[codec_name],
                        codec_samples,
                        profile_rows=profile_rows,
                        target_fields=frozen_targets,
                        excluded_fields={
                            _leaf_name(str(row.get("field") or ""))
                            for row in must_lift
                        },
                    )
                    issue = semantic_review["issue"]
                    selected_targets = semantic_review["target_fields"]
                    review_targets[codec_name] = list(selected_targets)
                    if selected_targets:
                        semantic_review_evidence[codec_name] = list(
                            semantic_review["evidence"]
                        )
                    if issue:
                        issues.append(issue)
                except Exception as exc:
                    issues.append(
                        f"{codec_name}: historical semantics: {type(exc).__name__}: {str(exc)[:240]}"
                    )

    repair_targets, repair_target_page = _repair_targets(
        historical_round_trip_failures=historical_round_trip_failures,
        shared_markup_targets=shared_markup_targets,
        shared_markup_evidence=shared_markup_evidence,
        exact_equal_relation_targets=exact_equal_relation_targets,
        semantic_review_targets=review_targets,
        semantic_review_evidence=semantic_review_evidence,
        duplicate_stored_address_targets=duplicate_stored_address_targets,
        duplicate_stored_address_counts=duplicate_stored_address_counts,
        router_repair_targets=router_repair_targets,
        codec_sources=codec_sources,
    )

    report = {
        "profile": "webarchiver-agent-draft-validation-v1",
        "status": "ok" if not issues else "failed",
        "script_count": len(scripts),
        "codec_count": len(codecs),
        "active_crawl": {
            "worthwhile": bool(artifacts.active_crawl.worthwhile),
            "periodic_plan_count": sum(
                1
                for declaration in artifacts.plans.values()
                if (
                    isinstance(declaration, int)
                    and not isinstance(declaration, bool)
                )
                or (
                    isinstance(declaration, Mapping)
                    and declaration.get("interval_seconds") is not None
                )
            ),
            "passed": True,
        },
        "historical_sample_count": historical_sample_count,
        "historical_round_trip_failures": historical_round_trip_failures,
        "runtime_contract_checks": runtime_contract_checks,
        "runtime_contract_issues": runtime_contract_issues,
        "overmask_issues": overmask_issues,
        "overmask_evidence": overmask_evidence,
        "semantic_review_targets": review_targets,
        "semantic_review_evidence": semantic_review_evidence,
        "shared_markup_targets": shared_markup_targets,
        "shared_markup_evidence": shared_markup_evidence,
        "shared_markup_counts": shared_markup_counts,
        "shared_markup_audits": shared_markup_audits,
        "exact_equal_relation_targets": exact_equal_relation_targets,
        "exact_equal_relation_counts": exact_equal_relation_counts,
        "duplicate_stored_addresses": duplicate_stored_addresses,
        "duplicate_stored_address_targets": duplicate_stored_address_targets,
        "duplicate_stored_address_counts": duplicate_stored_address_counts,
        "repair_targets": repair_targets,
        "repair_targets_total": repair_target_page["total"],
        "repair_targets_omitted": repair_target_page["omitted"],
        "repair_target_page": repair_target_page,
        "router_repair_targets": router_repair_targets,
        "live_check_contracts": live_check_contracts,
        "live_check_contract_issues": live_check_contract_issues,
        "primary_content_evidence": primary_content_evidence,
        "primary_content_issues": primary_content_issues,
        "target_routing": target_routing,
        "induction_holdout": induction_holdout,
        "source_capture_provenance": source_capture_provenance,
        "generated_code_capability_policy": {
            "profile": _GENERATED_CODE_POLICY_PROFILE,
            "passed": not generated_code_capability_issues
            and not generated_code_path_issues,
            "inspected_files": [
                path.name
                for path in (
                    *scripts,
                    *([router] if router is not None else []),
                    *([plans] if plans is not None else []),
                )
            ],
            "declared_python_files": declared_python_files,
            "undeclared_python_files": undeclared_python_files,
            "path_issues": generated_code_path_issues,
            "issues": generated_code_capability_issues,
        },
        "artifact_sha256": {
            path.name: _sha256(path)
            for path in (
                *scripts,
                *codecs,
                *([router] if router is not None else []),
                *([plans] if plans is not None else []),
            )
        },
        "issues": issues,
    }
    if issues:
        raise DraftValidationError(issues, report)
    return report


def _validate_live_check_contracts(
    artifacts: FinishArtifacts,
    templates_by_codec: Mapping[str, Template],
    *,
    passive_submission_calls: Mapping[str, bool] | None = None,
) -> tuple[list[str], list[dict[str, object]]]:
    """Check declared live expectations against the codec contract they exercise.

    Live checks are authored by the model, so syntactic validation alone can
    accept a plausible but unexecutable contract (for example ``record_types``
    copied from a page label or a raw ``script.props[...]`` path).  The runtime
    record view is flat at codec boundaries; require names that the derived
    schema can actually expose and keep raw embedded/markup names out of the
    live gate.
    """
    issues: list[str] = []
    summaries: list[dict[str, object]] = []
    for check in artifacts.live_checks:
        crawler = str(check.crawler)
        codec_name = f"{Path(crawler).stem}.codec.html"
        template = templates_by_codec.get(codec_name)
        if template is None:
            issue = f"live check {crawler}: no matching codec contract"
            issues.append(issue)
            summaries.append({"crawler": crawler, "codec": codec_name, "issues": [issue]})
            continue

        record_types, known_fields = _codec_live_contract(template)
        runtime_enrichment = TemplateContract.from_template(
            template
        ).runtime_enrichment.fields
        check_issues: list[str] = []
        provisional_types = sorted(
            record_type
            for record_type in record_types
            if _PROVISIONAL_PAGE_TYPE_RE.fullmatch(record_type)
        )
        page_type = str(template.page_type or "")
        if _PROVISIONAL_PAGE_TYPE_RE.fullmatch(page_type) or provisional_types:
            check_issues.append(
                f"live check {crawler}: codec page/record type is provisional "
                f"({page_type!r}, {provisional_types}); use evidence-derived semantic names"
            )
        if str(check.page_type) != page_type:
            check_issues.append(
                f"live check {crawler}: page_type {check.page_type!r} does not "
                f"match codec page_type {page_type!r}"
            )
        missing_types = sorted(set(str(item) for item in check.record_types) - record_types)
        if missing_types:
            check_issues.append(
                f"live check {crawler}: record_types {missing_types} do not match codec types {sorted(record_types)}"
            )

        pagination = check.pagination
        requires_passive_submission = bool(check.discovery_links) or isinstance(
            pagination, NextUrlPagination
        )
        if (
            check.page_role == "listing"
            and requires_passive_submission
            and passive_submission_calls is not None
            and passive_submission_calls.get(crawler) is False
        ):
            check_issues.append(
                f"live check {crawler}: listing declares discovery or next-page "
                "URLs, but its crawler has no call to capture_routed_url, "
                "submit_url, or submit_urls; retaining or emitting URLs does not "
                "submit them to the passive flow"
            )
        if isinstance(pagination, NextUrlPagination):
            target_codec = f"{Path(pagination.target_crawler).stem}.codec.html"
            target_template = templates_by_codec.get(target_codec)
            if target_template is None:
                check_issues.append(
                    f"live check {crawler}: next_url target crawler "
                    f"{pagination.target_crawler!r} has no matching codec contract"
                )
            else:
                target_page_type = str(target_template.page_type or "")
                if target_page_type != page_type:
                    check_issues.append(
                        f"live check {crawler}: next_url target crawler "
                        f"{pagination.target_crawler!r} has codec page_type "
                        f"{target_page_type!r}, expected listing page_type "
                        f"{page_type!r}"
                    )
                target_record_types, target_known_fields = _codec_live_contract(
                    target_template
                )
                missing_target_types = sorted(
                    set(str(item) for item in check.record_types)
                    - target_record_types
                )
                if missing_target_types:
                    check_issues.append(
                        f"live check {crawler}: next_url target crawler "
                        f"{pagination.target_crawler!r} cannot satisfy record_types "
                        f"{missing_target_types}; target codec types are "
                        f"{sorted(target_record_types)}"
                    )
                for kind, fields in (
                    ("required_fields", check.required_fields),
                    ("media_fields", check.media_fields),
                    ("primary_content_fields", check.primary_content_fields),
                ):
                    missing_target_fields = sorted(
                        str(field)
                        for field in fields
                        if _live_field_contract_reason(
                            str(field), target_known_fields
                        )
                        is not None
                    )
                    if missing_target_fields:
                        check_issues.append(
                            f"live check {crawler}: next_url target crawler "
                            f"{pagination.target_crawler!r} cannot satisfy {kind} "
                            f"{missing_target_fields}; target codec known_fields are "
                            f"{sorted(target_known_fields)}"
                        )

        for kind, fields in (
            ("required_fields", check.required_fields),
            ("media_fields", check.media_fields),
            ("primary_content_fields", check.primary_content_fields),
        ):
            for field in fields:
                reason = (
                    _primary_field_contract_reason(
                        template,
                        str(field),
                        known_fields,
                    )
                    if kind == "primary_content_fields"
                    else _live_field_contract_reason(str(field), known_fields)
                )
                if reason is None:
                    continue
                check_issues.append(
                    f"live check {crawler}: {kind} field {field!r} is {reason}; "
                    "choose a flat declaration from live_check_contracts.known_fields "
                    "(the same list as validate_codec.live_contract.fields)"
                )
        if check.page_role == "detail" and not check.primary_content_fields:
            check_issues.append(
                f"live check {crawler}: detail page has no primary_content_fields; "
                "metadata-only fields do not prove detail completeness"
            )
        elif (
            check.page_role == "detail"
            and check.primary_content_fields
            and all(
                _looks_like_metadata_primary_field(field)
                for field in check.primary_content_fields
            )
        ):
            check_issues.append(
                f"live check {crawler}: primary_content_fields are metadata-only; "
                "declare the reader-facing body, structured content, or core media"
            )

        issues.extend(check_issues)
        summary = {
            "crawler": crawler,
            "codec": codec_name,
            "record_types": sorted(record_types),
            "known_fields": sorted(known_fields),
            "known_field_count": len(known_fields),
            "issues": check_issues,
        }
        if runtime_enrichment:
            summary["runtime_enrichment_fields"] = list(runtime_enrichment)
        summaries.append(summary)
    return issues, summaries


def _generated_crawler_has_passive_submission_call(path: Path) -> bool | None:
    """Return whether a parseable crawler can enter the passive URL flow.

    This deliberately proves only the presence of a possible call. Runtime live
    checks remain responsible for branches, arguments, targets, and receipts.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeError):
        return None

    callable_names = set(_PASSIVE_FLOW_SUBMISSION_CALLS)
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.level or str(node.module or "") != "webarchiver.script_api":
            continue
        for alias in node.names:
            if alias.name in _PASSIVE_FLOW_SUBMISSION_CALLS:
                callable_names.add(str(alias.asname or alias.name))

    return any(
        isinstance(node, ast.Call)
        and (
            isinstance(node.func, ast.Name)
            and node.func.id in callable_names
            or isinstance(node.func, ast.Attribute)
            and node.func.attr in _PASSIVE_FLOW_SUBMISSION_CALLS
        )
        for node in ast.walk(tree)
    )


def _codec_live_contract(template: Template) -> tuple[set[str], set[str]]:
    meta = template.meta if isinstance(template.meta, dict) else {}
    schema = meta.get("record_schema")
    record_types: set[str] = set()
    fields: set[str] = set()

    def add_schema(value: object, *, fallback_type: str | None = None) -> None:
        if not isinstance(value, dict):
            return
        record_type = value.get("record_type") or fallback_type
        if record_type:
            record_types.add(str(record_type))
        for key in ("required_fields", "optional_fields", "key_fields"):
            raw = value.get(key)
            if isinstance(raw, list):
                fields.update(str(item) for item in raw if str(item).strip())

    if isinstance(schema, dict) and isinstance(schema.get("oneof_forms"), dict):
        for name, form in schema["oneof_forms"].items():
            add_schema(form, fallback_type=str(name))
    else:
        add_schema(schema, fallback_type=str(meta.get("page_type") or "record"))
    fields.add("source_url")
    return record_types, fields


def _live_field_contract_reason(field: str, known_fields: set[str]) -> str | None:
    value = str(field or "").strip()
    if not value:
        return "empty"
    if value.casefold() in _LIVE_PROVENANCE_FIELDS:
        return None
    # Raw embedded paths and array-address syntax are not resolvable by the
    # record-view live checker and usually indicate an unprojected JSON blob.
    if value.startswith(("script.", "head.", "body.", "html.")) or any(
        marker in value for marker in ("[", "]", "~")
    ):
        return "a raw embedded path"
    leaf = value.rsplit(".", 1)[-1]
    if _is_generic_field_name(value) or _is_generic_field_name(leaf):
        return "a provisional generic name"
    if value in known_fields:
        return None
    return "not a flat field declared by the codec schema"


def _primary_field_contract_reason(
    template: Template,
    field: str,
    known_fields: set[str],
) -> str | None:
    reason = _live_field_contract_reason(field, known_fields)
    if reason is not None:
        return reason
    contexts = _codec_field_tag_contexts(template)
    locations = contexts.get(field, ())
    if locations and all(
        any(tag in _PRIMARY_METADATA_TAGS for tag in location)
        for location in locations
    ):
        return "present only in document metadata tags"
    return None


def _looks_like_metadata_primary_field(field: str) -> bool:
    parts = [part for part in re.split(r"[._-]+", str(field).strip().casefold()) if part]
    if not parts:
        return True
    return (
        parts[-1] in _PRIMARY_METADATA_FIELD_LEAVES
        or bool(set(parts[:-1]) & _PRIMARY_METADATA_FIELD_PREFIXES)
    )


def _validate_primary_content_samples(
    artifacts: FinishArtifacts,
    plans_by_codec: Mapping[str, Plan],
    grouped_samples: Mapping[str, list[dict | str]],
    *,
    source_capture_provenance: Mapping[str, object] | None = None,
) -> tuple[list[str], list[dict[str, object]]]:
    """Prove declared detail content is actually extracted from routed evidence."""
    issues: list[str] = []
    evidence: list[dict[str, object]] = []
    for check in artifacts.live_checks:
        if check.page_role != "detail":
            continue
        crawler = str(check.crawler)
        codec_name = f"{Path(crawler).stem}.codec.html"
        plan = plans_by_codec.get(codec_name)
        samples = list(grouped_samples.get(codec_name, ()))
        runtime_fields = (
            set(
                TemplateContract.from_template(plan.template)
                .runtime_enrichment.fields
            )
            if plan is not None
            else set()
        )
        codec_primary_fields = [
            field
            for field in check.primary_content_fields
            if field not in runtime_fields
        ]
        deferred_primary_fields = sorted(
            set(check.primary_content_fields) & runtime_fields
        )
        row: dict[str, object] = {
            "crawler": crawler,
            "codec": codec_name,
            "primary_content_fields": list(check.primary_content_fields),
            "sample_count": len(samples),
            "missing_by_sample": [],
        }
        if deferred_primary_fields:
            row["codec_primary_content_fields"] = codec_primary_fields
            row["runtime_enrichment_fields_deferred_to_live"] = (
                deferred_primary_fields
            )
            runtime_proof = _runtime_primary_provenance(
                check,
                deferred_primary_fields,
                source_capture_provenance,
            )
            if runtime_proof is None:
                issue = (
                    f"live check {crawler}: runtime-enriched primary content "
                    f"{deferred_primary_fields} has no valid structured auxiliary "
                    "source-capture provenance; declare the successful same-apex "
                    "API capture together with the routed HTML page, then prove "
                    "the fields in the live gate"
                )
                issues.append(issue)
                row["issues"] = [issue]
                evidence.append(row)
                continue
            row["runtime_enrichment_provenance"] = runtime_proof
            row["runtime_enrichment_validation"] = "deferred_to_live_gate"
        if check.primary_content_fields and not codec_primary_fields:
            # The static codec cannot prove these fields, but the source gate
            # has tied them to structured auxiliary evidence and the finish
            # path's live gate requires every declared primary field to be
            # present on the real runtime records.
            row["missing_by_sample"] = []
            evidence.append(row)
            continue
        if plan is None or not samples:
            issue = (
                f"live check {crawler}: detail primary content has no routed "
                "historical HTML evidence"
            )
            issues.append(issue)
            row["issues"] = [issue]
            evidence.append(row)
            continue

        missing_by_sample: list[dict[str, object]] = []
        extraction_errors: list[dict[str, object]] = []
        for index, sample in enumerate(samples):
            try:
                record = assert_extract(plan, sample_html(sample)).extracted
                flattened = _flatten_record(record)
            except Exception as exc:
                extraction_errors.append(
                    {
                        "index": index,
                        "capture_id": (
                            sample.get("capture_id")
                            if isinstance(sample, dict)
                            else None
                        ),
                        "error": f"{type(exc).__name__}: {str(exc)[:160]}",
                    }
                )
                continue
            missing = [
                field
                for field in codec_primary_fields
                if not any(
                    str(value).strip()
                    for value in flattened.get(str(field), ())
                )
            ]
            if missing:
                missing_by_sample.append(
                    {
                        "index": index,
                        "capture_id": (
                            sample.get("capture_id")
                            if isinstance(sample, dict)
                            else None
                        ),
                        "fields": missing,
                    }
                )
        row["missing_by_sample"] = missing_by_sample
        if extraction_errors:
            row["extraction_errors"] = extraction_errors
        if missing_by_sample or extraction_errors:
            issue = (
                f"live check {crawler}: primary_content_fields are not present "
                f"on every routed detail sample"
            )
            issues.append(issue)
            row["issues"] = [issue]
        else:
            row["issues"] = []
        evidence.append(row)
    return issues, evidence


def _runtime_primary_provenance(
    check: Any,
    fields: Sequence[str],
    report: Mapping[str, object] | None,
) -> dict[str, object] | None:
    """Return compact proof that runtime primary fields have API evidence.

    This proves only the static half of the contract.  The draft live gate is
    still authoritative for whether the generated crawler actually emits each
    field on real records.
    """

    if not isinstance(report, Mapping) or report.get("passed") is not True:
        return None
    rows = report.get("checks")
    if not isinstance(rows, list):
        return None
    declared_ids = [int(item) for item in getattr(check, "source_capture_ids", ())]
    for raw_row in rows:
        if not isinstance(raw_row, Mapping):
            continue
        if (
            raw_row.get("passed") is not True
            or str(raw_row.get("url") or "") != str(getattr(check, "url", ""))
            or str(raw_row.get("crawler") or "")
            != str(getattr(check, "crawler", ""))
            or list(raw_row.get("declared_capture_ids") or ()) != declared_ids
        ):
            continue
        runtime_fields = {
            str(item)
            for item in raw_row.get("runtime_enrichment_fields", ())
            if str(item).strip()
        }
        if not set(str(field) for field in fields).issubset(runtime_fields):
            return None
        auxiliary = [
            item
            for item in raw_row.get("auxiliary", ())
            if isinstance(item, Mapping)
            and item.get("declaration") == "runtime_enrichment"
        ]
        if not auxiliary:
            return None
        return {
            "fields": list(fields),
            "auxiliary_capture_ids": [
                int(item["capture_id"])
                for item in auxiliary
                if isinstance(item.get("capture_id"), int)
                and not isinstance(item.get("capture_id"), bool)
            ],
            "auxiliary_capture_kinds": sorted(
                {
                    str(item.get("capture_kind") or "")
                    for item in auxiliary
                    if str(item.get("capture_kind") or "")
                }
            ),
            "content_types": sorted(
                {
                    str(item.get("content_type") or "")
                    for item in auxiliary
                    if str(item.get("content_type") or "")
                }
            ),
            "live_gate_required": True,
        }
    return None


def _overmask_audit(
    codec_name: str,
    template: Template,
    plan: Plan,
    samples: Sequence[dict | str],
) -> tuple[str | None, dict[str, object]]:
    """Reject codecs whose round-trip success hides structural overmasking.

    A codec can pass byte round-trip while extracting nothing: every subtree
    behind ``assert-depth=none``/``self``/``opaque`` masks the page instead of
    proving it. This audit fails deterministically when routed samples yield an
    empty stored record or when declared masks cover nearly the whole page, so
    static validation can no longer report success on extraction that never
    happened.
    """

    stored_fields = {
        hole.field
        for hole in template.walk_holes()
        if hole.stored and not hole.opaque and hole.extract
    }
    per_sample: list[dict[str, object]] = []
    empty_samples = 0
    overmasked_samples = 0
    for index, sample in enumerate(samples):
        html = sample_html(sample)
        page_bytes = len(html.encode("utf-8"))
        try:
            result = assert_extract(plan, html)
        except Exception:
            # Extraction errors surface through the round-trip gate already.
            continue
        field_keys = [
            key
            for key, value in _flatten_record(result.extracted).items()
            if key.rsplit(".", 1)[-1] not in _LIVE_PROVENANCE_FIELDS
            and any(str(item).strip() for item in value)
        ]
        masked_bytes = sum(
            max(0, int(mask.page_end) - int(mask.page_start))
            for mask in result.masks
        )
        masked_ratio = (masked_bytes / page_bytes) if page_bytes else 0.0
        sample_row: dict[str, object] = {
            "sample_index": index,
            "capture_id": (
                sample.get("capture_id") if isinstance(sample, dict) else None
            ),
            "extracted_field_key_count": len(field_keys),
            "masked_bytes": masked_bytes,
            "page_bytes": page_bytes,
            "masked_ratio": round(masked_ratio, 4),
        }
        if not field_keys:
            empty_samples += 1
            sample_row["extracted_field_keys"] = []
        if masked_ratio >= _OVERMASK_PAGE_RATIO:
            overmasked_samples += 1
            sample_row["overmasked"] = True
            sample_row["mask_fields"] = sorted(
                {str(mask.field) for mask in result.masks}
            )[:_MAX_OVERMASK_FIELD_EVIDENCE]
        per_sample.append(sample_row)
    evidence: dict[str, object] = {
        "codec": codec_name,
        "stored_field_count": len(stored_fields),
        "sample_count": len(per_sample),
        "empty_record_samples": empty_samples,
        "overmasked_samples": overmasked_samples,
        "samples": per_sample,
    }
    if per_sample and empty_samples == len(per_sample):
        return (
            f"{codec_name}: extraction is empty on every routed sample "
            "(field_key_count=0 beyond provenance); round-trip success came "
            "from masking, not extraction — narrow assert-depth=none/opaque "
            "scopes and declare real data holes",
            evidence,
        )
    if per_sample and overmasked_samples == len(per_sample):
        return (
            f"{codec_name}: declared masks cover >="
            f"{int(_OVERMASK_PAGE_RATIO * 100)}% of every routed page; "
            "the codec asserts almost nothing — replace broad "
            "assert-depth=none/self/opaque scopes with structural assertions "
            "and extracted fields",
            evidence,
        )
    if not stored_fields:
        return (
            f"{codec_name}: codec declares no stored extractable fields; "
            "every hole is opaque, derived, default, or extract=false",
            evidence,
        )
    return None, evidence


def _validate_runtime_contract_samples(
    codec_name: str,
    template: Template,
    plan: Plan,
    samples: Sequence[dict | str],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Exercise record and render assertions on routed historical evidence.

    Round-trip validation proves reconstruction, but it does not prove that
    runtime defaults accept the extracted record or that the declared render
    fields survive public sanitization.  This deterministic audit uses only the
    codec-owned data path, so it is safe during draft validation and catches
    contract failures before staging/live execution.
    """

    contract = TemplateContract.from_template(template)
    enrichment_fields = tuple(contract.runtime_enrichment.fields)
    historical_contract = _contract_without_runtime_enrichment(contract)
    checks: list[dict[str, object]] = []
    failures: list[dict[str, object]] = []
    for index, sample in enumerate(samples):
        capture_id = sample.get("capture_id") if isinstance(sample, dict) else None
        source_url = str(sample.get("url") or "") if isinstance(sample, dict) else ""
        row: dict[str, object] = {
            "codec": codec_name,
            "sample_index": index,
            "capture_id": capture_id,
            "url": source_url[:300],
            "record_view": False,
            "render": False,
        }
        try:
            extracted = assert_extract(plan, sample_html(sample)).extracted
            record = project_record_view(
                {"source_url": source_url, **extracted},
                historical_contract,
            )
            assert_record_view(record, historical_contract)
            row["record_view"] = True
            if enrichment_fields:
                row["runtime_enrichment_fields_deferred_to_live"] = list(
                    enrichment_fields
                )
            rendered = {
                "html": sanitize(render(plan, historical_contract.codec_render_record(record))),
                "record_keys": [source_url],
                "record_type": contract.record_schema_for(record).record_type,
                "template_version": "codec.html",
            }
            assert_render_contains_record(rendered, record, historical_contract)
            row["render"] = True
            row["status"] = "ok"
        except Exception as exc:
            failure_kind = (
                exc.failure_kind
                if isinstance(exc, SiteAiAssertionError)
                else type(exc).__name__
            )
            failure: dict[str, object] = {
                **row,
                "status": "failed",
                "failure_kind": failure_kind,
                "message": str(exc)[:_MAX_VALIDATION_ISSUE_CHARS],
            }
            if isinstance(exc, SiteAiAssertionError) and exc.evidence:
                failure["evidence"] = exc.evidence
            failures.append(failure)
            row = failure
        checks.append(row)
    return checks, failures


def _contract_without_runtime_enrichment(
    contract: TemplateContract,
) -> TemplateContract:
    """Project a contract onto what historical HTML can prove deterministically."""

    runtime_fields = set(contract.runtime_enrichment.fields)
    if not runtime_fields:
        return contract
    meta = contract.meta.model_copy(deep=True)
    schemas = (
        list(meta.record_schema.oneof_forms.values())
        if isinstance(meta.record_schema, OneOfRecordSchemaContract)
        else [meta.record_schema]
    )
    for schema in schemas:
        schema.required_fields = [
            field for field in schema.required_fields if field not in runtime_fields
        ]
        schema.optional_fields = [
            field for field in schema.optional_fields if field not in runtime_fields
        ]
        schema.key_fields = [
            field for field in schema.key_fields if field not in runtime_fields
        ] or ["source_url"]
    projected_fields = {
        field
        for schema in schemas
        for field in (*schema.required_fields, *schema.optional_fields)
    }
    if not projected_fields & {"body", "content", "text"}:
        meta.runtime_asserts.body_not_empty = False
        meta.runtime_asserts.body_min_chars = 0
    if "title" not in projected_fields:
        meta.runtime_asserts.title_min_chars = 0
    meta.runtime_asserts.render_must_include = [
        field
        for field in meta.runtime_asserts.render_must_include
        if field not in runtime_fields
    ]
    return TemplateContract(
        meta=meta,
        oneof_field=getattr(contract, "_oneof_field", None),
        oneof_forms=getattr(contract, "_oneof_forms", ()),
    )


def _runtime_contract_issue(row: Mapping[str, object]) -> str:
    codec = str(row.get("codec") or "codec")
    capture_id = row.get("capture_id")
    sample = (
        f"capture {capture_id}"
        if isinstance(capture_id, int) and not isinstance(capture_id, bool)
        else f"sample {row.get('sample_index')}"
    )
    kind = str(row.get("failure_kind") or "runtime_contract")
    message = str(row.get("message") or "runtime contract failed")
    return f"{codec}: historical runtime contract {sample} failed {kind}: {message}"[
        :_MAX_VALIDATION_ISSUE_CHARS
    ]


def _codec_field_tag_contexts(template: Template) -> dict[str, tuple[tuple[str, ...], ...]]:
    """Return enclosing HTML tag names for each rendered codec marker.

    This intentionally inspects only the renderable body, not the JSON config
    block. A primary field is valid when it is backed by a reader-facing body,
    structured carrier, or media marker; a marker that occurs solely in
    ``meta``, ``link``, ``title`` (or equivalent document metadata tags) is not
    sufficient evidence for a detail contract.
    """
    source = to_codec_html(template)
    body = source.split("</script>\n", 1)[1] if "</script>\n" in source else source
    contexts: dict[str, list[tuple[str, ...]]] = {}
    stack: list[str] = []

    def record(raw: str, tags: tuple[str, ...]) -> None:
        for match in _CODEC_MARKER_FIELD_RE.finditer(raw):
            contexts.setdefault(match.group(1), []).append(tags)
        for pattern in _CODEC_CONTROL_FIELD_RES:
            for match in pattern.finditer(raw):
                contexts.setdefault(match.group(1), []).append(tags)

    for token in tokenize(body):
        if token.kind == "open":
            tags = (*stack, token.name)
            record(token.raw, tags)
            stack.append(token.name)
        elif token.kind == "void":
            record(token.raw, (*stack, token.name))
        elif token.kind == "rawtext":
            record(token.raw, (*stack, token.name))
        elif token.kind == "close":
            record(token.raw, tuple(stack))
            for index in range(len(stack) - 1, -1, -1):
                if stack[index] == token.name:
                    del stack[index:]
                    break
        else:
            record(token.raw, tuple(stack))
    return {field: tuple(locations) for field, locations in contexts.items()}


def _historical_round_trip_issue(
    codec_name: str,
    failures: list[dict[str, object]],
) -> str:
    indices = ",".join(str(row.get("index")) for row in failures[:8])
    if len(failures) > 8:
        indices += f",+{len(failures) - 8}"
    capture_ids = ",".join(
        str(row["capture_id"])
        for row in failures[:8]
        if isinstance(row.get("capture_id"), int)
        and not isinstance(row.get("capture_id"), bool)
    )
    if len(failures) > 8:
        capture_ids += f",+{len(failures) - 8}"
    detail = next(
        (
            str(row.get("drift_hint") or "")
            for row in failures
            if str(row.get("drift_hint") or "")
        ),
        "",
    )
    if not detail:
        first = failures[0]
        error = first.get("error")
        detail = (
            str(error.get("message") or "")
            if isinstance(error, dict)
            else f"status={first.get('status')}, round_trip_equal={first.get('round_trip_equal')}"
        )
    return (
        f"{codec_name}: historical assert/round-trip failed "
        f"sample_indices=[{indices}], capture_ids=[{capture_ids}]: "
        f"{detail}"
    )[:_MAX_VALIDATION_ISSUE_CHARS]


def _profile_evidence(
    rows: list[dict[str, object]],
    fields: list[str],
    *,
    contexts: dict[str, str],
) -> list[dict[str, object]]:
    evidence: list[dict[str, object]] = []
    for field in dict.fromkeys(fields):
        matches = [
            row
            for row in rows
            if str(row.get("field") or "") == field
            or _leaf_name(str(row.get("field") or "")) == _leaf_name(field)
        ]
        for row in matches[:3]:
            values = row.get("values")
            bounded_values: list[object] = []
            value_metadata: list[dict[str, object]] = []
            for index, value in enumerate(
                (values if isinstance(values, list) else [])[:3]
            ):
                bounded, metadata = _bounded_repair_value(value)
                bounded_values.append(bounded)
                if metadata is not None:
                    value_metadata.append({"index": index, **metadata})
            leaf = _leaf_name(str(row.get("field") or field))
            markup_samples = _bounded_markup_samples(row.get("markup_samples"))
            evidence.append(
                {
                    key: value
                    for key, value in {
                        "field": row.get("field") or field,
                        "present_on": row.get("present_on"),
                        "occurrences": row.get("occurrences"),
                        "distinct": row.get("distinct"),
                        "values": bounded_values,
                        "value_metadata": value_metadata,
                        "markup_samples": markup_samples,
                        "markup": row.get("markup"),
                        "literal_context": contexts.get(leaf),
                    }.items()
                    if value not in (None, [], {})
                }
            )
    return evidence


def _repair_targets(
    *,
    historical_round_trip_failures: dict[str, list[dict[str, object]]],
    shared_markup_targets: dict[str, list[dict[str, object]]],
    shared_markup_evidence: dict[str, list[dict[str, object]]],
    exact_equal_relation_targets: dict[str, list[dict[str, str]]],
    semantic_review_targets: dict[str, list[str]],
    semantic_review_evidence: dict[str, list[dict[str, object]]],
    duplicate_stored_address_targets: dict[str, list[str]],
    duplicate_stored_address_counts: dict[str, int],
    router_repair_targets: Sequence[dict[str, object]] = (),
    codec_sources: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    targets: list[dict[str, object]] = []
    targets.extend(router_repair_targets)
    for codec_name in sorted(historical_round_trip_failures):
        targets.extend(
            _historical_drift_targets(
                codec_name,
                historical_round_trip_failures[codec_name],
            )
        )
    for codec_name in sorted(shared_markup_targets):
        evidence = {
            str(row.get("field") or ""): row
            for row in shared_markup_evidence.get(codec_name, [])
        }
        for row in shared_markup_targets[codec_name]:
            field = str(row.get("field") or "")
            targets.append(
                {
                    key: value
                    for key, value in {
                        "codec": codec_name,
                        "kind": "lift_shared_markup",
                        "field": field,
                        "common_tags": row.get("common_tags"),
                        "common_shape": row.get("common_shape"),
                        "shape_count": row.get("shape_count"),
                        "profiled_values": row.get("markup_values"),
                        "evidence": evidence.get(field),
                    }.items()
                    if value not in (None, [], {})
                }
            )
    for codec_name in sorted(exact_equal_relation_targets):
        targets.extend(
            {
                "codec": codec_name,
                "kind": "identity_derive",
                "source": row["source"],
                "field": row["target"],
            }
            for row in exact_equal_relation_targets[codec_name]
        )
    for codec_name in sorted(semantic_review_targets):
        targets.extend(
            generic_stored_field_repair_targets(
                codec_name,
                semantic_review_targets[codec_name],
                semantic_review_evidence.get(codec_name, []),
            )
        )
    for codec_name in sorted(duplicate_stored_address_targets):
        addresses = duplicate_stored_address_targets[codec_name]
        total_addresses = len(addresses)
        for offset in range(0, total_addresses, MAX_DUPLICATE_STORED_ADDRESS_TARGETS):
            chunk = addresses[
                offset : offset + MAX_DUPLICATE_STORED_ADDRESS_TARGETS
            ]
            target: dict[str, object] = {
                "codec": codec_name,
                "kind": "unique_record_addresses",
                "addresses": chunk,
                "count": duplicate_stored_address_counts.get(
                    codec_name, total_addresses
                ),
            }
            if total_addresses > len(chunk):
                target.update(
                    {
                        "address_offset": offset,
                        "address_total": total_addresses,
                    }
                )
            targets.append(target)
    if codec_sources:
        targets = [
            _repair_target_with_codec_span(target, codec_sources)
            for target in targets
        ]
    total = len(targets)
    page = targets[:_MAX_REPAIR_TARGETS]
    omitted = total - len(page)
    return page, {
        "limit": _MAX_REPAIR_TARGETS,
        "returned": len(page),
        "total": total,
        "omitted": omitted,
        "has_more": omitted > 0,
        "page_complete": True,
        "evidence_truncated": _contains_truncated_repair_value(page),
    }


def _bounded_markup_samples(value: object) -> list[dict[str, object]]:
    samples: list[dict[str, object]] = []
    for raw in (
        value if isinstance(value, list) else []
    )[:_MAX_REPAIR_MARKUP_SAMPLES]:
        if not isinstance(raw, dict):
            continue
        excerpt = str(raw.get("excerpt") or "")
        samples.append(
            {
                key: item
                for key, item in {
                    "chars": raw.get("chars"),
                    "sha256": raw.get("sha256"),
                    "truncated": raw.get("truncated"),
                    "range": raw.get("range"),
                    "anchor_tags": raw.get("anchor_tags"),
                    "excerpt": _bounded_text(
                        excerpt,
                        limit=_MAX_REPAIR_MARKUP_SAMPLE_CHARS,
                        collapse=False,
                    ),
                }.items()
                if item not in (None, [], {})
            }
        )
    return samples


def _repair_target_with_codec_span(
    target: dict[str, object],
    codec_sources: Mapping[str, str],
) -> dict[str, object]:
    evidence = target.get("evidence")
    if isinstance(evidence, dict) and "markup_samples" in evidence:
        target = {
            **target,
            "evidence": {
                **evidence,
                "markup_samples": _bounded_markup_samples(
                    evidence.get("markup_samples")
                ),
            },
        }
    kind = target.get("kind")
    if kind not in {
        "historical_drift",
        "codec_underfit_literal_anchor",
        "codec_route_structure_mismatch",
        "historical_sample_failure",
        "lift_shared_markup",
        "resolve_generic_field",
        "identity_derive",
    }:
        return target
    codec_name = str(target.get("codec") or "")
    source = codec_sources.get(codec_name)
    if not source:
        return target
    enriched = {
        **target,
        "codec_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
    }
    if kind in {
        "historical_sample_failure",
        "codec_route_structure_mismatch",
    }:
        return enriched

    field = str(target.get("field") or "")
    if kind in {"historical_drift", "codec_underfit_literal_anchor"}:
        expected = target.get("expected")
        if target.get("drift_kind") == "anchor" and isinstance(expected, str) and expected:
            try:
                enriched["codec_span"] = codec_literal_span(
                    source,
                    expected,
                    field=field,
                    context_chars=180,
                    max_spans=2,
                )
                return enriched
            except CodecSpanEvidenceError:
                pass
        if not field or field == "*":
            return enriched
    elif not field:
        return enriched
    try:
        span = codec_marker_spans(
            source,
            (field,),
            context_chars=180,
            max_spans=1,
        )[field]
    except CodecSpanEvidenceError:
        return enriched
    return {
        **enriched,
        "codec_span": span,
    }


def _router_repair_target(
    *,
    error: str,
    router_name: str,
    samples: list[dict[str, object]],
    script_codecs: dict[str, str],
    declared_routes: Sequence[Mapping[str, object]] = (),
) -> dict[str, object]:
    urls = [
        str(sample.get("url"))
        for sample in samples
        if isinstance(sample.get("url"), str) and str(sample.get("url")).strip()
    ][:8]
    allowed_scripts = sorted(
        Path(path).name for path in script_codecs if Path(path).name.endswith(".py")
    ) or ["0.py"]
    expected_routes: list[dict[str, str]] = []
    seen_expected_urls: set[str] = set()
    for raw_route in declared_routes:
        url = str(raw_route.get("url") or "").strip()
        script = Path(str(raw_route.get("script") or "")).name
        if (
            not url
            or url in seen_expected_urls
            or script not in allowed_scripts
        ):
            continue
        seen_expected_urls.add(url)
        expected_routes.append({"url": url[:300], "script": script})
        if len(expected_routes) >= 8:
            break
    # With one authored crawler there is no routing ambiguity, so historical
    # samples can safely be projected as exact expectations.  For a multi-codec
    # package, never invent a mapping to the first script: only the model's
    # validated live-check declarations are authoritative assignments.
    if len(allowed_scripts) == 1:
        for url in urls:
            if url in seen_expected_urls:
                continue
            seen_expected_urls.add(url)
            expected_routes.append({"url": url, "script": allowed_scripts[0]})

    structure_groups = []
    for group in induction_capture_groups(samples)[:8]:
        captures = group.get("captures")
        structure_groups.append(
            {
                key: value
                for key, value in {
                    "group_id": group.get("group_id"),
                    "route_pattern": group.get("route_pattern"),
                    "capture_ids": list(group.get("capture_ids", []))[:10],
                    "recommended_capture_ids": list(
                        group.get("recommended_capture_ids", [])
                    )[:10],
                    "sample_urls": [
                        str(capture.get("url") or "")[:300]
                        for capture in (
                            captures if isinstance(captures, list) else []
                        )[:4]
                        if isinstance(capture, Mapping)
                        and str(capture.get("url") or "").strip()
                    ],
                }.items()
                if value not in (None, [], "")
            }
        )

    target: dict[str, object] = {
        "kind": "router_contract",
        "file": router_name,
        "error": _bounded_text(error, limit=300, collapse=True),
        "required_export": "route_url",
        "allowed_scripts": allowed_scripts,
        "sample_urls": urls,
        "required_action": (
            "replace route_url so every declared expected route and every distinct "
            "evidence-backed structure group maps to its paired numbered crawler; "
            "do not route all groups to the first crawler"
            if len(allowed_scripts) > 1
            else "replace route_url so the evidence-backed route shape maps to the "
            "only authored numbered crawler"
        ),
        "replace_entire_file": True,
    }
    if expected_routes:
        target["expected_routes"] = expected_routes
    if structure_groups:
        target["structure_groups"] = structure_groups
    return target


def _historical_drift_targets(
    codec_name: str,
    failures: list[dict[str, object]],
) -> list[dict[str, object]]:
    grouped: dict[str, dict[str, object]] = {}
    fallback: list[dict[str, object]] = []
    for failure in failures:
        raw_drift = failure.get("drift")
        drift = [row for row in raw_drift if isinstance(row, dict)] if isinstance(raw_drift, list) else []
        causal_slots = [
            row
            for row in drift
            if row.get("kind") == "slot" and row.get("reason") == "slot_absent"
        ]
        actionable = causal_slots or drift
        if not actionable:
            error, error_meta = _bounded_repair_value(failure.get("error"))
            round_trip_difference = failure.get("round_trip_difference")
            fallback.append(
                {
                    "codec": codec_name,
                    "kind": "historical_sample_failure",
                    "status": failure.get("status"),
                    "round_trip_equal": failure.get("round_trip_equal"),
                    "sample": _repair_sample(failure),
                    **({"error": error} if failure.get("error") is not None else {}),
                    **({"error_meta": error_meta} if error_meta is not None else {}),
                    **(
                        {"round_trip_difference": round_trip_difference}
                        if isinstance(round_trip_difference, dict)
                        else {}
                    ),
                }
            )
            continue
        for row in actionable:
            diagnosis = failure.get("diagnosis")
            diagnosis_hint = (
                diagnosis
                if isinstance(diagnosis, dict)
                and diagnosis.get("classification")
                in {
                    "codec_underfit_literal_anchor",
                    "codec_route_structure_mismatch",
                }
                and row.get("kind") == "route"
                and row.get("reason") == "root_anchor_absent"
                else None
            )
            raw_expected = row.get("expected")
            raw_observed = row.get("observed")
            expected, expected_meta = _bounded_repair_value(raw_expected)
            observed, observed_meta = _bounded_repair_value(raw_observed)
            field = _normalized_drift_field(row.get("field"))
            key = json.dumps(
                [
                    field,
                    row.get("kind"),
                    row.get("reason"),
                    _repair_value_fingerprint(raw_expected),
                    _repair_value_fingerprint(raw_observed),
                    diagnosis_hint.get("classification")
                    if diagnosis_hint
                    else None,
                    diagnosis_hint.get("structure_group_id")
                    if diagnosis_hint
                    else None,
                ],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            target = grouped.get(key)
            if target is None:
                target = {
                    "codec": codec_name,
                    "kind": (
                        str(diagnosis_hint["classification"])
                        if diagnosis_hint
                        else "historical_drift"
                    ),
                    "field": field,
                    "drift_kind": str(row.get("kind") or "unknown")[:40],
                    "reason": str(row.get("reason") or "unknown")[:80],
                    "expected": expected,
                    "observed": observed,
                    "samples": [],
                }
                if diagnosis_hint:
                    target.update(
                        {
                            "required_action": diagnosis_hint["required_action"],
                            "successful_capture_ids": diagnosis_hint[
                                "successful_capture_ids"
                            ],
                            "failing_capture_ids": diagnosis_hint[
                                "failing_capture_ids"
                            ],
                            "structure_group_id": diagnosis_hint[
                                "structure_group_id"
                            ],
                            "recommended_capture_ids": diagnosis_hint[
                                "recommended_capture_ids"
                            ],
                        }
                    )
                if expected_meta is not None:
                    target["expected_meta"] = expected_meta
                if observed_meta is not None:
                    target["observed_meta"] = observed_meta
                if (
                    (expected_meta is not None or observed_meta is not None)
                    and isinstance(raw_expected, str)
                    and isinstance(raw_observed, str)
                    and raw_expected != raw_observed
                ):
                    target["first_difference"] = _first_string_difference(
                        raw_expected,
                        raw_observed,
                    )
                grouped[key] = target
            samples = target["samples"]
            if isinstance(samples, list) and len(samples) < 8:
                sample = _repair_sample(failure)
                if sample not in samples:
                    samples.append(sample)
    return [*grouped.values(), *fallback]


def _diagnose_codec_underfit_literal_anchors(
    observations: list[dict[str, object]],
    samples: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Diagnose a literal underfit or a router that merged distinct structures."""

    groups = induction_capture_groups(samples)
    group_by_capture = {
        int(capture_id): group
        for group in groups
        for capture_id in group.get("capture_ids", [])
        if isinstance(capture_id, int) and not isinstance(capture_id, bool)
    }
    successful_by_group: dict[str, list[int]] = {}
    for observation in observations:
        capture_id = observation.get("capture_id")
        group = group_by_capture.get(capture_id) if isinstance(capture_id, int) else None
        if group is None or observation.get("passed") is not True:
            continue
        successful_by_group.setdefault(str(group["group_id"]), []).append(capture_id)
    all_successful_capture_ids = sorted(
        {
            capture_id
            for capture_ids in successful_by_group.values()
            for capture_id in capture_ids
        }
    )

    diagnosed: list[dict[str, object]] = []
    for observation in observations:
        if observation.get("passed") is True:
            continue
        row = dict(observation)
        drift = row.get("drift")
        has_root_anchor_failure = isinstance(drift, list) and any(
            isinstance(item, dict)
            and item.get("kind") == "route"
            and item.get("reason") == "root_anchor_absent"
            for item in drift
        )
        capture_id = row.get("capture_id")
        group = group_by_capture.get(capture_id) if isinstance(capture_id, int) else None
        if not has_root_anchor_failure or group is None:
            diagnosed.append(row)
            continue
        group_id = str(group["group_id"])
        same_group_successful_capture_ids = successful_by_group.get(group_id, [])
        failing_capture_ids = [
            int(candidate.get("capture_id"))
            for candidate in observations
            if isinstance(candidate.get("capture_id"), int)
            and candidate.get("passed") is not True
            and group_by_capture.get(candidate.get("capture_id")) is group
        ]
        if same_group_successful_capture_ids:
            classification = "codec_underfit_literal_anchor"
            relevant_successful_capture_ids = same_group_successful_capture_ids
            required_action = (
                "router already assigned this same route/DOM structure; re-induce or merge the "
                "codec using different URL instances from recommended_capture_ids so changing "
                "page values become fields instead of root literals"
            )
        elif relevant_successful_capture_ids := [
            capture_id
            for capture_id in all_successful_capture_ids
            if capture_id not in failing_capture_ids
        ]:
            classification = "codec_route_structure_mismatch"
            required_action = (
                "router assigned this crawler/codec to a different observed structure group; "
                "create a separate numbered crawler/codec pair from recommended_capture_ids "
                "and split route_url by the evidence-backed route shape; do not change "
                "page_type or URL patterns to hide DOM drift"
            )
        elif len(groups) > 1:
            classification = "codec_route_structure_mismatch"
            relevant_successful_capture_ids = []
            required_action = (
                "this crawler/codec validates none of the multiple observed structure groups; "
                "choose one evidence-backed group and re-induce the current codec from its "
                "recommended_capture_ids, then create separate numbered crawler/codec pairs "
                "for every other distinguishable route group; do not change page_type or URL "
                "patterns to hide DOM drift"
            )
        else:
            classification = "codec_underfit_literal_anchor"
            relevant_successful_capture_ids = []
            required_action = (
                "the codec validates no capture in this sole observed route/DOM structure; "
                "re-induce or merge it from different URL instances in "
                "recommended_capture_ids so changing page values become fields instead of "
                "root literals"
            )
        row["diagnosis"] = {
            "classification": classification,
            "structure_group_id": group_id,
            "successful_capture_ids": sorted(
                set(relevant_successful_capture_ids)
            ),
            "failing_capture_ids": sorted(set(failing_capture_ids)),
            "recommended_capture_ids": list(group.get("recommended_capture_ids", [])),
            "required_action": required_action,
        }
        diagnosed.append(row)
    return diagnosed


def _normalized_drift_field(value: object) -> str:
    field = str(value or "").strip().rstrip(".")
    return field or "*"


def _repair_sample(row: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in {
            "index": row.get("index"),
            "capture_id": row.get("capture_id"),
            "url": _bounded_text(row.get("url") or "", limit=300),
        }.items()
        if value not in (None, "")
    }


def _bounded_repair_value(
    value: object,
) -> tuple[object, dict[str, object] | None]:
    if value is None:
        return None, None
    representation, text = _canonical_repair_value(value)
    if len(text) <= _MAX_REPAIR_VALUE_CHARS:
        return value, None
    encoded = text.encode("utf-8")
    return _bounded_text(
        text,
        limit=_MAX_REPAIR_VALUE_CHARS,
        collapse=False,
    ), {
        "representation": representation,
        "original_chars": len(text),
        "original_utf8_bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "truncated": True,
    }


def _canonical_repair_value(value: object) -> tuple[str, str]:
    if isinstance(value, str):
        return "text", value
    try:
        return "canonical_json", json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        return f"stringified_{type(value).__name__}", str(value)


def _repair_value_fingerprint(value: object) -> tuple[str, int, str]:
    representation, text = _canonical_repair_value(value)
    return (
        representation,
        len(text),
        hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


def _first_string_difference(expected: str, observed: str) -> dict[str, object]:
    limit = min(len(expected), len(observed))
    first = 0
    while first < limit and expected[first] == observed[first]:
        first += 1

    suffix_limit = limit - first
    suffix = 0
    while (
        suffix < suffix_limit
        and expected[len(expected) - suffix - 1]
        == observed[len(observed) - suffix - 1]
    ):
        suffix += 1

    return {
        "first_char": first,
        "common_prefix_chars": first,
        "common_suffix_chars": suffix,
        "expected_span": _difference_span(expected, first),
        "observed_span": _difference_span(observed, first),
    }


def _difference_span(value: str, first: int) -> dict[str, object]:
    start = max(0, first - _REPAIR_DIFF_CONTEXT_CHARS)
    end = min(len(value), first + _REPAIR_DIFF_CONTEXT_CHARS + 1)
    return {
        "start": start,
        "end": end,
        "text": value[start:end],
    }


def _contains_truncated_repair_value(value: object) -> bool:
    if isinstance(value, dict):
        if value.get("truncated") is True and isinstance(value.get("sha256"), str):
            return True
        return any(_contains_truncated_repair_value(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_truncated_repair_value(item) for item in value)
    return False


def _bounded_text(value: object, *, limit: int, collapse: bool = True) -> str:
    text = str(value)
    if collapse:
        text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = (limit - 5) // 2
    return f"{text[:head]} ... {text[-(limit - head - 5):]}"


def _exact_equal_relation_issue(
    codec_name: str,
    targets: list[dict[str, str]],
) -> str:
    prefix = f"{codec_name}: exact equal stored targets remain: "
    suffix = (
        ". Keep the earlier field stored; make each later occurrence a uniquely "
        "named identity derive. No re-induction/literal edits."
    )
    entries: list[str] = []
    for target in targets:
        candidate = [*entries, f"{target['source']}->{target['target']}"]
        omitted = len(targets) - len(candidate)
        detail = ",".join(candidate) + (f",+{omitted}" if omitted else "")
        if len(prefix + detail + suffix) > _MAX_VALIDATION_ISSUE_CHARS:
            break
        entries = candidate
    if not entries:
        entries = [f"{targets[0]['source']}->{targets[0]['target']}"]
    omitted = len(targets) - len(entries)
    detail = ",".join(entries) + (f",+{omitted}" if omitted else "")
    return prefix + detail + suffix


def _shared_markup_issue(
    codec_name: str,
    targets: list[dict[str, object]],
) -> str:
    prefix = f"{codec_name}: must_lift_shared_markup=true: "
    suffix = (
        ". Lift shared tags/literals into codec structure; field renames cannot "
        "satisfy maximality."
    )
    entries: list[str] = []
    for target in targets:
        field = str(target.get("field") or "")[:80]
        tags = target.get("common_tags")
        tag_hint = (
            ",".join(str(tag)[:20] for tag in tags[:3])
            if isinstance(tags, list)
            else ""
        )
        entry = f"{field}<{tag_hint}>" if tag_hint else field
        candidate = [*entries, entry]
        omitted = len(targets) - len(candidate)
        detail = ",".join(candidate) + (f",+{omitted}" if omitted else "")
        if len(prefix + detail + suffix) > _MAX_VALIDATION_ISSUE_CHARS:
            break
        entries = candidate
    if not entries:
        entries = [str(targets[0].get("field") or "")[:80]]
    omitted = len(targets) - len(entries)
    detail = ",".join(entries) + (f",+{omitted}" if omitted else "")
    return prefix + detail + suffix


def _paths(root: Path, names: list[str], label: str, issues: list[str]) -> list[Path]:
    paths: list[Path] = []
    for name in names:
        path = _path(root, name, label, issues)
        if path is not None:
            paths.append(path)
    return paths


def _declared_python_files(
    root: Path,
    *,
    scripts: Sequence[Path],
    router: Path | None,
    plans: Path | None,
) -> list[str]:
    """Return the exact Python path set eligible for package promotion."""

    resolved_root = root.expanduser().resolve(strict=False)
    declared: set[str] = set()
    declared_paths = (
        *scripts,
        *([router] if router is not None else []),
        *([plans] if plans is not None else []),
    )
    for path in declared_paths:
        try:
            relative = path.relative_to(resolved_root).as_posix()
        except ValueError:
            # ``_path`` already reports an escaping declaration. Do not turn it
            # into an allowed lexical name while checking the rest of the tree.
            continue
        if relative.endswith(".py"):
            declared.add(relative)
    return sorted(declared)


def _undeclared_python_files(root: Path, *, declared: Sequence[str]) -> list[str]:
    """Find every promotable Python file outside the finish declaration."""

    resolved_root = root.expanduser().resolve(strict=False)
    if not resolved_root.is_dir():
        return []
    declared_set = set(declared)
    found = {
        path.relative_to(resolved_root).as_posix()
        for path in resolved_root.rglob("*.py")
        if path.is_file() or path.is_symlink()
    }
    return sorted(found - declared_set)


def _path(root: Path, name: str, label: str, issues: list[str]) -> Path | None:
    try:
        path = resolve_under(root, name, label=f"agent draft {label}")
    except PathSafetyError as exc:
        issues.append(str(exc))
        return None
    if not path.is_file():
        issues.append(f"missing declared {label}: {Path(name).name}")
        return None
    return path


def _validate_crawler_script(path: Path) -> list[str]:
    issues = _validate_module_exports(path, REQUIRED_CRAWLER_EXPORTS, label="crawler")
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeError):
        return issues
    subclasses = any(
        isinstance(node, ast.ClassDef)
        and any(
            (isinstance(base, ast.Name) and base.id in {"ScriptBase", "SiteScript"})
            or (
                isinstance(base, ast.Attribute)
                and base.attr in {"ScriptBase", "SiteScript"}
            )
            for base in node.bases
        )
        for node in tree.body
    )
    if not subclasses:
        issues.append(f"{path.name}: crawler must subclass ScriptBase or SiteScript")
    return issues


def _generated_expression_labels(node: ast.AST) -> set[str]:
    labels: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            labels.add(child.id)
        elif isinstance(child, ast.Attribute):
            labels.add(child.attr)
        elif isinstance(child, ast.Constant) and isinstance(child.value, str):
            labels.add(child.value)
    return labels


def _generated_label_parts(label: str) -> set[str]:
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", label)
    return set(re.findall(r"[a-z0-9]+", snake.casefold()))


def _generated_expression_parts(node: ast.AST) -> set[str]:
    return {
        part
        for label in _generated_expression_labels(node)
        for part in _generated_label_parts(label)
    }


def _looks_like_page_number(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "int"
            and len(node.args) == 1
            and not node.keywords
        ):
            return _looks_like_page_number(node.args[0])
        return False
    if not isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
        return False
    for label in _generated_expression_labels(node):
        parts = _generated_label_parts(label)
        if "page" not in parts or parts & {"count", "limit", "size", "total"}:
            continue
        if len(parts) == 1 or parts & {"current", "index", "no", "num", "number"}:
            return True
    return False


def _is_len_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "len"
        and len(node.args) == 1
        and not node.keywords
    )


def _is_current_page_length_product(node: ast.AST) -> bool:
    if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Mult):
        return False
    return (_is_len_call(node.left) and _looks_like_page_number(node.right)) or (
        _is_len_call(node.right) and _looks_like_page_number(node.left)
    )


def _looks_like_total_count(node: ast.AST, aliases: set[str]) -> bool:
    if isinstance(node, ast.Name) and node.id in aliases:
        return True
    if not isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.Call)):
        return False
    for label in _generated_expression_labels(node):
        parts = _generated_label_parts(label)
        if "total" in parts or "count" in parts or {"num", "found"} <= parts:
            return True
    return False


def _simple_assignment_targets(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.Assign):
        return list(node.targets)
    if isinstance(node, ast.AnnAssign):
        return [node.target]
    if isinstance(node, ast.NamedExpr):
        return [node.target]
    return []


def _simple_assignment_value(node: ast.AST) -> ast.AST | None:
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
        return node.value
    return None


def _enclosing_generated_scope(
    node: ast.AST,
    parents: Mapping[ast.AST, ast.AST],
) -> ast.AST:
    scope_types = (
        ast.Module,
        ast.ClassDef,
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.Lambda,
    )
    current = node
    while current in parents:
        current = parents[current]
        if isinstance(current, scope_types):
            return current
    return current


def _pagination_assignment_aliases(
    tree: ast.Module,
    parents: Mapping[ast.AST, ast.AST],
) -> tuple[dict[ast.AST, set[str]], dict[ast.AST, set[str]]]:
    assignments: dict[ast.AST, dict[str, list[ast.AST]]] = {}
    for node in ast.walk(tree):
        value = _simple_assignment_value(node)
        if value is None:
            continue
        names = [
            target.id
            for target in _simple_assignment_targets(node)
            if isinstance(target, ast.Name)
        ]
        if not names:
            continue
        scope = _enclosing_generated_scope(node, parents)
        scoped = assignments.setdefault(scope, {})
        for name in names:
            scoped.setdefault(name, []).append(value)

    product_aliases: dict[ast.AST, set[str]] = {}
    total_aliases: dict[ast.AST, set[str]] = {}
    for scope, scoped in assignments.items():
        product_aliases[scope] = {
            name
            for name, values in scoped.items()
            if len(values) == 1 and _is_current_page_length_product(values[0])
        }
        totals: set[str] = set()
        changed = True
        while changed:
            changed = False
            for name, values in scoped.items():
                if (
                    name not in totals
                    and len(values) == 1
                    and _looks_like_total_count(values[0], totals)
                ):
                    totals.add(name)
                    changed = True
        total_aliases[scope] = totals
    return product_aliases, total_aliases


def _is_unreliable_page_length_comparison(
    node: ast.AST,
    *,
    product_aliases: set[str],
    total_aliases: set[str],
) -> bool:
    if (
        not isinstance(node, ast.Compare)
        or len(node.ops) != 1
        or len(node.comparators) != 1
        or not isinstance(node.ops[0], (ast.Lt, ast.LtE, ast.Gt, ast.GtE))
    ):
        return False
    left, right = node.left, node.comparators[0]

    def is_product(candidate: ast.AST) -> bool:
        return _is_current_page_length_product(candidate) or (
            isinstance(candidate, ast.Name) and candidate.id in product_aliases
        )

    return (
        is_product(left) and _looks_like_total_count(right, total_aliases)
    ) or (is_product(right) and _looks_like_total_count(left, total_aliases))


def _contains_unreliable_page_length_comparison(
    node: ast.AST,
    *,
    product_aliases: set[str],
    total_aliases: set[str],
) -> bool:
    return any(
        _is_unreliable_page_length_comparison(
            child,
            product_aliases=product_aliases,
            total_aliases=total_aliases,
        )
        for child in ast.walk(node)
    )


def _is_next_page_decision_target(target: ast.AST) -> bool:
    parts = _generated_expression_parts(target)
    return (
        {"next", "page"} <= parts
        or {"has", "next"} <= parts
        or {"has", "more"} <= parts
        or ("more" in parts and bool(parts & {"items", "pages", "records", "results"}))
        or (
            "continue" in parts
            and bool(parts & {"crawl", "page", "pagination", "should"})
        )
        or {"last", "page"} <= parts
    )


def _is_next_page_output_target(target: ast.AST) -> bool:
    parts = _generated_expression_parts(target)
    return "next" in parts and bool(parts & {"cursor", "page", "url"})


def _node_assigns_next_page_output(node: ast.AST) -> bool:
    if isinstance(
        node,
        (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda),
    ):
        return False
    if any(
        _is_next_page_output_target(target)
        for target in _simple_assignment_targets(node)
    ):
        return True
    return any(
        _node_assigns_next_page_output(child)
        for child in ast.iter_child_nodes(node)
    )


def _generated_crawler_pagination_findings(tree: ast.Module) -> set[str]:
    parents = {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    products_by_scope, totals_by_scope = _pagination_assignment_aliases(tree, parents)

    for node in ast.walk(tree):
        scope = _enclosing_generated_scope(node, parents)
        product_aliases = products_by_scope.get(scope, set())
        total_aliases = totals_by_scope.get(scope, set())

        value = _simple_assignment_value(node)
        targets = _simple_assignment_targets(node)
        if (
            value is not None
            and any(
                _is_next_page_decision_target(target)
                or _is_next_page_output_target(target)
                for target in targets
            )
            and _contains_unreliable_page_length_comparison(
                value,
                product_aliases=product_aliases,
                total_aliases=total_aliases,
            )
        ):
            return {_UNRELIABLE_PAGE_LENGTH_BOUNDARY_FINDING}

        if isinstance(node, (ast.If, ast.While)) and any(
            _node_assigns_next_page_output(statement) for statement in node.body
        ):
            if _contains_unreliable_page_length_comparison(
                node.test,
                product_aliases=product_aliases,
                total_aliases=total_aliases,
            ):
                return {_UNRELIABLE_PAGE_LENGTH_BOUNDARY_FINDING}

        if isinstance(node, ast.Return):
            function = parents.get(node)
            while function is not None and not isinstance(
                function,
                (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda),
            ):
                function = parents.get(function)
            if (
                isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
                and _is_next_page_decision_target(ast.Name(id=function.name))
                and node.value is not None
                and _contains_unreliable_page_length_comparison(
                    node.value,
                    product_aliases=product_aliases,
                    total_aliases=total_aliases,
                )
            ):
                return {_UNRELIABLE_PAGE_LENGTH_BOUNDARY_FINDING}
    return set()


def validate_generated_code_capabilities(
    path: str | Path,
    *,
    role: str | None = None,
) -> list[str]:
    """Reject generated code that bypasses the public, host-scoped script API.

    Draft modules execute inside a process that owns the isolated database and
    proxy pool.  Prompt instructions are not a security boundary, so reject
    direct filesystem, process, environment, database, and network capabilities
    before importing any generated crawler, router, or plan.
    """

    path = Path(path)
    generated_role = _generated_code_role(path, role)
    if generated_role not in _GENERATED_CODE_ROLES:
        return [
            f"{path.name}: generated-code capability policy: unknown generated "
            f"code role {generated_role!r}"
        ]
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeError) as exc:
        return [
            f"{path.name}: generated-code capability policy: Python source "
            f"could not be inspected ({type(exc).__name__})"
        ]

    findings: set[str] = set()
    if generated_role == "crawler":
        findings.update(_generated_crawler_pagination_findings(tree))
        for class_node in _generated_crawler_classes(tree):
            for method_name in sorted(
                _class_bound_names(class_node)
                & _PLATFORM_OWNED_CRAWLER_RENDER_METHODS
            ):
                findings.add(
                    f"crawler class {class_node.name} overrides platform-owned "
                    f"{method_name}; crawler render overrides cannot repair codec "
                    "historical validation or production replay; repair the codec "
                    "instead, and never return fixed placeholder HTML"
                )
    pathlib_aliases = {
        str(alias.asname or alias.name)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module == "pathlib"
        for alias in node.names
        if alias.name == "Path"
    }
    parents = {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _check_generated_import(
                    alias.name,
                    None,
                    findings,
                    role=generated_role,
                )
        elif isinstance(node, ast.ImportFrom):
            module = str(node.module or "")
            if node.level:
                findings.add("relative imports are not allowed")
            for alias in node.names:
                _check_generated_import(
                    module,
                    alias.name,
                    findings,
                    role=generated_role,
                )
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_CALL_NAMES:
                findings.add(f"call to {node.func.id} is not allowed")
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in {"Path", "_Path"}
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and node.args[0].value.startswith("/")
            ):
                findings.add("absolute filesystem paths are not allowed")
            if isinstance(node.func, ast.Name) and node.func.id in pathlib_aliases:
                if not (
                    len(node.args) == 1
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id == "__file__"
                    and not node.keywords
                ):
                    findings.add(
                        "pathlib.Path is allowed only for the standard "
                        "Path(__file__) package scaffold"
                    )
        if isinstance(node, ast.Name):
            if node.id in _FORBIDDEN_NAME_REFERENCES:
                findings.add(f"name {node.id} is not allowed")
            elif (
                node.id.startswith("__")
                and node.id.endswith("__")
                and node.id != "__file__"
            ):
                findings.add(f"dunder name {node.id} is not allowed")
            if node.id in pathlib_aliases and isinstance(node.ctx, ast.Load):
                parent = parents.get(node)
                if not (
                    isinstance(parent, ast.Call)
                    and parent.func is node
                ):
                    findings.add(
                        "pathlib.Path may not be aliased or passed as a value"
                    )
        if isinstance(node, ast.Attribute):
            if node.attr in _FORBIDDEN_ATTRIBUTE_NAMES:
                finding = f"attribute {node.attr} is not allowed"
                if node.attr == "query":
                    finding += (
                        "; for URL query text use "
                        "parse_qs(urlsplit(url)[3])"
                    )
                elif node.attr == "group":
                    finding += (
                        "; for re.Match captures use subscription instead: "
                        'm[0], m[1], or m["name"]'
                    )
                findings.add(finding)
            elif node.attr.startswith("_"):
                findings.add(
                    f"private attribute {node.attr} is not allowed; use public "
                    "script API helpers or public attributes"
                )

    return [
        f"{path.name}: generated-code capability policy: {finding}"
        for finding in sorted(findings)
    ]


def _generated_crawler_classes(tree: ast.Module) -> list[ast.ClassDef]:
    """Return top-level classes inheriting the generated crawler bases."""

    base_names = {"ScriptBase", "SiteScript"}
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.module not in {
            "scripts.system.script_base",
            "scripts.system.site_script_base",
        }:
            continue
        for alias in node.names:
            if alias.name in base_names:
                base_names.add(str(alias.asname or alias.name))

    classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    selected_names: set[str] = set()
    selected: list[ast.ClassDef] = []
    while True:
        added = False
        for node in classes:
            if node.name in selected_names:
                continue
            if any(
                (isinstance(base, ast.Name) and base.id in base_names | selected_names)
                or (
                    isinstance(base, ast.Attribute)
                    and base.attr in {"ScriptBase", "SiteScript"}
                )
                for base in node.bases
            ):
                selected_names.add(node.name)
                selected.append(node)
                added = True
        if not added:
            return selected


def _class_bound_names(node: ast.ClassDef) -> set[str]:
    names: set[str] = set()
    for statement in node.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(statement.name)
        elif isinstance(statement, ast.Assign):
            names.update(
                target.id for target in statement.targets if isinstance(target, ast.Name)
            )
        elif isinstance(statement, ast.AnnAssign) and isinstance(
            statement.target, ast.Name
        ):
            names.add(statement.target.id)
    return names


def _generated_code_role(path: Path, role: str | None) -> str:
    if role is not None:
        return str(role).strip().lower()
    if path.name == "router.py":
        return "router"
    if path.name == "plans.py":
        return "plans"
    # Standalone capability checks historically used arbitrary filenames for
    # crawler snippets. Full draft validation always supplies the role.
    return "crawler"


def _check_generated_import(
    module: str,
    imported_name: str | None,
    findings: set[str],
    *,
    role: str,
) -> None:
    normalized = str(module or "").strip()
    if not normalized:
        findings.add("import with no absolute module is not allowed")
        return
    if imported_name is None:
        if normalized in _ALLOWED_GENERATED_MODULE_IMPORTS_BY_ROLE[role]:
            return
        if normalized.split(".", 1)[0] in _FORBIDDEN_IMPORT_ROOTS:
            findings.add(f"import {normalized} is not allowed")
            return
        findings.add(
            f"import {normalized} is not in the generated-code allowlist"
        )
        return
    allowed_names = _ALLOWED_GENERATED_FROM_IMPORTS_BY_ROLE[role].get(normalized)
    if allowed_names is None:
        if normalized.split(".", 1)[0] in _FORBIDDEN_IMPORT_ROOTS:
            findings.add(f"import {normalized} is not allowed")
            return
        if normalized == "webarchiver" or normalized.startswith("webarchiver."):
            findings.add(
                f"internal import {normalized} is not allowed; use "
                "webarchiver.script_api"
            )
            return
        findings.add(
            f"import from {normalized} is not in the generated-code allowlist"
        )
        return
    name = str(imported_name or "").strip()
    if name == "*":
        findings.add(f"wildcard import from {normalized} is not allowed")
    elif name not in allowed_names:
        finding = (
            f"import {name} from {normalized} is not in the generated-code allowlist"
        )
        if normalized == "urllib.parse" and name == "urlparse":
            finding += "; import urlsplit instead"
        findings.add(finding)


def review_generic_stored_fields(
    codec_name: str,
    template: Template,
    plan: Plan,
    samples: list[dict | str],
    *,
    profile_rows: list[dict[str, object]],
    target_fields: tuple[str, ...] | None = None,
    excluded_fields: set[str] | None = None,
) -> dict[str, object]:
    """Return the shared evidence-backed review for provisional stored fields.

    Both focused codec validation and complete draft validation call this pure
    review so a codec cannot pass locally and reveal the same semantic debt
    only at package finish.
    """

    issue, selected = _semantic_review_issue(
        codec_name,
        template,
        plan,
        samples,
        target_fields=target_fields,
        excluded_fields=excluded_fields,
    )
    evidence = (
        _profile_evidence(
            profile_rows,
            list(selected),
            contexts=_leaf_literal_contexts(template),
        )
        if selected
        else []
    )
    return {
        "issue": issue,
        "target_fields": selected,
        "evidence": tuple(evidence),
    }


def generic_stored_field_repair_targets(
    codec_name: str,
    fields: Sequence[str],
    evidence_rows: Sequence[Mapping[str, object]],
    *,
    codec_source: str | None = None,
) -> list[dict[str, object]]:
    """Build the canonical actionable targets for one codec's generic fields."""

    evidence = {
        _leaf_name(str(row.get("field") or "")): dict(row)
        for row in evidence_rows
    }
    targets = [
        {
            key: value
            for key, value in {
                "codec": codec_name,
                "kind": "resolve_generic_field",
                "field": field,
                "required_action": "semantic_name_or_nonstored_boilerplate",
                "evidence": evidence.get(_leaf_name(field)),
            }.items()
            if value not in (None, [], {})
        }
        for field in fields
    ]
    if codec_source is None:
        return targets
    return [
        _repair_target_with_codec_span(target, {codec_name: codec_source})
        for target in targets
    ]


def _semantic_review_issue(
    codec_name: str,
    template: Template,
    plan: Plan,
    samples: list[dict | str],
    *,
    target_fields: tuple[str, ...] | None = None,
    excluded_fields: set[str] | None = None,
) -> tuple[str | None, tuple[str, ...]]:
    """Request one bounded semantic pass over actionable generic leaves."""
    leaf_holes: dict[str, list[Hole]] = {}
    for hole in template.walk_holes():
        if (
            hole.kind == "var"
            and hole.stored
            and hole.extract
            and not hole.opaque
            and not hole.volatile
        ):
            leaf_holes.setdefault(hole.field, []).append(hole)
    if not leaf_holes or not samples:
        return None, ()

    generic_leaves = {
        field for field in leaf_holes if _is_generic_field_name(field)
    }
    tag_contexts = _codec_field_tag_contexts(template)
    raw_text_only = {
        field
        for field in generic_leaves
        if (locations := tag_contexts.get(field))
        and all(
            any(tag in _NON_DOM_RAW_TEXT_TAGS for tag in location)
            for location in locations
        )
    }
    generic_leaves.difference_update(raw_text_only)
    if excluded_fields:
        generic_leaves.difference_update(excluded_fields)
    if not generic_leaves:
        return None, ()

    per_sample = [
        _flatten_record(assert_extract(plan, sample_html(sample)).extracted)
        for sample in samples
    ]
    contexts = _leaf_literal_contexts(template)
    stable_plain: list[str] = []
    markup: list[str] = []
    for field in generic_leaves:
        columns = [
            [
                value
                for path, values in row.items()
                if _leaf_name(path) == field
                for value in values
                if value.strip()
            ]
            for row in per_sample
        ]
        markup_columns = [[_contains_markup(value) for value in column] for column in columns]
        present_samples = sum(bool(column) for column in columns)
        evidence_floor = min(2, len(columns))
        if present_samples >= evidence_floor and not any(
            any(flags) for flags in markup_columns
        ):
            stable_plain.append(field)
        is_rich = any(hole.content_kind == "rich_html" for hole in leaf_holes[field])
        if (
            is_rich
            and sum(any(flags) for flags in markup_columns) >= evidence_floor
        ):
            markup.append(field)

    if not stable_plain and not markup:
        return None, ()

    def ranked(field: str) -> tuple[bool, int, str]:
        match = _GENERIC_FIELD_RE.fullmatch(field)
        trailing = re.search(r"(?:_|-)(\d+)\Z", field)
        return (
            field not in contexts,
            int(match.group(1)) if match else int(trailing.group(1)) if trailing else 0,
            field,
        )

    stable_plain = sorted(stable_plain, key=ranked)[:_MAX_PLAIN_REVIEW_FIELDS]
    markup = sorted(markup, key=ranked)[:_MAX_MARKUP_REVIEW_FIELDS]
    if target_fields is not None:
        frozen = set(target_fields)
        stable_plain = [field for field in stable_plain if field in frozen]
        markup = [field for field in markup if field in frozen]
    selected = tuple(dict.fromkeys((*stable_plain, *markup)))
    if not selected:
        return None, ()

    parts = [f"{codec_name}:"]
    if stable_plain:
        shown = stable_plain[:_MAX_DISPLAY_REVIEW_FIELDS]
        candidates = ", ".join(_field_hint(field, contexts) for field in shown)
        omitted = len(stable_plain) - len(shown)
        suffix = f" (+{omitted} structured targets)" if omitted else ""
        parts.append(
            "Rename plain ["
            + candidates
            + "]"
            + suffix
            + "; keep a useful leaf semantic, or make confirmed boilerplate "
            "non-stored/opaque."
        )
    if markup:
        shown = markup[:_MAX_DISPLAY_REVIEW_FIELDS]
        candidates = ", ".join(_field_hint(field, contexts) for field in shown)
        omitted = len(markup) - len(shown)
        suffix = f" (+{omitted} structured targets)" if omitted else ""
        parts.append(
            f"Rich [{candidates}]"
            + suffix
            + ": each must leave a semantic name or become non-stored/opaque by finish; shared/separable => "
            "literal/opt + named leaves; focused evidence proves indivisible => one rich "
            "var renamed by adjacent label."
        )
    return " ".join(parts), selected


def _is_generic_field_name(field: str) -> bool:
    """Recognize provisional names emitted from markup rather than page meaning."""
    value = str(field or "").strip()
    return bool(
        _GENERIC_FIELD_RE.fullmatch(value)
        or _GENERIC_HTML_FIELD_RE.fullmatch(value)
    )


def _flatten_record(record: dict[str, object]) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}

    def visit(value: object, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                visit(child, f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            for child in value:
                visit(child, path)
        elif value is not None:
            values.setdefault(path, []).append(str(value))

    visit(record, "")
    return values


def _leaf_name(path: str) -> str:
    return path.rsplit(".", 1)[-1]


def _contains_markup(value: str) -> bool:
    return any(token.kind in _MARKUP_KINDS and token.name for token in tokenize(value))


def _leaf_literal_contexts(template: Template) -> dict[str, str]:
    contexts: dict[str, str] = {}

    def visit(current: Template) -> None:
        for index, part in enumerate(current.parts):
            if not isinstance(part, Hole):
                continue
            if part.kind == "var" and _is_generic_field_name(part.field):
                before = (
                    current.parts[index - 1]
                    if index and isinstance(current.parts[index - 1], str)
                    else ""
                )
                after = (
                    current.parts[index + 1]
                    if index + 1 < len(current.parts)
                    and isinstance(current.parts[index + 1], str)
                    else ""
                )
                label = _edge_visible_text(before, last=True) or _edge_visible_text(
                    after, last=False
                )
                if label:
                    contexts.setdefault(part.field, label)
            for child in part.subtemplates():
                visit(child)

    visit(template)
    return contexts


def _edge_visible_text(fragment: str, *, last: bool) -> str:
    texts = []
    for token in tokenize(fragment[-1000:] if last else fragment[:1000]):
        if token.kind != "text" or not token.raw.strip() or "{{" in token.raw:
            continue
        text = " ".join(html_lib.unescape(token.raw).replace("\xa0", " ").split())
        if any(character.isalnum() for character in text):
            texts.append(text)
    if not texts:
        return ""
    value = texts[-1] if last else texts[0]
    return value if len(value) <= 10 else value[:7].rstrip() + "..."


def _field_hint(field: str, contexts: dict[str, str]) -> str:
    label = contexts.get(field)
    if label:
        available = 16 - len(field)
        if available >= 4:
            label = label if len(label) <= available else label[: available - 3] + "..."
            return f"{field}[{label}]"
    return field if len(field) <= 18 else field[:15] + "..."


def _validate_module_exports(
    path: Path, required: set[str] | frozenset[str], *, label: str
) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeError) as exc:
        return [f"{path.name}: invalid {label} Python: {exc}"]
    exports: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            exports.add(node.name)
        elif isinstance(node, ast.Assign):
            exports.update(
                target.id for target in node.targets if isinstance(target, ast.Name)
            )
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            exports.add(node.target.id)
    missing = sorted(set(required) - exports)
    return (
        [f"{path.name}: missing module-level {label} export(s): {', '.join(missing)}"]
        if missing
        else []
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


__all__ = [
    "DraftValidationError",
    "REQUIRED_CRAWLER_EXPORTS",
    "generic_stored_field_repair_targets",
    "review_generic_stored_fields",
    "validate_generated_code_capabilities",
    "validate_agent_draft",
]
