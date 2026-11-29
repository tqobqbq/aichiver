"""Read-only runtime samples for the single deployed Aichiver service."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import gzip
import json
from pathlib import Path
import re
import shutil
import subprocess
import time

import httpx
import psycopg
import psutil
from psycopg.rows import dict_row
from sqlalchemy.engine import make_url

from aichiver.config import get_settings
from aichiver.db.enums import GetUrlErrorKind, LlmJobPhase, LlmJobState, LlmOperation, LlmState, TopicPageLabel, UrlKind
from aichiver.packages.layout import default_package_layout
from aichiver.time import decode_project_second, encode_project_second


def write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")
    temporary.replace(path)


def append_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, default=str) + "\n")


def read_api(client: httpx.Client, item: tuple[str, str]) -> tuple[str, dict]:
    name, path = item
    started = time.monotonic()
    try:
        response = client.get(path)
        response.raise_for_status()
        return name, {"seconds": round(time.monotonic() - started, 4), "data": response.json()}
    except (httpx.HTTPError, ValueError) as exc:
        return name, {"seconds": round(time.monotonic() - started, 4), "error": str(exc)}


def capture_summary(captures: list[dict], *, truncated: bool) -> dict:
    """HTTP success requires a 2xx response and no transport failure."""
    # store_failure currently writes elapsed_ns=0 without response headers;
    # the low ID bits then reflect only collision increments, not network time.
    durations = sorted((row["id"] & 0xFFFFFF) / 100 for row in captures if row["http_status"] is not None)
    successful = sum(row["error_kind"] is None and row["http_status"] is not None
                     and 200 <= row["http_status"] < 300 for row in captures)
    errors = {item.code: item.value for item in GetUrlErrorKind}
    kinds = {item.code: item.value for item in UrlKind}
    reasons = Counter()
    for row in captures:
        kind, message = errors.get(row["error_kind"]), row.get("error_message") or ""
        status = row["http_status"]
        if kind is None and status is not None and 200 <= status < 300:
            continue
        if "Name or service not known" in message or "No address associated with hostname" in message:
            reason = "dns_not_found"
        elif "Temporary failure in name resolution" in message:
            reason = "dns_temporary"
        elif "CERTIFICATE_VERIFY_FAILED" in message:
            reason = "tls_certificate"
        else:
            reason = kind or ("http_non_2xx" if status is not None else "missing_response")
        reasons[reason] += 1
    return {
        "count": len(captures), "truncated": truncated,
        "success_count": successful, "failure_count": len(captures) - successful,
        "failure_fraction": (len(captures) - successful) / len(captures) if captures else None,
        "failure_reasons": dict(reasons),
        "http_status": dict(Counter(str(row["http_status"]) for row in captures)),
        "error_kind": dict(Counter(errors.get(row["error_kind"], "none") for row in captures)),
        "url_kind": dict(Counter(kinds.get(row["url_kind"], "unknown") for row in captures)),
        "duration_p50_seconds": durations[len(durations) // 2] if durations else None,
        "duration_p95_seconds": durations[min(int(len(durations) * 0.95), len(durations) - 1)] if durations else None,
        "duration_sample_count": len(durations),
        "duration_missing_count": len(captures) - len(durations),
        "duration_scope": "responses_with_http_status",
    }


def database_sample(now: datetime) -> dict:
    url = make_url(get_settings().database_url)
    result = {}
    with psycopg.connect(
        host=url.host, port=url.port, dbname=url.database, user=url.username, password=url.password,
        connect_timeout=5, row_factory=dict_row,
        options="-c default_transaction_read_only=on -c statement_timeout=2000 -c lock_timeout=500",
        application_name="aichiver-observer",
    ) as connection:
        result["statistics"] = connection.execute("""
            SELECT numbackends,xact_commit,xact_rollback,blks_read,blks_hit,
                   temp_bytes,deadlocks,stats_reset
            FROM pg_stat_database WHERE datname=current_database()
        """).fetchone()
        result["sessions"] = connection.execute("""
            SELECT state,wait_event_type,count(*) AS count,
                   max(EXTRACT(EPOCH FROM clock_timestamp()-xact_start)) AS oldest_transaction_seconds
            FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()
            GROUP BY state,wait_event_type
        """).fetchall()
        result["requests"] = connection.execute("""
            SELECT state,count(*) AS count FROM capture_requests GROUP BY state
        """).fetchall()
        labels = connection.execute("""
            SELECT label,discovery,count(*) AS count FROM topic_page_labels GROUP BY label,discovery
        """).fetchall()
        label_names = {item.code: item.value for item in TopicPageLabel}
        result["labels"] = [{**row, "label": label_names.get(row["label"])} for row in labels]
        jobs = connection.execute("""
            SELECT j.id,j.state,j.operation,j.target_package_id,j.apex_domain_id,j.wait_for_apex_id,a.apex_hostname,
                   c.created_at,LEFT(j.resolution,500) AS resolution
            FROM authoring_workflows j LEFT JOIN apex_domains a ON a.id=j.apex_domain_id
            LEFT JOIN llm_conversations c ON c.id=j.conversation_id
            ORDER BY j.id DESC LIMIT 500
        """).fetchall()
        state_names = {item.code: item.value for item in LlmState}
        operation_names = {item.code: item.value for item in LlmOperation}
        result["job_counts"] = {state_names[row["state"]]: row["count"] for row in connection.execute(
            "SELECT state,count(*) AS count FROM authoring_workflows GROUP BY state"
        ).fetchall()}
        execution_states = {item.code: item.value for item in LlmJobState}
        execution_phases = {item.code: item.value for item in LlmJobPhase}
        result["executions"] = [{
            "phase": execution_phases[row["phase"]],
            "state": execution_states[row["state"]],
            "count": row["count"],
        } for row in connection.execute(
            "SELECT phase,state,count(*) AS count FROM llm_jobs GROUP BY phase,state ORDER BY phase,state"
        ).fetchall()]
        execution_counts = Counter()
        for row in result["executions"]:
            execution_counts[row["state"]] += row["count"]
        result["execution_counts"] = dict(execution_counts)
        result["packages"] = connection.execute("""
            SELECT count(*) AS total,
                   count(*) FILTER(WHERE current_commit_oid IS NOT NULL) AS released,
                   count(*) FILTER(WHERE runtime_paused) AS runtime_paused
            FROM site_ai_packages
        """).fetchone()
        result["jobs"] = [{
            **row, "state": state_names[row["state"]], "operation": operation_names[row["operation"]],
            "conversation_created_at": decode_project_second(row["created_at"]).isoformat() if row["created_at"] is not None else None,
            "conversation_age_seconds": (now - decode_project_second(row["created_at"])).total_seconds() if row["created_at"] is not None else None,
        } for row in jobs]
        result["job_sample_limit"] = 500
        result["jobs_possibly_truncated"] = len(jobs) >= 500
        boundary = encode_project_second(now - timedelta(seconds=120)) << 32
        captures = connection.execute("""
            SELECT id,http_status,error_kind,error_message,url_kind FROM get_captures
            WHERE id >= %s ORDER BY id DESC LIMIT 5001
        """, (boundary,)).fetchall()
        truncated = len(captures) > 5000
        captures = captures[:5000]
        result["captures_120s"] = capture_summary(captures, truncated=truncated)
        result["artifact_bytes"] = int(connection.execute(
            "SELECT COALESCE(sum(written_bytes),0) AS bytes FROM artifact_files"
        ).fetchone()["bytes"])
    return result


def host_sample() -> dict:
    raw = subprocess.check_output([
        "systemctl", "show", "aichiver.service", "--property=MainPID,ActiveState,NRestarts,ControlGroup",
    ], text=True, timeout=5)
    service = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    result = {"service": service, "disk_free_bytes": shutil.disk_usage(Path.cwd()).free}
    group = Path("/sys/fs/cgroup") / service.get("ControlGroup", "").lstrip("/")
    if service.get("ControlGroup") and group.exists():
        result["memory_bytes"] = int((group / "memory.current").read_text())
        result["cpu"] = {k: int(v) for k, v in (line.split() for line in (group / "cpu.stat").read_text().splitlines())}
        result["memory_events"] = {k: int(v) for k, v in (line.split() for line in (group / "memory.events").read_text().splitlines())}
    result["pressure"] = {kind: Path("/proc/pressure", kind).read_text().strip() for kind in ("cpu", "memory", "io")}
    names = Counter()
    if int(service.get("MainPID", "0")):
        for process in psutil.Process(int(service["MainPID"])).children(recursive=True):
            try:
                names[process.name()] += 1
            except psutil.NoSuchProcess:
                continue
    # Process names only: never retain command lines or provider credentials.
    result["child_process_names"] = dict(names)
    return result


def snapshot_sample() -> dict:
    """Read quota metadata, never enumerate the database or archive payloads."""
    configured = get_settings().site_ai_snapshot_root
    if not configured:
        return {"configured": False}
    root = Path(configured)
    usage = shutil.disk_usage(root)
    result = subprocess.run(
        ["btrfs", "--format", "json", "qgroup", "show", "--raw", "-re", str(root.parent)],
        text=True, capture_output=True, check=True, timeout=5,
    )
    groups = json.loads(result.stdout)["qgroup-show"]
    branches = [row for row in groups if row["path"].startswith("previews/review-")]
    return {"configured": True, "capacity_bytes": usage.total, "free_bytes": usage.free,
            "accounting_warning": result.stderr.strip() or None,
            "preview_count": len(branches), "previews": branches,
            "preview_exclusive_bytes": sum(row["exclusive"] for row in branches)}


def journal_sample(root: Path, state: dict, now: datetime) -> dict:
    args = ["journalctl", "-u", "aichiver.service", "--no-pager", "-o", "json", "-n", "2000"]
    if state.get("journal_cursor"):
        args += ["--after-cursor", state["journal_cursor"]]
    else:
        args += ["--since", (now - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S UTC")]
    output = subprocess.check_output(args, text=True, timeout=10)
    lines = output.splitlines()
    matches = []
    for line in lines:
        event = json.loads(line)
        state["journal_cursor"] = event["__CURSOR"]
        message = event.get("MESSAGE", "")
        if isinstance(message, str) and re.search(r"error|exception|traceback|failed|warning|timed out", message, re.I):
            matches.append({"timestamp_us": event["__REALTIME_TIMESTAMP"], "message": message[:4000]})
    for item in matches:
        append_json(root / "errors" / f"{now:%Y-%m-%d}.jsonl", item)
    return {"lines": len(lines), "matching_lines": len(matches), "possibly_truncated": len(lines) >= 2000}


def diagnostic_sample(root: Path, state: dict, now: datetime, *, source: Path | None = None) -> dict:
    """Read the durable host log, even when INFO is filtered out of journald."""
    source = source or default_package_layout(get_settings()).pycache.parent / "runtime-diagnostics.jsonl"
    if not source.exists():
        return {"records": 0, "categories": [], "lag_bytes": 0}
    stat = source.stat()
    cursor = state.get("diagnostic_cursor", {})
    maximum = 2 * 1024 * 1024
    valid_cursor = cursor.get("inode") == stat.st_ino and cursor.get("offset", 0) <= stat.st_size
    offset = cursor["offset"] if valid_cursor else max(0, stat.st_size - maximum)
    manifest = root / "manifest.json"
    since = json.loads(manifest.read_text())["created_at"] if manifest.exists() else ""
    categories = Counter()
    output = root / "runtime-diagnostics" / f"{now:%Y-%m-%d}.jsonl.gz"
    output.parent.mkdir(parents=True, exist_ok=True)
    records = 0
    with source.open("rb") as stream, gzip.open(output, "at", encoding="utf-8") as archive:
        stream.seek(offset)
        if offset and not valid_cursor:
            stream.readline()  # initial bounded tail can start inside a record
        end = stream.tell()
        while stream.tell() - offset < maximum:
            start = stream.tell()
            line = stream.readline()
            if not line or not line.endswith(b"\n"):
                end = start  # retry an incomplete final record next minute
                break
            record = json.loads(line)
            end = stream.tell()
            if record.get("at", "") < since:
                continue
            categories[(record.get("event", "unknown"), record.get("category", "unknown"))] += 1
            archive.write(json.dumps(record, ensure_ascii=False) + "\n")
            records += 1
    state["diagnostic_cursor"] = {"inode": stat.st_ino, "offset": end}
    return {
        "records": records, "lag_bytes": max(0, source.stat().st_size - end),
        "initial_history_bytes_skipped": offset if not valid_cursor else 0,
        "categories": [{"event": event, "category": category, "count": count}
                       for (event, category), count in sorted(categories.items())],
    }


def metrics(sample: dict) -> dict:
    api = sample["api"]
    ready = api.get("readiness", {}).get("data", {})
    runtime = ready.get("runtime", {})
    learning = runtime.get("learning", {})
    frontier = runtime.get("coordinator", {}).get("frontier") or {}
    new_lane = frontier.get("new_lane") or {}
    recrawl_lane = frontier.get("recrawl_lane") or {}
    queue_size = frontier.get("queue_size")
    if queue_size is None and ("queue_size" in new_lane or "queue_size" in recrawl_lane):
        queue_size = (new_lane.get("queue_size") or 0) + (recrawl_lane.get("queue_size") or 0)
    database = sample.get("database", {})
    labels = database.get("labels")
    labeled = sum(row["count"] for row in labels if row["label"] is not None) if labels is not None else None
    irrelevant = sum(row["count"] for row in labels if row["label"] == "irrelevant") if labels is not None else None
    return {
        "console_only": runtime.get("console_only"),
        "execution": ready.get("execution_readiness", {}).get("status"),
        "execution_reasons": ready.get("execution_readiness", {}).get("reasons"),
        "frontier_estimate": api.get("frontier", {}).get("data", {}).get("counts", {}).get("frontier", {}).get("estimated_total"),
        "active_calls": runtime.get("package_runtime", {}).get("active_count"),
        "scan_cursor": frontier.get("scan_cursor"), "queue_size": queue_size,
        "new_lane": new_lane or None, "recrawl_lane": recrawl_lane or None,
        "learning_state": learning.get("state"),
        "learning_error": learning.get("error"),
        "page_model": learning.get("model"),
        "frontier_decisions": learning.get("frontier_decisions"),
        "keyword_matcher": learning.get("keyword_matcher"),
        "sampling": learning.get("sampling"),
        "feature_budget": [{k: family.get(k) for k in ("family", "feature_count", "max_features", "feature_bytes", "max_feature_bytes", "sample_count")} for family in learning.get("families", [])],
        "jobs": database.get("job_counts", {}),
        "executions": database.get("executions", []),
        "execution_counts": database.get("execution_counts", {}),
        "packages": database.get("packages", {}),
        "term_review": {key: api.get("terms", {}).get("data", {}).get(key)
                        for key in ("candidate_total", "pending_total", "evidence")},
        "labeled_pages": labeled, "irrelevant_fraction": irrelevant / labeled if labeled else None,
        "captures_120s": database.get("captures_120s"),
        "artifact_bytes": database.get("artifact_bytes"),
    }


def write_latest_report(root: Path, sample: dict) -> None:
    data = sample["metrics"]
    host = sample.get("host", {})
    sampling = data.get("sampling") or {}
    service_state = host.get("service", {}).get("ActiveState")
    stopped = service_state in {"inactive", "failed", "deactivating"}
    executing = service_state == "active" and data.get("console_only") is False
    observations = []
    if stopped:
        observations.append("主服务已停止，抓取与 LLM 未执行；工作流和执行状态为数据库保留值。")
    for component, error in sample.get("collector_errors", {}).items():
        observations.append(f"{component} 采集失败：{error}")
    for name, result in sample["api"].items():
        if "error" in result and not stopped:
            observations.append(f"{name} API 采样失败：{result['error']}")
    if data.get("console_only"):
        observations.append("已按操作员要求停止爬取与 LLM；前端和查询 API 保持运行。")
    if executing and data.get("execution") != "ready":
        observations.append(f"平台执行状态未就绪：{data.get('execution_reasons')}。")
    if executing and sampling.get("state") != "ready":
        observations.append("在线标注/学习状态未就绪；查看 latest.json 中的具体失败计数。")
    if executing and data.get("learning_state") not in {None, "ready"}:
        observations.append(f"页面学习状态异常：{data.get('learning_state')}（{data.get('learning_error')}）。")
    if (sampling.get("counts") or {}).get("dropped_full", 0) > 0:
        observations.append(f"标注抽样队列曾满载丢弃 {sampling['counts']['dropped_full']} 页；检查标注吞吐或并发配置。")
    if sampling.get("last_error"):
        observations.append(f"标注抽样存在最近错误：{sampling['last_error']}。")
    if executing and data.get("execution_counts", {}).get("queued", 0) > data.get("execution_counts", {}).get("running", 0):
        observations.append("等待中的 LLM 执行多于运行中的执行；需结合后续样本判断积压趋势。")
    if (data.get("labeled_pages") or 0) >= 30 and (data.get("irrelevant_fraction") or 0) >= 0.9:
        observations.append("当前带标签页面中无关占比超过 90%；这是被选择的样本分布，不代表全部抓取页面。")
    captures = data.get("captures_120s") or {}
    if executing and captures.get("count") == 0:
        observations.append("最近120秒没有新Capture；即使调度线程运行，也尚无实际获取吞吐。需核对路由暂停、等待工作流和调度资格。")
    if captures.get("count", 0) >= 10 and (captures.get("failure_fraction") or 0) >= 0.3:
        observations.append("最近120秒请求失败率≥30%（仅无传输错误的2xx计成功）；查看HTTP状态与传输错误分布。")
    if captures.get("duration_missing_count", 0):
        observations.append("无响应的传输失败尚未保留真实耗时；监控已将这些记录排除在耗时分位数之外，不能把其近零时长当作快速失败。")
    if sample.get("diagnostics", {}).get("lag_bytes", 0) > 2 * 1024 * 1024:
        observations.append("结构化运行日志增量超过本次2MiB读取预算，采集存在积压；后续采样继续读取。")
    snapshots = sample.get("snapshots", {})
    if snapshots.get("accounting_warning"):
        observations.append(f"快照配额统计异常：{snapshots['accounting_warning']}。新试运行会在恢复配额统计前拒绝启动。")
    if snapshots.get("configured") and snapshots.get("free_bytes", 0) < 8 * 1024**3:
        observations.append("可写快照存储剩余空间不足8GiB；应释放试运行分支或扩容，避免影响正式数据库写入。")
    if host.get("disk_free_bytes", 0) < 8 * 1024**3:
        observations.append("宿主磁盘剩余空间不足8GiB；稀疏镜像的逻辑空闲空间不能替代宿主实际空闲空间。")
    for item in sample.get("diagnostics", {}).get("categories", []):
        if item["category"] in {"process_crash", "host_error", "unknown"}:
            observations.append(f"发现运行异常：{item['event']} / {item['category']} 共{item['count']}条事件，完整诊断已归档。")
    if data.get("jobs", {}).get("awaiting_review", 0):
        observations.append("存在待审核工作流；生成产物不等于已发布package，待审期间相关路由可能继续等待。")
    evidence = (data.get("term_review") or {}).get("evidence") or {}
    if evidence and evidence.get("positive_observations", 0) < 3:
        observations.append("新术语审核尚不足3次正例观察，不能期望出现满足两次后续正例命中的自动候选；旧词库统计不回填。")
    for family in data.get("feature_budget", []):
        if family["feature_count"] >= family["max_features"] * 0.98:
            observations.append(f"{family['family']} 的特征数接近预算上限，需检查淘汰对效果的影响；不等同于内存泄漏。")
    for name, change in data.get("failure_counter_increases", {}).items():
        observations.append(f"{name} 相对上次采样增加{change}；检查当前运行诊断与错误记录。")
    sample["observations"] = observations
    capture = data.get("captures_120s") or {}
    memory = host.get("memory_bytes", 0) / 1024**2
    if stopped:
        mode = "已停止"
    elif data.get("console_only") is True:
        mode = "仅控制台：执行已停止，工作流状态为保留的阶段"
    elif executing:
        mode = "正常执行"
    else:
        mode = "未知：未取得运行状态"
    page_model = data.get("page_model") or {}
    km = data.get("keyword_matcher") or {}
    new_lane = data.get("new_lane") or {}
    recrawl_lane = data.get("recrawl_lane") or {}
    sampling_counts = sampling.get("counts") or {}
    values = [
        ("服务", host.get("service", {}).get("ActiveState")),
        ("运行模式", mode),
        ("执行 / 学习 / 标注", f"{data.get('execution')} / {data.get('learning_state')} / {sampling.get('state')}"),
        ("Frontier URL 估计总数（含已处理）", data.get("frontier_estimate")),
        ("URL 估计总数变化 / 分钟", data.get("frontier_estimate_per_minute")),
        ("Frontier 车道（新 / 复抓 队列|在途）",
         f"{new_lane.get('queue_size')}|{new_lane.get('in_flight_count')} / {recrawl_lane.get('queue_size')}|{recrawl_lane.get('in_flight_count')}"),
        ("当前脚本调用", data.get("active_calls")),
        ("页面模型（模式/标签/参照/稀疏/融合）",
         f"{page_model.get('reference_mode')} / {page_model.get('labels')} / {page_model.get('reference_pages')} / {page_model.get('sparse_active')} / {page_model.get('meta_model')}"
         if page_model else None),
        ("标注抽样（当前率 / 队列|在标 / warm / 满载丢弃）",
         f"{sampling.get('current_rate')} / {sampling.get('pending_labels')}|{sampling.get('active_labels')} / {sampling.get('warm_selected')}/{sampling.get('warm_labels')} / {sampling_counts.get('dropped_full', 0)}"
         if sampling else None),
        ("链接准入分布", json.dumps(data.get("frontier_decisions") or {}, ensure_ascii=False)),
        ("词表学习（TierA / TierB / 负词 / 人工决定）",
         f"{km.get('tier_a_count')} / {km.get('tier_b_count')} / {km.get('learned_negative_count')} / {km.get('decision_count')}"
         if km else None),
        ("包级工作流状态", json.dumps(data.get("jobs") if "database" in sample else None, ensure_ascii=False)),
        ("LLM 执行状态（持久化）", json.dumps(data.get("execution_counts") if "database" in sample else None, ensure_ascii=False)),
        ("LLM 执行阶段", json.dumps(data.get("executions") if "database" in sample else None, ensure_ascii=False)),
        ("已发布 / 暂停 package", f"{data.get('packages', {}).get('released')} / {data.get('packages', {}).get('runtime_paused')}"),
        ("标注页面 / 无关比例", f"{data.get('labeled_pages')} / {data.get('irrelevant_fraction')}"),
        ("最近 120 秒 Capture 数", capture.get("count")),
        ("最近 120 秒请求成功 / 失败", f"{capture.get('success_count')} / {capture.get('failure_count')}"),
        ("最近 120 秒 HTTP 状态", json.dumps(capture.get("http_status", {}))),
        ("最近 120 秒失败原因", json.dumps(capture.get("failure_reasons", {}))),
        ("术语候选 / 待验证提案", f"{data.get('term_review', {}).get('candidate_total')} / {data.get('term_review', {}).get('pending_total')}"),
        ("新术语正例 / 负例观察", f"{evidence.get('positive_observations')} / {evidence.get('negative_observations')}"),
        ("已获HTTP响应耗时 P50 / P95（秒）", f"{capture.get('duration_p50_seconds')} / {capture.get('duration_p95_seconds')}"),
        ("耗时样本数 / 缺失数", f"{capture.get('duration_sample_count')} / {capture.get('duration_missing_count')}"),
        ("服务进程树内存 MiB", round(memory, 1)),
        ("服务进程树 CPU 核心数", data.get("cpu_cores_used")),
        ("可写快照数 / 独占 MiB", f"{snapshots.get('preview_count')} / {round(snapshots.get('preview_exclusive_bytes', 0) / 1024**2, 1)}"),
        ("快照存储容量 GiB", round(snapshots["capacity_bytes"] / 1024**3, 1) if snapshots.get("configured") else None),
        ("快照存储剩余 GiB", round(snapshots.get("free_bytes", 0) / 1024**3, 1) if snapshots.get("configured") else None),
        ("宿主磁盘剩余 GiB", round(host["disk_free_bytes"] / 1024**3, 1) if "disk_free_bytes" in host else None),
        ("本次采样耗时（秒）", sample["collector_seconds"]),
        ("运行退出分类（本次日志增量）", json.dumps(sample.get("diagnostics", {}).get("categories", []), ensure_ascii=False)),
    ]
    content = (
        f"# 当前运维观测\n\n更新时间：{sample['at']}\n\n"
        "| 指标 | 值 |\n|---|---|\n"
        + "\n".join(f"| {name} | {value} |" for name, value in values)
        + "\n\n## 待核对现象\n\n"
        + ("\n".join(f"- {item}" for item in observations) or "本次未触发自动观察条件。")
        + "\n\n## 采样边界\n\n"
        "每分钟读取运行状态；数据库连接只读，单条查询限时 2 秒。最近 Capture 统计上限 5000 条，"
        "LLM 工作流详情上限500条，全局状态计数不截断。截断标志保存在latest.json。样本窗口会重叠，不能把各窗口数量直接相加。"
        "包级工作流来自 authoring_workflows，LLM 执行来自 llm_jobs；工作流 generating 不代表执行 running，停机时持久化状态也不代表有进程运行。"
        "对话年龄包含停机时间，不等于排队等待或本次LLM执行耗时；进程名统计也不等同于正在生成的逻辑任务数。\n\n"
        "Frontier 总数来自平台的 PostgreSQL 统计估计，会阶梯式更新；估计数暂时不变不表示没有发现新 URL。\n\n"
        "人工诊断见 FINDINGS.md，历史样本在 samples/，工作流状态变化在 job-transitions.jsonl，"
        "服务错误日志摘录在 errors/。\n"
    )
    temporary = root / "LATEST.md.tmp"
    temporary.write_text(content)
    temporary.replace(root / "LATEST.md")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--api", default="http://127.0.0.1:8001")
    args = parser.parse_args()
    root = args.output
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    state_path = root / "collector-state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    now = datetime.now(UTC)
    sample = {"at": now.isoformat(), "api": {}, "collector_errors": {}}
    started = time.monotonic()
    with httpx.Client(base_url=args.api, trust_env=False, timeout=5) as client, ThreadPoolExecutor(max_workers=3) as pool:
        sample["api"] = dict(pool.map(lambda item: read_api(client, item), [
            ("health", "/health"), ("readiness", "/api/readiness"), ("frontier", "/api/frontier/summary"),
            ("terms", "/api/topic-review/term-candidates?limit=1"),
        ]))
    for name, collect in (("database", lambda: database_sample(now)), ("host", host_sample), ("snapshots", snapshot_sample),
                          ("journal", lambda: journal_sample(root, state, now)),
                          ("diagnostics", lambda: diagnostic_sample(root, state, now))):
        try:
            sample[name] = collect()
        except Exception as exc:
            # An unavailable component is an observation; keep collecting the others.
            sample["collector_errors"][name] = f"{type(exc).__name__}: {exc}"
    sample["metrics"] = metrics(sample)
    previous = state.get("last_sample", {})
    interval = now.timestamp() - previous.get("timestamp", now.timestamp())
    if interval > 0:
        for key in ("frontier_estimate", "artifact_bytes"):
            before, after = previous.get(key), sample["metrics"].get(key)
            if before is not None and after is not None:
                sample["metrics"][key + "_per_minute"] = (after - before) * 60 / interval
        host = sample.get("host", {})
        cpu = host.get("cpu", {}).get("usage_usec")
        pid = host.get("service", {}).get("MainPID")
        if cpu is not None and previous.get("pid") == pid and previous.get("cpu_usec") is not None:
            sample["metrics"]["cpu_cores_used"] = (cpu - previous["cpu_usec"]) / 1e6 / interval
    sampling = sample["metrics"].get("sampling") or {}
    sampling_counts = sampling.get("counts") or {}
    counters = {
        **{name: sampling_counts.get(name, sampling.get(name, 0)) for name in ("label_failures", "learning_failures", "scheduling_failures")},
        "service_restarts": int(sample.get("host", {}).get("service", {}).get("NRestarts", 0)),
        "oom_kills": sample.get("host", {}).get("memory_events", {}).get("oom_kill", 0),
    }
    sample["metrics"]["failure_counter_increases"] = {
        name: value - previous["failure_counters"][name]
        for name, value in counters.items()
        if name in previous.get("failure_counters", {}) and value > previous["failure_counters"][name]
    }
    known = state.setdefault("jobs", {})
    for job in sample.get("database", {}).get("jobs", []):
        identity = str(job["id"])
        if known.get(identity) != job["state"]:
            append_json(root / "job-transitions.jsonl", {"at": now.isoformat(), "previous_observed_state": known.get(identity), **job})
            known[identity] = job["state"]
    sample["collector_seconds"] = round(time.monotonic() - started, 3)
    write_latest_report(root, sample)
    previous_observations = state.get("observations", [])
    if sample["observations"] != previous_observations:
        append_json(root / "observation-changes.jsonl", {
            "at": sample["at"], "observations": sample["observations"],
            "new": [item for item in sample["observations"] if item not in previous_observations],
            "cleared": [item for item in previous_observations if item not in sample["observations"]],
        })
        state["observations"] = sample["observations"]
    append_json(root / "samples" / f"{now:%Y-%m-%d}.jsonl", sample)
    write_json(root / "latest.json", sample)
    state["last_sample"] = {
        "timestamp": now.timestamp(), "frontier_estimate": sample["metrics"].get("frontier_estimate"),
        "artifact_bytes": sample["metrics"].get("artifact_bytes"),
        "cpu_usec": sample.get("host", {}).get("cpu", {}).get("usage_usec"),
        "pid": sample.get("host", {}).get("service", {}).get("MainPID"),
        "failure_counters": counters,
    }
    write_json(state_path, state)
    print(json.dumps({"at": sample["at"], "collector_seconds": sample["collector_seconds"], "errors": sample["collector_errors"], "metrics": sample["metrics"]}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
