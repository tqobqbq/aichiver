"""WPT URL parser/normalization benchmark for the G2 frontier.

The Web Platform Tests (WPT) URL corpus is a WHATWG URL parser corpus, while
the crawler deliberately has a narrower contract: only HTTP(S) URLs are
fetchable and unsafe/local URLs are rejected.  This module keeps those two
questions separate in the report:

* parser/serialization parity on HTTP(S) cases;
* the intentional product-policy rejection rate; and
* acceptance of WPT cases whose expected result is a parse failure.

No network access is performed by :func:`run_url_wpt_benchmark`; callers may
use :func:`download_wpt_dataset` explicitly or pass a local JSON snapshot.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from webarchiver.candidate_discovery.config import UrlFilterPolicy, load_url_filter_policy
from webarchiver.candidate_discovery.hard_filters import normalize_url
from webarchiver.scheduler.url_identity import canonical_frontier_key


WPT_URLTESTDATA_URL = (
    "https://raw.githubusercontent.com/web-platform-tests/wpt/master/"
    "url/resources/urltestdata.json"
)
WPT_PROFILE = "wpt-urltestdata-g2-normalization-v1"
_POLICY_REASONS = {
    "control-characters",
    "url-too-long",
    "malformed-percent-encoding",
    "non-http-url",
    "credentials-in-url",
    "missing-host",
    "malformed-host",
    "local-address",
}
_MALFORMED_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")


@dataclass(frozen=True, slots=True)
class WPTUrlCase:
    """One parsed object from WPT's ``urltestdata.json`` resource."""

    index: int
    input: str
    base: str | None
    expected: Mapping[str, Any]
    comment: str | None = None

    @property
    def expected_success(self) -> bool:
        return not bool(self.expected.get("failure")) and "href" in self.expected

    @property
    def expected_href(self) -> str | None:
        value = self.expected.get("href")
        return value if isinstance(value, str) else None

    @property
    def expected_scheme(self) -> str:
        value = self.expected.get("protocol")
        if isinstance(value, str):
            return value.rstrip(":").lower()
        href = self.expected_href or ""
        return urlsplit(href).scheme.lower()


@dataclass(frozen=True, slots=True)
class WPTDataset:
    source: str
    sha256: str
    cases: tuple[WPTUrlCase, ...]
    comment_count: int
    raw_bytes: int

    @property
    def success_count(self) -> int:
        return sum(case.expected_success for case in self.cases)

    @property
    def failure_count(self) -> int:
        return sum(not case.expected_success for case in self.cases)


def load_wpt_dataset(path: str | Path) -> WPTDataset:
    """Load a local WPT JSON snapshot and retain its reproducibility hash."""

    source_path = Path(path)
    raw = source_path.read_bytes()
    return parse_wpt_dataset(raw, source=str(source_path))


def parse_wpt_dataset(payload: bytes | str, *, source: str = "inline") -> WPTDataset:
    """Parse WPT's mixed comment/object JSON array.

    WPT intentionally stores comments as strings in the array.  They are
    counted for provenance but never silently treated as test cases.
    """

    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    decoded = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(decoded, list):
        raise ValueError("WPT URL dataset must be a JSON array")
    cases: list[WPTUrlCase] = []
    comments = 0
    for index, item in enumerate(decoded):
        if isinstance(item, str):
            comments += 1
            continue
        if not isinstance(item, dict):
            raise ValueError(f"WPT URL dataset item {index} is not an object or comment")
        value = item.get("input")
        if not isinstance(value, str):
            raise ValueError(f"WPT URL dataset item {index} has no string input")
        base_value = item.get("base")
        if base_value is not None and not isinstance(base_value, str):
            raise ValueError(f"WPT URL dataset item {index} has a non-string base")
        comment = item.get("comment")
        cases.append(
            WPTUrlCase(
                index=index,
                input=value,
                base=base_value,
                expected=dict(item),
                comment=comment if isinstance(comment, str) else None,
            )
        )
    return WPTDataset(
        source=source,
        sha256=hashlib.sha256(raw).hexdigest(),
        cases=tuple(cases),
        comment_count=comments,
        raw_bytes=len(raw),
    )


def download_wpt_dataset(
    *,
    url: str = WPT_URLTESTDATA_URL,
    proxy: str | None = None,
    timeout: float = 60.0,
) -> WPTDataset:
    """Download a WPT snapshot, optionally through an explicit HTTP proxy.

    ``urllib`` honours ``HTTP_PROXY``/``HTTPS_PROXY`` when ``proxy`` is not
    supplied.  Passing ``http://127.0.0.1:20171`` is therefore sufficient for
    the local proxy convention used by this project.
    """

    request = Request(url, headers={"User-Agent": "webarchiver-g2-benchmark/1"})
    if proxy:
        opener = build_opener(ProxyHandler({"http": proxy, "https": proxy}))
        response = opener.open(request, timeout=timeout)
    else:
        response = urlopen(request, timeout=timeout)
    with response:
        raw = response.read()
    return parse_wpt_dataset(raw, source=url)


def run_url_wpt_benchmark(
    dataset: WPTDataset | Iterable[WPTUrlCase],
    *,
    policy: UrlFilterPolicy | None = None,
    max_cases: int | None = None,
    failure_examples: int = 20,
) -> dict[str, Any]:
    """Evaluate G2 URL normalization against a WPT snapshot.

    The returned object is JSON serialisable and intentionally includes slice
    metrics and compact examples so a failing benchmark is actionable without
    retaining a second copy of the full public corpus.
    """

    if isinstance(dataset, WPTDataset):
        source = dataset.source
        digest = dataset.sha256
        comment_count = dataset.comment_count
        raw_bytes = dataset.raw_bytes
        cases = list(dataset.cases)
    else:
        cases = list(dataset)
        source = "iterable"
        digest = None
        comment_count = 0
        raw_bytes = None
    if max_cases is not None:
        if max_cases < 0:
            raise ValueError("max_cases must be >= 0")
        cases = cases[:max_cases]
    if failure_examples < 0:
        raise ValueError("failure_examples must be >= 0")
    active_policy = policy or load_url_filter_policy()

    rows: list[dict[str, Any]] = []
    parse_errors: list[dict[str, Any]] = []
    for case in cases:
        try:
            rows.append(_evaluate_case(case, active_policy))
        except Exception as exc:  # benchmark must report one bad fixture, not abort all slices
            parse_errors.append(
                {
                    "index": case.index,
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:240],
                    "input": _short(case.input),
                }
            )

    in_scope = [row for row in rows if row["scope"] == "http-success-or-failure"]
    http_success = [row for row in in_scope if row["expected_success"]]
    http_failures = [row for row in in_scope if not row["expected_success"]]
    parser_cohort = [row for row in http_success if not row["intentional_policy_case"]]
    accepted_parser_cohort = [row for row in parser_cohort if row["actual_accepted"]]

    metrics = _classification_metrics(in_scope)
    metrics.update(
        {
            "records_scored": len(in_scope),
            "http_success_cases": len(http_success),
            "expected_failure_cases": len(http_failures),
            "out_of_scope_success_cases": sum(
                row["scope"] == "out-of-scope-success" for row in rows
            ),
            "normalization_exact_rate_all_http_success": _rate(
                sum(row["normalized_exact"] for row in http_success), len(http_success)
            ),
            "normalization_exact_rate_parser_cohort": _rate(
                sum(row["normalized_exact"] for row in parser_cohort), len(parser_cohort)
            ),
            "canonical_key_exact_rate_all_http_success": _rate(
                sum(row["canonical_key_match"] for row in http_success), len(http_success)
            ),
            "canonical_key_raw_exact_rate_all_http_success": _rate(
                sum(row["canonical_key_raw_match"] for row in http_success), len(http_success)
            ),
            "canonical_key_exact_rate_parser_cohort": _rate(
                sum(row["canonical_key_match"] for row in parser_cohort), len(parser_cohort)
            ),
            "canonical_key_raw_exact_rate_parser_cohort": _rate(
                sum(row["canonical_key_raw_match"] for row in parser_cohort), len(parser_cohort)
            ),
            "accepted_parser_cohort": len(accepted_parser_cohort),
            "accepted_parser_field_rates": _field_rates(accepted_parser_cohort),
            "policy_rejection_rate_http_success": _rate(
                sum(row["policy_rejection"] for row in http_success), len(http_success)
            ),
            "policy_rejection_reasons": dict(
                sorted(
                    Counter(
                        str(row["actual_reject_reason"] or "unknown")
                        for row in http_success
                        if row["policy_rejection"]
                    ).items()
                )
            ),
            "mismatch_dimensions": dict(
                sorted(Counter(
                    dimension
                    for row in http_success
                    for dimension in row["mismatch_dimensions"]
                ).items())
            ),
            "canonical_key_mismatch_dimensions": dict(
                sorted(Counter(
                    dimension
                    for row in http_success
                    for dimension in row["canonical_mismatch_dimensions"]
                ).items())
            ),
            "wpt_failure_acceptance_rate": _rate(
                sum(row["actual_accepted"] for row in http_failures), len(http_failures)
            ),
            "outcome_counts": dict(sorted(Counter(row["category"] for row in in_scope).items())),
        }
    )

    slices = _slice_metrics(in_scope)
    improvements = _find_improvements(metrics, slices)
    examples = _failure_examples(rows, limit=failure_examples)
    status = "completed" if not parse_errors else "completed_with_errors"
    return {
        "profile": WPT_PROFILE,
        "status": status,
        "source": source,
        "input_sha256": digest,
        "raw_bytes": raw_bytes,
        "comment_count": comment_count,
        "case_count": len(cases),
        "loaded_case_count": len(rows),
        "parse_error_count": len(parse_errors),
        "parse_errors": parse_errors,
        "policy": {
            "version": active_policy.version,
            "allowed_schemes": sorted(active_policy.allowed_schemes),
            "tracking_query_keys": sorted(active_policy.tracking_query_keys),
            "session_query_keys": sorted(active_policy.session_query_keys),
        },
        "metrics": metrics,
        "slices": slices,
        "failure_examples": examples,
        "improvements": improvements,
    }


def _evaluate_case(case: WPTUrlCase, policy: UrlFilterPolicy) -> dict[str, Any]:
    expected_success = case.expected_success
    expected_href = case.expected_href or ""
    expected_scheme = case.expected_scheme
    resolved_input = _resolve(case.input, case.base)
    normalized: str | None
    reason: str | None
    try:
        normalized, reason = normalize_url(resolved_input, policy)
    except Exception as exc:  # defensive around malformed third-party fixtures
        normalized, reason = None, f"exception:{type(exc).__name__}"
    actual_accepted = normalized is not None and reason is None
    reference_url = _reference_policy_url(case.expected, policy) if expected_success else None
    expected_key = _reference_frontier_key(reference_url) if reference_url else None
    try:
        raw_key = canonical_frontier_key(resolved_input)
    except Exception as exc:
        raw_key = None
        reason = reason or f"canonical-exception:{type(exc).__name__}"
    # Production candidates are normalized before their canonical identity is
    # used.  Keep a second raw-input metric to expose parser/resolution drift
    # without conflating it with the policy's query-key removal.
    try:
        production_key = canonical_frontier_key(normalized) if actual_accepted and normalized else raw_key
    except Exception as exc:
        production_key = raw_key
        reason = reason or f"canonical-normalized-exception:{type(exc).__name__}"
    canonical_match = bool(expected_key is not None and production_key == expected_key)
    canonical_raw_match = bool(expected_key is not None and raw_key == expected_key)
    normalized_exact = bool(reference_url is not None and normalized == reference_url)
    intentional = bool(expected_success and expected_scheme in policy.allowed_schemes and _looks_policy_case(case, resolved_input, policy))
    dimensions = []
    if expected_success and actual_accepted and reference_url:
        dimensions = _mismatch_dimensions(normalized or "", reference_url)
    elif expected_success and not actual_accepted:
        dimensions = ["policy_rejection"]
    canonical_dimensions: list[str] = []
    if expected_success and expected_key is not None and production_key is not None and not canonical_match:
        try:
            canonical_dimensions = _mismatch_dimensions(production_key, expected_key)
        except (TypeError, ValueError):
            canonical_dimensions = ["serialization"]
    category = "pass"
    if expected_success:
        if expected_scheme not in policy.allowed_schemes:
            category = "out_of_scope_success"
        elif not actual_accepted:
            category = "policy_rejection" if intentional or reason in _POLICY_REASONS else "unexpected_rejection"
        elif not normalized_exact:
            category = "normalization_mismatch"
        elif not canonical_match:
            category = "canonical_mismatch"
    elif actual_accepted:
        category = "wpt_failure_accepted"
    else:
        category = "expected_failure_rejected"
    scope = "http-success-or-failure" if expected_success and expected_scheme in policy.allowed_schemes else (
        "out-of-scope-success" if expected_success else "http-success-or-failure"
    )
    labels = _case_labels(case, resolved_input, expected_scheme)
    return {
        "index": case.index,
        "expected_success": expected_success,
        "expected_scheme": expected_scheme,
        "actual_accepted": actual_accepted,
        "actual_reject_reason": reason,
        "normalized_exact": normalized_exact,
        "canonical_key_match": canonical_match,
        "canonical_key_raw_match": canonical_raw_match,
        "policy_rejection": bool(expected_success and not actual_accepted),
        "intentional_policy_case": intentional,
        "mismatch_dimensions": dimensions,
        "canonical_mismatch_dimensions": canonical_dimensions,
        "category": category,
        "scope": scope,
        "labels": labels,
        "input": case.input,
        "base": case.base,
        "expected_href": expected_href,
        "actual_normalized": normalized,
        "reference_normalized": reference_url,
    }


def _resolve(value: str, base: str | None) -> str:
    # This is the same resolution primitive used by candidate discovery.  The
    # benchmark deliberately measures its WHATWG divergence instead of hiding
    # it behind a second URL implementation.
    try:
        return urljoin(base or "", value)
    except ValueError:
        # urllib rejects malformed bracket/IPv6 syntax before the crawler's
        # own hard filter sees it.  Returning the raw candidate lets the
        # benchmark record an intentional rejection instead of an adapter
        # execution error.
        return value


def _reference_policy_url(expected: Mapping[str, Any], policy: UrlFilterPolicy) -> str | None:
    protocol = str(expected.get("protocol") or "").rstrip(":").lower()
    if not protocol:
        href = str(expected.get("href") or "")
        protocol = urlsplit(href).scheme.lower()
    hostname = str(expected.get("hostname") or "").lower()
    if not hostname:
        return None
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    port_text = str(expected.get("port") or "")
    netloc = hostname
    try:
        port = int(port_text) if port_text else None
    except ValueError:
        port = None
    if port is not None and not _default_port(protocol, port):
        netloc = f"{netloc}:{port}"
    path = str(expected.get("pathname") or "/")
    query = _reference_query(str(expected.get("search") or ""), policy)
    return urlunsplit((protocol, netloc, path, query, ""))


def _reference_query(search: str, policy: UrlFilterPolicy) -> str:
    raw = search[1:] if search.startswith("?") else search
    if not raw:
        return ""
    dropped = {key.lower() for key in policy.tracking_query_keys | policy.session_query_keys}
    # WPT gives us a serialized URL.  Parsing that representation is the
    # independent policy oracle; the code under test parses the input URL.
    pairs = [
        (key, value)
        for key, value in parse_qsl(raw, keep_blank_values=True)
        if key.lower() not in dropped
    ]
    return urlencode(sorted(pairs), doseq=True)


def _reference_frontier_key(reference_url: str | None) -> str | None:
    if not reference_url:
        return None
    parts = urlsplit(reference_url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    netloc = host
    if ":" in host and not host.startswith("["):
        netloc = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is not None and not _default_port(scheme, port):
        netloc = f"{netloc}:{port}"
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)), doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def _default_port(scheme: str, port: int) -> bool:
    return (scheme == "http" and port == 80) or (scheme == "https" and port == 443)


def _looks_policy_case(case: WPTUrlCase, resolved: str, policy: UrlFilterPolicy) -> bool:
    """Identify explicit product-policy exclusions for a WPT-success case."""

    expected = case.expected
    if expected.get("username") or expected.get("password"):
        return True
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in resolved):
        return True
    if len(resolved) > policy.max_url_length or _MALFORMED_PERCENT.search(resolved):
        return True
    try:
        parts = urlsplit(resolved)
    except ValueError:
        # Invalid IPv6/port syntax is itself an intentional safety rejection;
        # keep the malformed WPT case in the scored failure/rejection table.
        return True
    host = (parts.hostname or "").lower().strip("[]")
    if not host:
        return True
    try:
        from webarchiver.candidate_discovery.hard_filters import _is_local_host

        if _is_local_host(host):
            return True
    except Exception:
        pass
    return False


def _mismatch_dimensions(actual: str, expected: str) -> list[str]:
    if actual == expected:
        return []
    left = urlsplit(actual)
    right = urlsplit(expected)
    dimensions: list[str] = []
    if left.scheme.lower() != right.scheme.lower():
        dimensions.append("scheme")
    if (left.hostname or "").lower() != (right.hostname or "").lower():
        dimensions.append("hostname")
    if _safe_port(left) != _safe_port(right):
        dimensions.append("port")
    if left.path != right.path:
        dimensions.append("pathname")
    if left.query != right.query:
        dimensions.append("query")
    if left.fragment != right.fragment:
        dimensions.append("fragment")
    if not dimensions:
        dimensions.append("serialization")
    return dimensions


def _safe_port(parts: Any) -> int | None:
    try:
        return parts.port or None
    except (TypeError, ValueError):
        return None


def _case_labels(case: WPTUrlCase, resolved: str, expected_scheme: str) -> dict[str, str]:
    try:
        parts = urlsplit(resolved)
        hostname = (parts.hostname or "").strip("[]").lower()
        query = parts.query
        fragment = parts.fragment
        username = parts.username
        password = parts.password
    except ValueError:
        # Keep malformed parser inputs in a useful slice instead of turning a
        # known WPT failure into a benchmark execution error.
        hostname = ""
        query = ""
        fragment = ""
        username = None
        password = None
    if not hostname:
        host_kind = "missing"
    elif ":" in hostname:
        host_kind = "ipv6"
    elif all(char.isdigit() or char == "." for char in hostname):
        host_kind = "ipv4_or_numeric"
    elif "xn--" in hostname:
        host_kind = "idna"
    else:
        host_kind = "dns"
    return {
        "scheme": expected_scheme or "none",
        "input_shape": "relative" if case.base is not None and not _has_scheme(case.input) else "absolute",
        "host_kind": host_kind,
        "has_query": "yes" if bool(query) else "no",
        "has_fragment": "yes" if bool(fragment) else "no",
        "has_credentials": "yes" if (username or password) else "no",
        "has_percent": "yes" if "%" in case.input else "no",
        "has_backslash": "yes" if "\\" in case.input else "no",
    }


def _has_scheme(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value))


def _classification_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    tp = sum(row["expected_success"] and row["actual_accepted"] for row in rows)
    fn = sum(row["expected_success"] and not row["actual_accepted"] for row in rows)
    fp = sum((not row["expected_success"]) and row["actual_accepted"] for row in rows)
    tn = sum((not row["expected_success"]) and not row["actual_accepted"] for row in rows)
    precision = _rate(tp, tp + fp)
    recall = _rate(tp, tp + fn)
    f1 = (2 * precision * recall / (precision + recall)) if precision + recall else 0.0
    specificity = _rate(tn, tn + fp)
    return {
        "acceptance_confusion": {"tp": tp, "fn": fn, "fp": fp, "tn": tn},
        "acceptance_accuracy": _rate(tp + tn, len(rows)),
        "acceptance_precision": precision,
        "acceptance_recall": recall,
        "acceptance_f1": f1,
        "acceptance_specificity": specificity,
        "balanced_accuracy": (recall + specificity) / 2.0,
    }


def _field_rates(rows: list[dict[str, Any]]) -> dict[str, float]:
    if not rows:
        return {}
    counts: Counter[str] = Counter()
    for row in rows:
        dimensions = set(row["mismatch_dimensions"])
        for field in ("scheme", "hostname", "port", "pathname", "query", "fragment"):
            if field not in dimensions:
                counts[field] += 1
    return {field: _rate(counts[field], len(rows)) for field in ("scheme", "hostname", "port", "pathname", "query", "fragment")}


def _slice_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        for dimension, value in row["labels"].items():
            grouped[f"{dimension}={value}"].append(row)
    output: dict[str, Any] = {}
    for name, group in sorted(grouped.items()):
        summary = _classification_metrics(group)
        successes = [row for row in group if row["expected_success"]]
        parser = [row for row in successes if not row["intentional_policy_case"]]
        summary.update(
            {
                "records": len(group),
                "expected_success": len(successes),
                "policy_rejection_rate": _rate(sum(row["policy_rejection"] for row in successes), len(successes)),
                "normalization_exact_rate": _rate(sum(row["normalized_exact"] for row in parser), len(parser)),
                "canonical_key_exact_rate": _rate(sum(row["canonical_key_match"] for row in parser), len(parser)),
                "canonical_key_raw_exact_rate": _rate(sum(row["canonical_key_raw_match"] for row in parser), len(parser)),
                "canonical_key_mismatch_dimensions": dict(
                    sorted(Counter(
                        dimension
                        for row in successes
                        for dimension in row["canonical_mismatch_dimensions"]
                    ).items())
                ),
                "wpt_failure_acceptance_rate": _rate(
                    sum(row["actual_accepted"] for row in group if not row["expected_success"]),
                    sum(not row["expected_success"] for row in group),
                ),
            }
        )
        output[name] = summary
    return output


def _find_improvements(metrics: Mapping[str, Any], slices: Mapping[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    rejection_rate = float(metrics.get("policy_rejection_rate_http_success") or 0.0)
    if rejection_rate:
        findings.append(
            {
                "priority": "context",
                "area": "business policy vs WHATWG scope",
                "metric": "policy_rejection_rate_http_success",
                "value": rejection_rate,
                "recommendation": "Keep this separate from parser parity; add a crawler-policy fixture set for intentional local/credential exclusions.",
            }
        )
    false_accept = float(metrics.get("wpt_failure_acceptance_rate") or 0.0)
    if false_accept:
        findings.append(
            {
                "priority": "high",
                "area": "failure handling",
                "metric": "wpt_failure_acceptance_rate",
                "value": false_accept,
                "recommendation": "Reject malformed/unsupported URL inputs before frontier insertion and add regression fixtures for each failure slice.",
            }
        )
    canonical = float(metrics.get("canonical_key_exact_rate_parser_cohort") or 0.0)
    if canonical < 0.99:
        findings.append(
            {
                "priority": "high",
                "area": "frontier canonical identity",
                "metric": "canonical_key_exact_rate_parser_cohort",
                "value": canonical,
                "recommendation": "Inspect hostname/port/path/query mismatch slices before relying on duplicate suppression at scale.",
            }
        )
    raw_canonical = float(metrics.get("canonical_key_raw_exact_rate_parser_cohort") or 0.0)
    if canonical - raw_canonical > 0.05:
        findings.append(
            {
                "priority": "medium",
                "area": "canonicalization ordering",
                "metric": "canonical_key_raw_vs_normalized_gap",
                "value": canonical - raw_canonical,
                "recommendation": "Keep normalize-before-canonicalize as an explicit invariant and add a regression test for tracking/session query removal.",
            }
        )
    normalized = float(metrics.get("normalization_exact_rate_parser_cohort") or 0.0)
    if normalized < 0.99:
        findings.append(
            {
                "priority": "high",
                "area": "URL normalization",
                "metric": "normalization_exact_rate_parser_cohort",
                "value": normalized,
                "recommendation": "Prioritize the highest-volume mismatch dimensions and add a WHATWG-compatible resolution layer where required.",
            }
        )
    for name, summary in slices.items():
        if summary.get("records", 0) >= 10 and float(summary.get("canonical_key_exact_rate") or 0.0) < 0.9:
            findings.append(
                {
                    "priority": "medium",
                    "area": "slice regression",
                    "slice": name,
                    "metric": "canonical_key_exact_rate",
                    "value": summary.get("canonical_key_exact_rate"),
                    "recommendation": "Add a focused fixture and ownership target for this URL shape.",
                }
            )
    return findings


def _failure_examples(rows: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
    bad = [
        row
        for row in rows
        if row["category"] not in {"pass", "expected_failure_rejected", "out_of_scope_success"}
    ]
    bad.sort(key=lambda row: (row["category"], row["index"]))
    # A straight prefix is usually dominated by the largest mismatch class.
    # Round-robin categories so a compact report still shows policy rejects,
    # false accepts, and serialization mismatches together.
    by_category: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in bad:
        by_category[row["category"]].append(row)
    interleaved: list[dict[str, Any]] = []
    categories = sorted(by_category)
    cursor = 0
    while len(interleaved) < limit and categories:
        category = categories[cursor % len(categories)]
        bucket = by_category[category]
        if bucket:
            interleaved.append(bucket.pop(0))
        categories = [name for name in categories if by_category[name]]
        if categories:
            cursor = (cursor + 1) % len(categories)
    bad = interleaved
    examples: list[dict[str, Any]] = []
    for row in bad[:limit]:
        examples.append(
            {
                "index": row["index"],
                "category": row["category"],
                "expected_success": row["expected_success"],
                "actual_accepted": row["actual_accepted"],
                "reject_reason": row["actual_reject_reason"],
                "mismatch_dimensions": row["mismatch_dimensions"],
                "canonical_mismatch_dimensions": row["canonical_mismatch_dimensions"],
                "labels": row["labels"],
                "input": _short(row["input"]),
                "base": _short(row["base"]),
                "expected_href": _short(row["expected_href"]),
                "actual_normalized": _short(row["actual_normalized"]),
                "reference_normalized": _short(row["reference_normalized"]),
            }
        )
    return examples


def _short(value: Any, limit: int = 240) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _rate(numerator: int | float, denominator: int | float) -> float:
    if not denominator:
        return 0.0
    value = float(numerator) / float(denominator)
    return max(0.0, min(1.0, value))


__all__ = [
    "WPT_PROFILE",
    "WPT_URLTESTDATA_URL",
    "WPTDataset",
    "WPTUrlCase",
    "download_wpt_dataset",
    "load_wpt_dataset",
    "parse_wpt_dataset",
    "run_url_wpt_benchmark",
]
