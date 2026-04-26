from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_operator_quickstart_doc_exists() -> None:
    assert (ROOT / "docs/operator-quickstart.md").exists()


def test_operator_quickstart_documents_trial_db_role_setup() -> None:
    quickstart = (ROOT / "docs/operator-quickstart.md").read_text(encoding="utf-8")

    assert "WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true" in quickstart
    assert "WEBARCHIVER_TRIAL_DATABASE_URL" in quickstart
    assert "WEBARCHIVER_TRIAL_DB_ROLE_NAME" in quickstart
    assert "CREATE ROLE webarchiver_trial" in quickstart
    assert "GRANT CONNECT ON DATABASE webarchiver TO webarchiver_trial" in quickstart
    assert "grants per-schema access to `WEBARCHIVER_TRIAL_DB_ROLE_NAME`" in quickstart
    assert "Do not grant this role write privileges on `public`" in quickstart
    assert "REVOKE CREATE ON SCHEMA public FROM PUBLIC" in quickstart
    assert "verify the trial role cannot create or write objects in `public`" in quickstart
