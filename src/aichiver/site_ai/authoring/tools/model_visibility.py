from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from aichiver.site_ai.authoring.tools.context import SiteAiToolContext
from aichiver.site_ai.authoring.visibility.aggregate import (
    MODEL_VISIBILITY_AUDIT_PROFILE,
    merge_model_visibility_audits,
)
from aichiver.site_ai.authoring.visibility.credentials import (
    model_boundary_forbidden_values,
    redact_model_visible_credential_assignment_values,
)
from aichiver.site_ai.authoring.visibility.mcp import MODEL_VISIBLE_SOURCE_TOOL_NAMES
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_source_value,
    audit_model_visible_tree,
    audit_model_visible_value,
)

_MODEL_VISIBLE_LIVE_BODY_REDACTION = "[live-body-context-redacted]"


@dataclass(frozen=True, slots=True)
class ModelVisibilityContext:
    forbidden_values: dict[str, tuple[str, ...]]
    contextual_proxy_fragments: tuple[str, ...]
    scan_ready: bool


def capture_model_visibility_context(
    context: SiteAiToolContext,
) -> ModelVisibilityContext:
    boundary_values: dict[str, object] = {
        "AICHIVER_SITE_AI_MCP_PACKAGE_PATH": getattr(context, "package_path", None),
        "AICHIVER_SITE_AI_MCP_REFERENCE_ROOT": getattr(context, "reference_root", None),
    }
    try:
        bind = getattr(context, "db").get_bind()
        url = getattr(bind, "url", None)
        render = getattr(url, "render_as_string", None)
        boundary_values["AICHIVER_DATABASE_URL"] = (
            render(hide_password=False) if callable(render) else str(url or "")
        )
    except Exception:
        pass

    proxy_scan_ready = True
    contextual_proxy_fragments: set[str] = set()
    rows: list[object] = []
    database = getattr(context, "db", None)
    if isinstance(database, Session):
        try:
            from aichiver.db.models import ProxyEndpoint

            rows = list(database.query(ProxyEndpoint.proxy_url).all())
        except Exception:
            proxy_scan_ready = False
    for index, row in enumerate(rows):
        proxy_url = (
            row[0] if isinstance(row, tuple) else getattr(row, "proxy_url", None)
        )
        if not isinstance(proxy_url, str) or not proxy_url.strip():
            continue
        proxy_url = proxy_url.strip()
        boundary_values[f"AICHIVER_PROXY_URL_{index}"] = proxy_url
        try:
            parsed = urlsplit(proxy_url)
            hostname = parsed.hostname
            username = parsed.username
            password = parsed.password
        except ValueError:
            continue
        if hostname:
            boundary_values[f"AICHIVER_PROXY_HOST_{index}"] = hostname
        try:
            port = parsed.port
        except ValueError:
            port = None
        if port is not None:
            contextual_proxy_fragments.add(str(port))
        if username:
            contextual_proxy_fragments.add(username)
        if password:
            boundary_values[f"AICHIVER_PROXY_PASSWORD_{index}"] = password
    return ModelVisibilityContext(
        forbidden_values=model_boundary_forbidden_values(boundary_values),
        contextual_proxy_fragments=tuple(sorted(contextual_proxy_fragments)),
        scan_ready=proxy_scan_ready,
    )


def project_model_visible_payload(
    context: SiteAiToolContext,
    visibility: ModelVisibilityContext,
    *,
    name: str,
    payload: dict[str, object],
) -> dict[str, object]:
    if name == "fetch_live_url":
        payload = scrub_live_fetch_model_body_payload(
            payload,
            forbidden_values=visibility.forbidden_values,
            allowed_literals=(context.apex_hostname,),
        )
    prerequisite_audits = []
    if name == "read_draft_files":
        prerequisite_audits.append(
            audit_model_visible_tree(
                context.package_path,
                forbidden_values=visibility.forbidden_values,
                allowed_literals=(context.apex_hostname,),
            )
        )
    audit_value = (
        audit_model_visible_source_value
        if name in MODEL_VISIBLE_SOURCE_TOOL_NAMES
        else audit_model_visible_value
    )
    leakage_audit = merge_model_visibility_audits(
        *prerequisite_audits,
        audit_value(
            payload,
            forbidden_values=visibility.forbidden_values,
            allowed_literals=(context.apex_hostname,),
        ),
        _contextual_proxy_fragment_audit(
            payload,
            fragments=visibility.contextual_proxy_fragments,
        ),
    )
    if leakage_audit["passed"] is not True:
        return {
            "status": "error",
            "error": "model_visible_leakage_blocked",
            "leakage_audit": leakage_audit,
        }
    return payload


def scrub_live_fetch_model_body_payload(
    payload: dict[str, object],
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Sanitize only live-response body leaves crossing to the model."""

    scrubbed = dict(payload)
    assignment_values = 0
    suppressed_leaves = 0

    def scrub_body_leaf(value: str) -> str:
        nonlocal assignment_values, suppressed_leaves
        redacted, count, ambiguous_assignment = (
            redact_model_visible_credential_assignment_values(value)
        )
        assignment_values += count
        if ambiguous_assignment:
            suppressed_leaves += 1
            return _MODEL_VISIBLE_LIVE_BODY_REDACTION
        audit = audit_model_visible_value(
            redacted,
            forbidden_values=forbidden_values,
            allowed_literals=allowed_literals,
        )
        if audit["passed"] is True:
            return redacted
        suppressed_leaves += 1
        return _MODEL_VISIBLE_LIVE_BODY_REDACTION

    for key in ("body_head", "body_chunk"):
        value = payload.get(key)
        if isinstance(value, str):
            scrubbed[key] = scrub_body_leaf(value)

    raw_match_chunks = payload.get("body_match_chunks")
    if isinstance(raw_match_chunks, list):
        match_chunks: list[object] = []
        for item in raw_match_chunks:
            if not isinstance(item, dict):
                match_chunks.append(item)
                continue
            copied = dict(item)
            body_chunk = item.get("body_chunk")
            if isinstance(body_chunk, str):
                copied["body_chunk"] = scrub_body_leaf(body_chunk)
            match_chunks.append(copied)
        scrubbed["body_match_chunks"] = match_chunks

    if assignment_values or suppressed_leaves:
        scrubbed["body_model_redaction"] = {
            "assignment_values": assignment_values,
            "suppressed_leaves": suppressed_leaves,
        }
    return scrubbed


def _contextual_proxy_fragment_audit(
    value: object,
    *,
    fragments: tuple[str, ...],
) -> dict[str, object]:
    count = 0

    def walk(item: object, *, proxy_context: bool = False) -> None:
        nonlocal count
        if isinstance(item, dict):
            for raw_key, child in item.items():
                key = str(raw_key).strip().casefold().replace("-", "_")
                child_context = proxy_context or "proxy" in key or "endpoint" in key
                if (
                    child_context
                    and isinstance(child, (str, int, float))
                    and not isinstance(child, bool)
                ):
                    text = str(child).strip()
                    count += sum(1 for fragment in fragments if fragment in text)
                walk(child, proxy_context=child_context)
        elif isinstance(item, (list, tuple)):
            for child in item:
                walk(child, proxy_context=proxy_context)

    if fragments:
        walk(value)
    category_counts = {"proxy_endpoint": count} if count else {}
    return {
        "profile": MODEL_VISIBILITY_AUDIT_PROFILE,
        "passed": count == 0,
        "violation_count": count,
        "category_counts": category_counts,
        "checked_sources": 1,
        "checked_chars": 0,
    }


__all__ = [
    "ModelVisibilityContext",
    "capture_model_visibility_context",
    "project_model_visible_payload",
    "scrub_live_fetch_model_body_payload",
]
