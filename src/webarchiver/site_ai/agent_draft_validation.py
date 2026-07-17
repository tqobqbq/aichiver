from __future__ import annotations

import ast
import copy
import hashlib
import html as html_lib
import json
import re
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.site_ai.agent_lease import FinishArtifacts
from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.package_crawlers import (
    observe_codec_round_trip_samples,
    sample_html,
)
from webarchiver.site_ai.path_safety import PathSafetyError, resolve_under
from webarchiver.site_ai.round_trip_samples import (
    historical_html_samples_for_apex,
    route_samples_to_codecs,
    script_codec_names,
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
_MARKUP_KINDS = frozenset({"open", "close", "void"})
_MAX_PLAIN_REVIEW_FIELDS = 3
_MAX_MARKUP_REVIEW_FIELDS = 2
_MAX_EXACT_EQUAL_RELATION_TARGETS = 64
_MAX_SHARED_MARKUP_TARGETS = 64
_MAX_VALIDATION_ISSUE_CHARS = 300
_MAX_REPAIR_TARGETS = 128
_MAX_REPAIR_VALUE_CHARS = 160


class DraftValidationError(RuntimeError):
    def __init__(
        self, issues: list[str], report: dict[str, object] | None = None
    ) -> None:
        self.issues = tuple(issues)
        self.report = dict(report or {})
        super().__init__("; ".join(issues))


def validate_agent_draft(
    *,
    draft_root: str | Path,
    artifacts: FinishArtifacts,
    apex_hostname: str,
    db: Any = None,
    apex_domain_id: int | None = None,
    storage_factory: Callable[[], Any] | None = None,
    semantic_review_targets: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, object]:
    root = Path(draft_root)
    issues: list[str] = []
    scripts = _paths(root, artifacts.scripts, "script", issues)
    codecs = _paths(root, artifacts.codecs, "codec", issues)
    router = _path(root, artifacts.router, "router", issues)
    plans = _path(root, "plans.py", "plans", issues) if artifacts.plans else None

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

    for path in scripts:
        issues.extend(_validate_crawler_script(path))
    if router is not None:
        issues.extend(_validate_module_exports(router, {"route_url"}, label="router"))
    if plans is not None:
        required_plans = {entry.split(":", 1)[1] for entry in artifacts.plans}
        issues.extend(_validate_module_exports(plans, required_plans, label="plans"))

    plans_by_codec: dict[str, Plan] = {}
    templates_by_codec: dict[str, Template] = {}
    duplicate_stored_addresses: dict[str, list[dict[str, object]]] = {}
    duplicate_stored_address_targets: dict[str, list[str]] = {}
    duplicate_stored_address_counts: dict[str, int] = {}
    for path in codecs:
        try:
            raw = path.read_text(encoding="utf-8")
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
                duplicate.address
                for duplicate in exc.duplicates[:MAX_DUPLICATE_STORED_ADDRESS_TARGETS]
            ]
            duplicate_stored_address_counts[path.name] = len(exc.duplicates)
        except Exception as exc:
            issues.append(f"{path.name}: {type(exc).__name__}: {str(exc)[:240]}")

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
    if (
        isinstance(db, Session)
        and isinstance(apex_domain_id, int)
        and apex_domain_id > 0
        and storage_factory is not None
        and router is not None
        and codecs
        and len(plans_by_codec) == len(codecs)
        and len(templates_by_codec) == len(codecs)
    ):
        try:
            samples = historical_html_samples_for_apex(
                db,
                apex_domain_id=apex_domain_id,
                storage_factory=storage_factory,
                limit=10,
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
        else:
            for codec_name in sorted(grouped):
                codec_samples = grouped[codec_name]
                observations = observe_codec_round_trip_samples(
                    plans_by_codec[codec_name],
                    codec_samples,
                )
                failures = [row for row in observations if row.get("passed") is not True]
                if failures:
                    historical_round_trip_failures[codec_name] = failures
                    issues.append(_historical_round_trip_issue(codec_name, failures))
                    continue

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
                        shared_markup_targets[codec_name] = must_lift[
                            :_MAX_SHARED_MARKUP_TARGETS
                        ]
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
                        exact_equal_relation_targets[codec_name] = exact_targets[
                            :_MAX_EXACT_EQUAL_RELATION_TARGETS
                        ]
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
                    issue, selected_targets = _semantic_review_issue(
                        codec_name,
                        templates_by_codec[codec_name],
                        plans_by_codec[codec_name],
                        codec_samples,
                        target_fields=frozen_targets,
                        excluded_fields={
                            _leaf_name(str(row.get("field") or ""))
                            for row in must_lift
                        },
                    )
                    review_targets[codec_name] = list(selected_targets)
                    if selected_targets:
                        semantic_review_evidence[codec_name] = _profile_evidence(
                            profile_rows,
                            list(selected_targets),
                            contexts=_leaf_literal_contexts(
                                templates_by_codec[codec_name]
                            ),
                        )
                    if issue:
                        issues.append(issue)
                except Exception as exc:
                    issues.append(
                        f"{codec_name}: historical semantics: {type(exc).__name__}: {str(exc)[:240]}"
                    )

    repair_targets, repair_targets_omitted = _repair_targets(
        historical_round_trip_failures=historical_round_trip_failures,
        shared_markup_targets=shared_markup_targets,
        shared_markup_evidence=shared_markup_evidence,
        exact_equal_relation_targets=exact_equal_relation_targets,
        semantic_review_targets=review_targets,
        semantic_review_evidence=semantic_review_evidence,
        duplicate_stored_address_targets=duplicate_stored_address_targets,
        duplicate_stored_address_counts=duplicate_stored_address_counts,
    )

    report = {
        "profile": "webarchiver-agent-draft-validation-v1",
        "status": "ok" if not issues else "failed",
        "script_count": len(scripts),
        "codec_count": len(codecs),
        "historical_sample_count": historical_sample_count,
        "historical_round_trip_failures": historical_round_trip_failures,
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
        "repair_targets_omitted": repair_targets_omitted,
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


def _historical_round_trip_issue(
    codec_name: str,
    failures: list[dict[str, object]],
) -> str:
    indices = ",".join(str(row.get("index")) for row in failures[:8])
    if len(failures) > 8:
        indices += f",+{len(failures) - 8}"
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
        f"{codec_name}: historical assert/round-trip failed samples [{indices}]: "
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
            leaf = _leaf_name(str(row.get("field") or field))
            evidence.append(
                {
                    key: value
                    for key, value in {
                        "field": row.get("field") or field,
                        "present_on": row.get("present_on"),
                        "occurrences": row.get("occurrences"),
                        "distinct": row.get("distinct"),
                        "values": [
                            _bounded_text(value, limit=_MAX_REPAIR_VALUE_CHARS)
                            for value in (
                                values if isinstance(values, list) else []
                            )[:3]
                        ],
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
) -> tuple[list[dict[str, object]], int]:
    targets: list[dict[str, object]] = []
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
        evidence = {
            _leaf_name(str(row.get("field") or "")): row
            for row in semantic_review_evidence.get(codec_name, [])
        }
        for field in semantic_review_targets[codec_name]:
            targets.append(
                {
                    key: value
                    for key, value in {
                        "codec": codec_name,
                        "kind": "resolve_generic_field",
                        "field": field,
                        "evidence": evidence.get(_leaf_name(field)),
                    }.items()
                    if value not in (None, [], {})
                }
            )
    for codec_name in sorted(duplicate_stored_address_targets):
        addresses = duplicate_stored_address_targets[codec_name]
        if addresses:
            targets.append(
                {
                    "codec": codec_name,
                    "kind": "unique_record_addresses",
                    "addresses": addresses,
                    "count": duplicate_stored_address_counts.get(
                        codec_name, len(addresses)
                    ),
                }
            )
    total = len(targets)
    return targets[:_MAX_REPAIR_TARGETS], max(0, total - _MAX_REPAIR_TARGETS)


def _historical_drift_targets(
    codec_name: str,
    failures: list[dict[str, object]],
) -> list[dict[str, object]]:
    grouped: dict[str, dict[str, object]] = {}
    fallback: list[dict[str, object]] = []
    for failure in failures:
        raw_drift = failure.get("drift")
        drift = [row for row in raw_drift if isinstance(row, dict)] if isinstance(raw_drift, list) else []
        actionable = [row for row in drift if row.get("kind") != "slot"] or drift
        if not actionable:
            fallback.append(
                {
                    "codec": codec_name,
                    "kind": "historical_sample_failure",
                    "status": failure.get("status"),
                    "round_trip_equal": failure.get("round_trip_equal"),
                    "sample": _repair_sample(failure),
                    **(
                        {"error": _bounded_value(failure.get("error"))}
                        if failure.get("error") is not None
                        else {}
                    ),
                }
            )
            continue
        for row in actionable:
            expected = _bounded_value(row.get("expected"))
            key = json.dumps(
                [
                    row.get("field"),
                    row.get("kind"),
                    row.get("reason"),
                    expected,
                ],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            target = grouped.get(key)
            if target is None:
                target = {
                    "codec": codec_name,
                    "kind": "historical_drift",
                    "field": str(row.get("field") or "*")[:160],
                    "drift_kind": str(row.get("kind") or "unknown")[:40],
                    "reason": str(row.get("reason") or "unknown")[:80],
                    "expected": expected,
                    "observed": _bounded_value(row.get("observed")),
                    "samples": [],
                }
                grouped[key] = target
            samples = target["samples"]
            if isinstance(samples, list) and len(samples) < 8:
                sample = _repair_sample(failure)
                if sample not in samples:
                    samples.append(sample)
    return [*grouped.values(), *fallback]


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


def _bounded_value(value: object) -> object:
    if value is None:
        return None
    if isinstance(value, str):
        return _bounded_text(value, limit=_MAX_REPAIR_VALUE_CHARS, collapse=False)
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        encoded = str(value)
    return value if len(encoded) <= _MAX_REPAIR_VALUE_CHARS else _bounded_text(
        encoded,
        limit=_MAX_REPAIR_VALUE_CHARS,
        collapse=False,
    )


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
        field for field in leaf_holes if _GENERIC_FIELD_RE.fullmatch(field)
    }
    all_leaves_generic = len(generic_leaves) == len(leaf_holes)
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
        if (
            all_leaves_generic
            and present_samples >= evidence_floor
            and not any(any(flags) for flags in markup_columns)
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
        return (field not in contexts, int(match.group(1)) if match else 0, field)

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
        candidates = ", ".join(
            _field_hint(field, contexts)
            for field in stable_plain
        )
        parts.append(f"Rename plain [{candidates}].")
    if markup:
        candidates = ", ".join(
            _field_hint(field, contexts) for field in markup
        )
        parts.append(
            f"Rich [{candidates}]: each must leave region_N by finish; shared/separable => "
            "literal/opt + named leaves; focused evidence proves indivisible => one rich "
            "var renamed by adjacent label."
        )
    return " ".join(parts), selected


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
            if part.kind == "var" and _GENERIC_FIELD_RE.fullmatch(part.field):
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
    "validate_agent_draft",
]
