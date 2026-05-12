from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_script_authoring_doc_exists() -> None:
    assert (ROOT / "docs/script-authoring.md").exists()


def test_script_authoring_distinguishes_trial_and_trusted_capability() -> None:
    authoring = (ROOT / "docs/script-authoring.md").read_text(encoding="utf-8")

    assert "Trial package code may run real capture logic" in authoring
    assert "restricted PostgreSQL role" in authoring
    assert "Reviewed and promoted packages" in authoring
    assert "network egress is not restricted by this mode" in authoring
    assert "`ScriptContext`" in authoring


def test_script_authoring_documents_lightweight_route_package_manifest() -> None:
    authoring = (ROOT / "docs/script-authoring.md").read_text(encoding="utf-8")

    assert "`manifest.json`" in authoring
    assert "`route_url`" in authoring


def test_script_authoring_documents_generated_trial_worker_boundary() -> None:
    authoring = (ROOT / "docs/script-authoring.md").read_text(encoding="utf-8")

    assert "generated-script trial evaluation" in authoring
    assert "worker capture boundary" in authoring


def test_script_authoring_documents_generated_sample_site_structure_evidence() -> None:
    authoring = (ROOT / "docs/script-authoring.md").read_text(encoding="utf-8")

    assert "site_structure" in authoring
    assert "DOM shape" in authoring
    assert "auth-wall signals" in authoring
