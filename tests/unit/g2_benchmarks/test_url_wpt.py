from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import pytest

from benchmarks.g2.url_wpt import (
    WPT_URLTESTDATA_URL,
    WPTUrlCase,
    download_wpt_dataset,
    load_wpt_dataset,
    parse_wpt_dataset,
    run_url_wpt_benchmark,
)
from scripts import benchmark_g2_url_wpt


def _fixture() -> bytes:
    return json.dumps(
        [
            "fixture comment",
            {
                "input": "https://Example.COM:443/a/?utm_source=x&b=2#frag",
                "base": None,
                "href": "https://example.com/a/?utm_source=x&b=2#frag",
                "protocol": "https:",
            },
            {
                "input": "../next?sid=x&q=hello",
                "base": "https://example.com/a/page",
                "href": "https://example.com/next?sid=x&q=hello",
                "protocol": "https:",
            },
            {
                "input": "https://user:pass@example.com/private",
                "base": None,
                "href": "https://user:pass@example.com/private",
                "protocol": "https:",
            },
            {"input": "https://example.com:bad/", "base": None, "failure": True},
            {"input": "https://example.com/also-valid", "base": None, "failure": True},
        ],
        ensure_ascii=False,
    ).encode("utf-8")


def test_parse_wpt_dataset_keeps_original_source_and_comments() -> None:
    dataset = parse_wpt_dataset(_fixture(), source="fixture")
    assert dataset.source == "fixture"
    assert dataset.comment_count == 1
    assert dataset.raw_bytes == len(_fixture())
    assert dataset.success_count == 3
    assert dataset.failure_count == 2
    assert dataset.source_text.encode("utf-8") == _fixture()
    assert dataset.cases[1].base == "https://example.com/a/page"


def test_parse_wpt_dataset_accepts_utf8_bom() -> None:
    payload = b"\xef\xbb\xbf" + _fixture()
    dataset = parse_wpt_dataset(payload)
    assert len(dataset.cases) == 5
    assert dataset.source_text.encode("utf-8") == payload


def test_benchmark_reports_frontier_identity_and_failure_acceptance() -> None:
    report = run_url_wpt_benchmark(parse_wpt_dataset(_fixture()))
    metrics = report["metrics"]
    assert report["status"] == "completed"
    assert report["input"] == {"text": _fixture().decode("utf-8")}
    assert report["selected_case_indices"] == [1, 2, 3, 4, 5]
    assert metrics["records_scored"] == 5
    assert metrics["http_success_cases"] == 3
    assert metrics["canonical_key_exact_rate_http_success"] == 1.0
    assert metrics["acceptance_confusion"] == {"tp": 3, "fn": 0, "fp": 1, "tn": 1}
    assert metrics["wpt_failure_acceptance_rate"] == 0.5


def test_benchmark_retains_whole_source_when_selecting_a_prefix() -> None:
    payload = b"\xef\xbb\xbf" + _fixture()
    report = run_url_wpt_benchmark(parse_wpt_dataset(payload), max_cases=2)

    assert report["input"] == {"text": payload.decode("utf-8")}
    assert report["selected_case_indices"] == [1, 2]
    assert report["case_count"] == 2
    assert report["metrics"]["records_scored"] == 2


def test_benchmark_retains_same_length_source_changes() -> None:
    original = _fixture()
    changed = original.replace(b"also-valid", b"also-other")
    assert len(changed) == len(original)

    before = run_url_wpt_benchmark(parse_wpt_dataset(original))
    after = run_url_wpt_benchmark(parse_wpt_dataset(changed))

    assert before["raw_bytes"] == after["raw_bytes"]
    assert before["input"] == {"text": original.decode("utf-8")}
    assert after["input"] == {"text": changed.decode("utf-8")}


def test_benchmark_rejects_same_length_source_replacement() -> None:
    dataset = parse_wpt_dataset(_fixture())
    changed_text = dataset.source_text.replace("also-valid", "also-other")
    assert len(changed_text.encode("utf-8")) == dataset.raw_bytes
    mismatched = replace(dataset, source_text=changed_text)

    with pytest.raises(ValueError, match="do not match source_text"):
        run_url_wpt_benchmark(mismatched)


@pytest.mark.parametrize("change", ["href", "failure_type", "index_type"])
def test_benchmark_rejects_cases_changed_after_parsing(change: str) -> None:
    dataset = parse_wpt_dataset(_fixture())
    if change == "href":
        expected = dataset.cases[0].expected
        assert isinstance(expected, dict)
        expected["href"] = expected["href"].replace("/a/", "/b/")
    elif change == "failure_type":
        expected = dataset.cases[-1].expected
        assert isinstance(expected, dict)
        expected["failure"] = 1
    else:
        changed_case = replace(dataset.cases[0], index=True)
        dataset = replace(dataset, cases=(changed_case, *dataset.cases[1:]))

    with pytest.raises(ValueError, match="do not match source_text"):
        run_url_wpt_benchmark(dataset)


def test_benchmark_retains_structured_iterable_inputs_before_selection() -> None:
    expected = {"href": "https://example.com/next", "protocol": "https:"}
    cases = (
        WPTUrlCase(7, "next", "https://example.com/", expected, "relative input"),
        WPTUrlCase(9, "https://example.com:bad/", None, {"failure": True}),
    )
    report = run_url_wpt_benchmark(iter(cases), max_cases=1)

    assert report["source"] == "iterable"
    assert report["input"] == {
        "cases": [
            {
                "index": 7,
                "input": "next",
                "base": "https://example.com/",
                "expected": expected,
                "comment": "relative input",
            },
            {
                "index": 9,
                "input": "https://example.com:bad/",
                "base": None,
                "expected": {"failure": True},
                "comment": None,
            },
        ],
    }
    assert report["selected_case_indices"] == [7]
    assert report["metrics"]["records_scored"] == 1
    assert run_url_wpt_benchmark(iter(cases), max_cases=1) == report


def test_benchmark_slices_relative_inputs() -> None:
    report = run_url_wpt_benchmark(parse_wpt_dataset(_fixture()))
    assert "input_shape=relative" in report["slices"]
    assert report["slices"]["input_shape=relative"]["records"] == 1


def test_load_wpt_dataset_reads_local_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "urltestdata.json"
    path.write_bytes(_fixture())
    assert load_wpt_dataset(path).source == str(path)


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

    monkeypatch.setattr("benchmarks.g2.url_wpt.build_opener", fake_build_opener)
    dataset = download_wpt_dataset(
        url="https://example.invalid/wpt.json",
        proxy="http://127.0.0.1:10808",
    )
    assert dataset.success_count == 3
    assert seen["url"] == "https://example.invalid/wpt.json"
    assert seen["proxies"] == {
        "http": "http://127.0.0.1:10808",
        "https": "http://127.0.0.1:10808",
    }


def test_cli_writes_report_for_local_dataset(tmp_path: Path, capsys) -> None:
    dataset_path = tmp_path / "urltestdata.json"
    output_path = tmp_path / "out" / "url-wpt.json"
    source = b"\xef\xbb\xbf" + _fixture()
    dataset_path.write_bytes(source)
    code = benchmark_g2_url_wpt.main(
        ["--dataset", str(dataset_path), "--output", str(output_path)]
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["output"] == str(output_path)
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["profile"] == "wpt-urltestdata-benchmark-canonicalization-v1"
    assert report["input"] == {"text": source.decode("utf-8")}


def test_default_dataset_url_is_official_wpt_resource() -> None:
    assert WPT_URLTESTDATA_URL.endswith("url/resources/urltestdata.json")
