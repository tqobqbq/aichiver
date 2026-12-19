from aichiver.db.enums import GetUrlErrorKind
from scripts.monitor_runtime import capture_summary, diagnostic_sample, metrics, write_latest_report


def test_only_2xx_without_transport_error_counts_as_request_success():
    error = next(iter(GetUrlErrorKind)).code
    observations = [
        {"id": i * 100, "http_status": status, "error_kind": failure, "url_kind": None}
        for i, (status, failure) in enumerate([
            (200, None), (204, None), (299, None), (301, None),
            (403, None), (503, None), (None, error), (200, error),
        ], start=1)
    ]
    result = capture_summary(observations, truncated=False)
    assert result["success_count"] == 3
    assert result["failure_count"] == 5
    assert result["failure_fraction"] == 5 / 8
    assert result["duration_p95_seconds"] == 8


def test_no_capture_window_is_no_data_rather_than_zero_failures():
    result = capture_summary([], truncated=True)
    assert result["count"] == 0
    assert result["failure_fraction"] is None
    assert result["duration_p95_seconds"] is None
    assert result["truncated"] is True


def test_global_job_totals_are_not_the_limited_detail_sample():
    result = metrics({"api": {}, "database": {
        "jobs": [{"state": "queued"}], "job_counts": {"queued": 700, "generating": 10},
        "execution_counts": {"queued": 705, "running": 5},
        "executions": [{"phase": "authoring", "state": "running", "count": 5}],
    }})
    assert result["jobs"] == {"queued": 700, "generating": 10}
    assert result["execution_counts"] == {"queued": 705, "running": 5}
    assert result["executions"] == [{"phase": "authoring", "state": "running", "count": 5}]


def test_stopped_service_reports_retained_work_without_false_runtime_alarms(tmp_path):
    sample = {
        "at": "2026-11-12T12:00:00+00:00", "collector_seconds": 0.1,
        "api": {"health": {"error": "Connection refused"}},
        "host": {"service": {"ActiveState": "inactive"}, "disk_free_bytes": 20 * 1024**3},
        "database": {"job_counts": {"generating": 25}, "execution_counts": {"queued": 7774},
                     "labels": [], "captures_120s": capture_summary([], truncated=False)},
    }
    sample["metrics"] = metrics(sample)
    write_latest_report(tmp_path, sample)
    report = (tmp_path / "LATEST.md").read_text()
    assert "| 运行模式 | 已停止 |" in report
    assert '"generating": 25' in report
    assert '"queued": 7774' in report
    assert "正常执行" not in report
    assert any("主服务已停止" in item for item in sample["observations"])
    assert not any("未就绪" in item or "没有新Capture" in item or "不足3次" in item
                   or "Connection refused" in item for item in sample["observations"])


def test_failed_sampling_stays_unknown_instead_of_reporting_empty_business_state(tmp_path):
    sample = {
        "at": "2026-11-12T12:00:00+00:00", "collector_seconds": 0.1,
        "api": {"readiness": {"error": "timeout"}},
        "host": {"service": {"ActiveState": "active"}, "disk_free_bytes": 20 * 1024**3},
        "collector_errors": {"database": "connection failed"},
    }
    sample["metrics"] = metrics(sample)
    assert sample["metrics"]["console_only"] is None
    assert sample["metrics"]["labeled_pages"] is None
    write_latest_report(tmp_path, sample)
    report = (tmp_path / "LATEST.md").read_text()
    assert "未知：未取得运行状态" in report
    assert "| 包级工作流状态 | null |" in report
    assert "| LLM 执行状态（持久化） | null |" in report
    assert "database 采集失败：connection failed" in report


def test_missing_transport_durations_do_not_make_latency_look_fast():
    error = next(iter(GetUrlErrorKind)).code
    rows = [{"id": i, "http_status": None, "error_kind": error, "url_kind": None,
             "error_message": "[Errno -2] Name or service not known"} for i in range(10)]
    rows.append({"id": 1700, "http_status": 200, "error_kind": None, "url_kind": None})
    result = capture_summary(rows, truncated=False)
    assert result["duration_sample_count"] == 1
    assert result["duration_missing_count"] == 10
    assert result["duration_p50_seconds"] == result["duration_p95_seconds"] == 17
    assert result["failure_reasons"] == {"dns_not_found": 10}


def test_diagnostics_keep_partial_records_for_next_sample_without_duplicate_events(tmp_path):
    from datetime import datetime, UTC
    import json
    import gzip

    source = tmp_path / "runtime.jsonl"
    first = json.dumps({"event": "call_exit", "category": "timeout"}) + "\n"
    second = json.dumps({"event": "cell_exit", "category": "cancelled"})
    source.write_text(first + second[:20])
    state = {}
    now = datetime.now(UTC)
    result = diagnostic_sample(tmp_path, state, now, source=source)
    assert result["records"] == 1
    assert result["lag_bytes"] == 20
    with source.open("a") as stream:
        stream.write(second[20:] + "\n")
    assert diagnostic_sample(tmp_path, state, now, source=source)["records"] == 1
    assert diagnostic_sample(tmp_path, state, now, source=source)["records"] == 0
    with gzip.open(next((tmp_path / "runtime-diagnostics").glob("*.gz")), "rt") as stream:
        assert [json.loads(line)["category"] for line in stream] == ["timeout", "cancelled"]


def test_v8_learning_and_lane_metrics_extracted_and_reported(tmp_path):
    sample = {
        "at": "2026-11-26T03:00:00+00:00",
        "collector_seconds": 0.1,
        "api": {
            "readiness": {
                "data": {
                    "execution_readiness": {"status": "ready", "reasons": []},
                    "runtime": {
                        "console_only": False,
                        "package_runtime": {"active_count": 2},
                        "coordinator": {
                            "frontier": {
                                "scan_cursor": 10,
                                "new_lane": {"queue_size": 7, "in_flight_count": 2, "exhausted": False},
                                "recrawl_lane": {"queue_size": 3, "in_flight_count": 1},
                            }
                        },
                        "learning": {
                            "state": "ready",
                            "model": {
                                "labels": 42,
                                "reference_pages": 2000,
                                "reference_mode": "bootstrap",
                                "sparse_active": True,
                                "kind": "independent_logistic",
                            },
                            "sampling": {
                                "state": "ready",
                                "current_rate": 0.01,
                                "warm_selected": 42,
                                "warm_labels": 80,
                                "pending_labels": 4,
                                "active_labels": 2,
                                "counts": {"label_failures": 1, "dropped_full": 3},
                            },
                            "frontier_decisions": {"trusted": 10, "pruned": 50},
                            "keyword_matcher": {
                                "tier_a_count": 2,
                                "tier_b_count": 5,
                                "learned_negative_count": 1,
                                "decision_count": 0,
                            },
                        },
                    },
                }
            }
        },
        "host": {"service": {"ActiveState": "active"}, "disk_free_bytes": 20 * 1024**3},
        "database": {"job_counts": {}, "execution_counts": {}, "labels": [], "captures_120s": capture_summary([], truncated=False)},
    }
    sample["metrics"] = metrics(sample)
    assert sample["metrics"]["queue_size"] == 10
    assert sample["metrics"]["page_model"]["reference_mode"] == "bootstrap"
    assert sample["metrics"]["keyword_matcher"]["tier_a_count"] == 2
    write_latest_report(tmp_path, sample)
    report = (tmp_path / "LATEST.md").read_text()
    assert "| 执行 / 学习 / 标注 | ready / ready / ready |" in report
    assert "bootstrap / 42 / 2000 / True / independent_logistic" in report
    assert "7|2 / 3|1" in report
    assert any("满载丢弃 3 页" in item for item in sample["observations"])
