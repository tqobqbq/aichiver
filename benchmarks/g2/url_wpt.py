"""WHATWG WPT benchmark for a benchmark-local URL canonicalization heuristic."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener, urlopen

WPT_URLTESTDATA_URL = (
    "https://raw.githubusercontent.com/web-platform-tests/wpt/master/"
    "url/resources/urltestdata.json"
)
WPT_PROFILE = "wpt-urltestdata-benchmark-canonicalization-v1"


@dataclass(frozen=True, slots=True)
class WPTUrlCase:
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
        return urlsplit(self.expected_href or "").scheme.lower()


@dataclass(frozen=True, slots=True)
class WPTDataset:
    source: str
    source_text: str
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
    source_path = Path(path)
    return parse_wpt_dataset(source_path.read_bytes(), source=str(source_path))


def parse_wpt_dataset(payload: bytes | str, *, source: str = "inline") -> WPTDataset:
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    source_text = raw.decode("utf-8")
    decoded = json.loads(source_text.removeprefix("\ufeff"))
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
        base = item.get("base")
        if base is not None and not isinstance(base, str):
            raise ValueError(f"WPT URL dataset item {index} has a non-string base")
        comment = item.get("comment")
        cases.append(
            WPTUrlCase(
                index=index,
                input=value,
                base=base,
                expected=dict(item),
                comment=comment if isinstance(comment, str) else None,
            )
        )
    return WPTDataset(
        source=source,
        source_text=source_text,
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
    request = Request(url, headers={"User-Agent": "aichiver-g2-benchmark/1"})
    if proxy:
        response = build_opener(
            ProxyHandler({"http": proxy, "https": proxy})
        ).open(request, timeout=timeout)
    else:
        response = urlopen(request, timeout=timeout)
    with response:
        return parse_wpt_dataset(response.read(), source=url)


def run_url_wpt_benchmark(
    dataset: WPTDataset | Iterable[WPTUrlCase],
    *,
    max_cases: int | None = None,
    failure_examples: int = 20,
) -> dict[str, Any]:
    if isinstance(dataset, WPTDataset):
        parsed = parse_wpt_dataset(dataset.source_text, source=dataset.source)
        encoder = json.JSONEncoder(sort_keys=True, allow_nan=False, default=asdict)
        if encoder.encode(dataset) != encoder.encode(parsed):
            raise ValueError("WPT dataset cases and statistics do not match source_text")
        dataset = parsed
        source = dataset.source
        input_snapshot: dict[str, Any] = {"text": dataset.source_text}
        comment_count = dataset.comment_count
        raw_bytes = dataset.raw_bytes
        cases = list(dataset.cases)
    else:
        source = "iterable"
        comment_count = 0
        raw_bytes = None
        cases = list(dataset)
        input_snapshot = {
            "cases": [
                {
                    "index": case.index,
                    "input": case.input,
                    "base": case.base,
                    "expected": dict(case.expected),
                    "comment": case.comment,
                }
                for case in cases
            ],
        }
    if max_cases is not None:
        if max_cases < 0:
            raise ValueError("max_cases must be >= 0")
        cases = cases[:max_cases]
    if failure_examples < 0:
        raise ValueError("failure_examples must be >= 0")

    rows = [_evaluate_case(case) for case in cases]
    in_scope = [row for row in rows if row["scope"] == "http-success-or-failure"]
    successes = [row for row in in_scope if row["expected_success"]]
    failures = [row for row in in_scope if not row["expected_success"]]
    exact = sum(row["canonical_key_match"] for row in successes)
    accepted_failures = sum(row["actual_accepted"] for row in failures)
    confusion = {
        "tp": sum(row["expected_success"] and row["actual_accepted"] for row in in_scope),
        "fn": sum(row["expected_success"] and not row["actual_accepted"] for row in in_scope),
        "fp": sum(not row["expected_success"] and row["actual_accepted"] for row in in_scope),
        "tn": sum(not row["expected_success"] and not row["actual_accepted"] for row in in_scope),
    }
    metrics = {
        "records_scored": len(in_scope),
        "http_success_cases": len(successes),
        "expected_failure_cases": len(failures),
        "canonical_key_exact_rate_http_success": _rate(exact, len(successes)),
        "wpt_failure_acceptance_rate": _rate(accepted_failures, len(failures)),
        "acceptance_confusion": confusion,
        "outcome_counts": dict(sorted(Counter(row["category"] for row in in_scope).items())),
        "canonical_mismatch_dimensions": dict(
            sorted(
                Counter(
                    dimension
                    for row in successes
                    for dimension in row["canonical_mismatch_dimensions"]
                ).items()
            )
        ),
    }
    examples = [
        row
        for row in rows
        if row["category"] not in {"pass", "expected_failure_rejected"}
    ][:failure_examples]
    return {
        "profile": WPT_PROFILE,
        "status": "completed",
        "source": source,
        "input": input_snapshot,
        "selected_case_indices": [case.index for case in cases],
        "raw_bytes": raw_bytes,
        "comment_count": comment_count,
        "case_count": len(cases),
        "metrics": metrics,
        "slices": _slice_metrics(in_scope),
        "failure_examples": examples,
    }


def _evaluate_case(case: WPTUrlCase) -> dict[str, Any]:
    resolved = urljoin(case.base, case.input) if case.base is not None else case.input
    actual_key, error = _safe_frontier_key(resolved)
    expected_key = (
        _canonical_key(case.expected_href)
        if case.expected_success and case.expected_scheme in {"http", "https"}
        else None
    )
    in_scope_success = case.expected_success and expected_key is not None
    actual_accepted = error is None
    match = bool(in_scope_success and actual_key == expected_key)
    if case.expected_success and not in_scope_success:
        category = "out_of_scope_success"
        scope = "out-of-scope-success"
    elif case.expected_success and error is not None:
        category = "unexpected_rejection"
        scope = "http-success-or-failure"
    elif case.expected_success and not match:
        category = "canonical_mismatch"
        scope = "http-success-or-failure"
    elif case.expected_success:
        category = "pass"
        scope = "http-success-or-failure"
    elif actual_accepted:
        category = "wpt_failure_accepted"
        scope = "http-success-or-failure"
    else:
        category = "expected_failure_rejected"
        scope = "http-success-or-failure"
    dimensions = (
        _mismatch_dimensions(actual_key, expected_key)
        if actual_key is not None and expected_key is not None and not match
        else []
    )
    return {
        "index": case.index,
        "input": _short(case.input),
        "resolved_input": _short(resolved),
        "expected_success": case.expected_success,
        "actual_accepted": actual_accepted,
        "actual_error": error,
        "actual_key": actual_key,
        "expected_key": expected_key,
        "canonical_key_match": match,
        "canonical_mismatch_dimensions": dimensions,
        "category": category,
        "scope": scope,
        "labels": _case_labels(case, resolved),
    }


def _safe_frontier_key(url: str) -> tuple[str | None, str | None]:
    try:
        return _canonical_key(url), None
    except (TypeError, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _canonical_key(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    netloc = f"[{host}]" if ":" in host else host
    port = parts.port
    if port is not None and not _default_port(scheme, port):
        netloc = f"{netloc}:{port}"
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    query = urlencode(
        sorted(
            (key.lower(), value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_")
            and key.lower() not in {"fbclid", "gclid", "dclid"}
        )
    )
    return urlunsplit((scheme, netloc, path, query, ""))


def _mismatch_dimensions(actual: str, expected: str) -> list[str]:
    left = urlsplit(actual)
    right = urlsplit(expected)
    dimensions: list[str] = []
    if left.scheme != right.scheme:
        dimensions.append("scheme")
    if left.netloc != right.netloc:
        dimensions.append("host")
    if left.path != right.path:
        dimensions.append("path")
    if left.query != right.query:
        dimensions.append("query")
    return dimensions or ["serialization"]


def _case_labels(case: WPTUrlCase, resolved: str) -> dict[str, str]:
    try:
        parts = urlsplit(resolved)
        host = parts.hostname or ""
    except ValueError:
        parts = urlsplit("")
        host = ""
    try:
        input_has_scheme = bool(urlsplit(case.input).scheme)
    except ValueError:
        input_has_scheme = False
    return {
        "scheme": case.expected_scheme or "none",
        "input_shape": "relative" if case.base is not None and not input_has_scheme else "absolute",
        "host_kind": "missing" if not host else "ipv6" if ":" in host else "dns",
        "has_query": "yes" if bool(parts.query) else "no",
    }


def _slice_metrics(rows: list[dict[str, Any]]) -> dict[str, dict[str, float | int]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        for name, value in row["labels"].items():
            buckets[f"{name}={value}"].append(row)
    return {
        key: {
            "records": len(items),
            "canonical_key_exact_rate": _rate(
                sum(item["canonical_key_match"] for item in items if item["expected_success"]),
                sum(item["expected_success"] for item in items),
            ),
        }
        for key, items in sorted(buckets.items())
    }


def _default_port(scheme: str, port: int) -> bool:
    return (scheme == "http" and port == 80) or (scheme == "https" and port == 443)


def _rate(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def _short(value: str, limit: int = 240) -> str:
    return value if len(value) <= limit else value[: limit - 3] + "..."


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
