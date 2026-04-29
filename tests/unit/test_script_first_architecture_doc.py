from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_architecture_describes_platform_kernel_and_script_packages() -> None:
    architecture = _read("docs/architecture.md")
    assert "Platform kernel" in architecture
    assert "Script package" in architecture
    assert "script-first + trust-promotion" in architecture


def test_security_describes_trial_to_trusted_generated_packages() -> None:
    security = _read("docs/security.md")
    assert "Trial packages" in security
    assert "Trusted packages" in security
    assert "trial schema" in security
    assert "artifact namespace metadata" in security
    assert "review_note" in security
    assert "permanently weak" not in security
    assert "who reviewed" not in security


def test_rollout_describes_package_promotion_not_extractor_only() -> None:
    rollout = _read("docs/rollout.md")
    assert "Package trust promotion" in rollout
    assert "promote_all" in rollout
    assert "blocked_trial_quota" in rollout
    assert "selected promotion is reserved for a later phase" in rollout
    assert "marked `fallback` for later handling" in rollout
    assert "artifact namespace metadata" in rollout


def test_security_and_architecture_describe_trial_db_role_isolation() -> None:
    security = _read("docs/security.md")
    architecture = _read("docs/architecture.md")

    assert "WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION" in security
    assert "WEBARCHIVER_TRIAL_DATABASE_URL" in security
    assert "restricted PostgreSQL role" in security
    assert "USAGE" in security
    assert "CREATE" in security
    assert "sequence privileges" in security
    assert "when the trial role is correctly restricted" in security
    assert "not a container sandbox" in security
    assert "not a network egress policy" in security
    assert "not an OS-level resource boundary" in security
    assert "worker subprocess" in architecture
    assert "control plane claims quota, prepares the trial schema" in architecture
    assert "worker process receives the trial database URL" in architecture
    assert "resolves the package router and capture script inside that restricted process" in architecture
    assert "trial database URL as its project database URL" in architecture
    assert "SessionLocal()" in architecture
    assert "restricted trial role and trial schema search path" in architecture
    assert "trusted active packages keep the normal database role" in architecture
