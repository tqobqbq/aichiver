from __future__ import annotations

import json
from pathlib import Path

from webarchiver.candidate_discovery.config import policy_from_json
from webarchiver.g2_benchmarks.url_wpt import (
    WPT_URLTESTDATA_URL,
    download_wpt_dataset,
    load_wpt_dataset,
    parse_wpt_dataset,
    run_url_wpt_benchmark,
)
from scripts import benchmark_g2_url_wpt


def _policy(**overrides):
    payload = {
        "version": "test-wpt",
        "allowed_schemes": ["http", "https"],
        "tracking_query_keys": ["utm_source"],
        "session_query_keys": ["sid"],
        "max_url_length": 2048,
        "max_query_length": 200,
        "query_trap_total_value_threshold": 8,
        "query_trap_repeated_value_threshold": 4,
        "max_repeated_path_segment": 3,
        **overrides,
    }
    return policy_from_json(payload)


def _fixture() -> bytes:
    return json.dumps(
        [
            "fixture comment",
            {
                "input": "https://Example.COM:443/a/?utm_source=x&b=2#frag",
                "base": None,
                "href": "https://example.com/a/?utm_source=x&b=2#frag",
                "protocol": "https:",
                "username": "",
                "password": "",
                "host": "example.com",
                "hostname": "example.com",
                "port": "",
                "pathname": "/a/",
                "search": "?utm_source=x&b=2",
                "hash": "#frag",
            },
            {
                "input": "../next?sid=x&q=hello",
                "base": "https://example.com/a/page",
                "href": "https://example.com/next?sid=x&q=hello",
                "protocol": "https:",
                "username": "",
                "password": "",
                "host": "example.com",
                "hostname": "example.com",
                "port": "",
                "pathname": "/next",
                "search": "?sid=x&q=hello",
                "hash": "",
            },
            {
                "input": "https://user:pass@example.com/private",
                "base": None,
                "href": "https://user:pass@example.com/private",
                "protocol": "https:",
                "username": "user",
                "password": "pass",
                "host": "example.com",
                "hostname": "example.com",
                "port": "",
                "pathname": "/private",
                "search": "",
                "hash": "",
            },
            {
                "input": "https://example.com:bad/",
                "base": None,
                "failure": True,
            },
            {
                "input": "https://example.com/also-valid",
                "base": None,
                "failure": True,
            },
        ],
        ensure_ascii=False,
    ).encode("utf-8")


def test_parse_wpt_dataset_keeps_comments_and_hash() -> None:
    dataset = parse_wpt_dataset(_fixture(), source="fixture")
    assert dataset.source == "fixture"
    assert dataset.comment_count == 1
    assert dataset.raw_bytes == len(_fixture())
    assert dataset.success_count == 3
    assert dataset.failure_count == 2
    assert len(dataset.sha256) == 64
    assert dataset.cases[1].base == "https://example.com/a/page"


def test_parse_wpt_dataset_accepts_utf8_bom() -> None:
    dataset = parse_wpt_dataset(b"\xef\xbb\xbf" + _fixture())
    assert len(dataset.cases) == 5


def test_benchmark_reports_policy_rejection_and_failure_acceptance() -> None:
    report = run_url_wpt_benchmark(parse_wpt_dataset(_fixture()), policy=_policy())
    metrics = report["metrics"]
    assert report["status"] == "completed"
    assert metrics["records_scored"] == 5
    assert metrics["http_success_cases"] == 3
    assert metrics["policy_rejection_rate_http_success"] == 1 / 3
    assert metrics["acceptance_confusion"] == {"tp": 2, "fn": 1, "fp": 1, "tn": 1}
    assert metrics["wpt_failure_acceptance_rate"] == 0.5
    assert metrics["policy_rejection_reasons"] == {"credentials-in-url": 1}
    assert any(item["category"] == "policy_rejection" for item in report["failure_examples"])


def test_benchmark_distinguishes_normalization_and_canonical_rates() -> None:
    report = run_url_wpt_benchmark(parse_wpt_dataset(_fixture()), policy=_policy())
    metrics = report["metrics"]
    # The tracking key is intentionally removed by the project policy, so the
    # canonical key is expected to differ from the raw WPT serialization only
    # where the policy says it should.
    assert metrics["normalization_exact_rate_all_http_success"] == 2 / 3
    assert metrics["canonical_key_exact_rate_all_http_success"] == 1.0
    assert "input_shape=relative" in report["slices"]
    assert report["slices"]["input_shape=relative"]["records"] == 1


def test_benchmark_rejects_overflowing_and_invalid_numeric_ipv4_hosts() -> None:
    payload = json.dumps(
        [
            {
                "input": "https://0x08080808/dns",
                "base": None,
                "href": "https://8.8.8.8/dns",
                "protocol": "https:",
                "username": "",
                "password": "",
                "host": "8.8.8.8",
                "hostname": "8.8.8.8",
                "port": "",
                "pathname": "/dns",
                "search": "",
                "hash": "",
            },
            {"input": "http://0xffffffff1", "base": "http://other.com/", "failure": True},
            {"input": "https://0x100000000/test", "base": None, "failure": True},
            {"input": "http://foo.09", "base": None, "failure": True},
        ]
    ).encode("utf-8")

    report = run_url_wpt_benchmark(parse_wpt_dataset(payload), policy=_policy())
    assert report["metrics"]["acceptance_confusion"] == {"tp": 1, "fn": 0, "fp": 0, "tn": 3}
    assert report["metrics"]["normalization_exact_rate_parser_cohort"] == 1.0
    assert report["metrics"]["wpt_failure_acceptance_rate"] == 0.0
    assert report["metrics"]["outcome_counts"] == {
        "expected_failure_rejected": 3,
        "pass": 1,
    }


def test_load_wpt_dataset_reads_local_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "urltestdata.json"
    path.write_bytes(_fixture())
    dataset = load_wpt_dataset(path)
    assert dataset.source == str(path)
    assert len(dataset.cases) == 5


def test_download_wpt_dataset_uses_explicit_proxy(monkeypatch) -> None:
    seen: dict[str, object] = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return _fixture()

    class _Opener:
        def open(self, request, timeout):
            seen["url"] = request.full_url
            seen["timeout"] = timeout
            return _Response()

    def fake_build_opener(handler):
        seen["proxies"] = handler.proxies
        return _Opener()

    monkeypatch.setattr("webarchiver.g2_benchmarks.url_wpt.build_opener", fake_build_opener)
    dataset = download_wpt_dataset(url="https://example.invalid/wpt.json", proxy="http://127.0.0.1:20171")
    assert dataset.success_count == 3
    assert seen["url"] == "https://example.invalid/wpt.json"
    assert seen["proxies"] == {"http": "http://127.0.0.1:20171", "https": "http://127.0.0.1:20171"}


def test_cli_writes_report_for_local_dataset(tmp_path: Path, capsys) -> None:
    dataset_path = tmp_path / "urltestdata.json"
    output_path = tmp_path / "out" / "url-wpt.json"
    dataset_path.write_bytes(_fixture())
    code = benchmark_g2_url_wpt.main(
        [
            "--dataset",
            str(dataset_path),
            "--output",
            str(output_path),
            "--failure-examples",
            "3",
        ]
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["output"] == str(output_path)
    assert json.loads(output_path.read_text(encoding="utf-8"))["profile"] == "wpt-urltestdata-g2-normalization-v1"


def test_default_dataset_url_is_official_wpt_resource() -> None:
    assert WPT_URLTESTDATA_URL.endswith("url/resources/urltestdata.json")
