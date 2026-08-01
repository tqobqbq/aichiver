from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_architecture_describes_platform_kernel_and_script_packages() -> None:
    architecture = _read("docs/architecture.md")
    assert "平台内核" in architecture
    assert "脚本包" in architecture
    assert "脚本优先、平台治理、试运行晋升" in architecture
    assert "site_structure_summary" in architecture
    assert "site_structure_expectations" in architecture
    assert "benchmark_score" in architecture
    assert "duplicate-canonical-url" in architecture
    assert "storage_lifecycle.py" in architecture
    assert "搜索只覆盖 URL、状态和 capture 元数据" in architecture
    assert "不跨请求、跨 worker 暂存响应体" in architecture
    assert "回放直接把精确 URL 身份解析到 `get_captures` / `post_captures` 事实" in architecture
    assert "不保留派生 replay projection 或专用表" in architecture
    assert "replay_qa" in architecture
    assert "用户已明确决定不提供" in architecture
    assert "只保留内部 capture manifest、dependency index、render/replay 与 payload reuse 证据" in architecture
    assert "capture_completed" in architecture
    assert "capability_policy" in architecture
    assert "template generation injects default capability_policy" in architecture
    assert "capability_policy must be allowed" in architecture
    assert "typed HTTP request transport" in architecture
    assert "不再注入或选择 transport module" in architecture
    assert "轮转扫描" in architecture
    assert "完成水位" in architecture
    assert "`get_urls`" in architecture


def test_security_describes_trial_to_trusted_generated_packages() -> None:
    security = _read("docs/security.md")
    assert "Trial packages" in security
    assert "Trusted packages" in security
    assert "trial schema" in security
    assert "artifact namespace 由 package id 和 trial run id 派生" in security
    assert "review_note" in security


def test_rollout_describes_package_promotion() -> None:
    rollout = _read("docs/rollout.md")
    assert "整体晋升" in rollout
    assert "site_ai/records.py" in rollout
    assert "package_promotion.py" in rollout
    assert "acceptance_status=accepted" in rollout
    assert "blocked_trial_quota" in rollout
    assert "没有 selected promotion" in rollout
    assert "不落盘为 URL blocked/parking 状态" in rollout
    assert "artifact namespace 由 package id 和 trial run id 派生" in rollout


def test_security_and_architecture_describe_trial_db_role_isolation() -> None:
    security = _read("docs/security.md")
    architecture = _read("docs/architecture.md")

    assert "WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION" in security
    assert "WEBARCHIVER_TRIAL_DATABASE_URL" in security
    assert "restricted PostgreSQL role" in security
    assert "USAGE" in security
    assert "CREATE" in security
    assert "sequence privileges" in security
    assert "完整 hostile-code sandbox" in security
    assert "本机 worker process + 数据库角色/搜索路径隔离" in security
    assert "network egress policy" in security
    assert "OS-level resource boundary" in security
    assert "worker process receives the trial database URL as its project database URL" in architecture
    assert "restricted trial role and trial schema search path" in architecture
    assert "trusted active packages keep the normal database role" in architecture
