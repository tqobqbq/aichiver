from __future__ import annotations

import subprocess
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage, SiteAiRecordView
from webarchiver.db.session import Base
from webarchiver.site_ai.gitops import snapshot_candidate_package
from webarchiver.site_ai.production_review import run_due_production_review
from webarchiver.site_ai.records import PRODUCTION_STAGE


def test_llm_production_review_opens_human_finalize_gate_without_mutating_files(tmp_path, monkeypatch) -> None:
    db = _db_session()
    try:
        repo = tmp_path / "repo"
        package_dir = repo / "site_packages" / "7"
        _init_git_repo(repo)
        _write_package_files(repo, package_dir)
        script = CrawlerScript(script_path=str(package_dir / "0.py"), status=ScriptStatus.ACTIVE, is_active=True)
        apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
        db.add_all([script, apex])
        db.flush()
        approved = snapshot_candidate_package(package_path=str(package_dir), apex_hostname="example.com", package_id=7)
        package = SiteAiPackage(
            id=7,
            apex_domain_id=apex.id,
            script_id=script.id,
            apex_hostname="example.com",
            package_path=str(package_dir),
            package_version="test-v1",
            status="approved",
            approved_git_commit=str(approved["commit"]),
            production_success_count=100,
            review_checkpoint_json={"action": "llm_review_due", "milestone": 100, "raw_html_included": False},
            change_plan_json={"decision": "generate", "reason": "test"},
            contract_json={"routes": [], "record_schema": {}, "failure_policy": {}},
        )
        db.add(package)
        db.add(
            SiteAiRecordView(
                apex_domain_id=apex.id,
                site_package_id=7,
                script_id=script.id,
                source_url="https://example.com/a",
                record_key="https://example.com/a",
                record_type="article",
                stage=PRODUCTION_STAGE,
                record_json={"source_url": "https://example.com/a", "title": "Title", "body": "Body"},
            )
        )
        db.flush()
        monkeypatch.setattr("webarchiver.site_ai.review_assets.get_script_root", lambda: repo)

        checkpoint = run_due_production_review(
            db,
            package=package,
            provider_factory=lambda: _Provider(
                {
                    "decision": "update_notes",
                    "reason": "capture a stable selector note",
                    "note": "notes updated",
                    "note_updates": [
                        {"scope": "local", "key": "local_notes", "content": "# Local notes\nUse article.body.\n"},
                        {"scope": "global", "key": "global_notes", "content": "# Global notes\nPrefer stable article selectors.\n"},
                    ],
                }
            ),
        )

        db.refresh(package)
        assert checkpoint is not None
        assert package.status == "approved"
        assert package.review_checkpoint_json["action"] == "human_finalize_due"
        assert package.review_checkpoint_json["llm_recommendation"] == "update_notes"
        assert package.review_checkpoint_json["llm_review_status"] == "completed"
        assert (package_dir / "notes" / "local_notes.md").read_text(encoding="utf-8") == "# Local notes\n"
        assert (repo / "site_packages" / "global_notes.md").read_text(encoding="utf-8") == "# Global notes\n"
        history = (package_dir / "reviews" / "review_history.jsonl").read_text(encoding="utf-8")
        assert "production_review_note_update" not in history
        assert package.approved_git_commit == approved["commit"]
    finally:
        db.close()


class _Provider:
    def __init__(self, decision: dict[str, object]) -> None:
        self.decision = decision
        self.summary: dict[str, object] | None = None

    def review_site_ai_production(self, *, summary: dict[str, object]) -> dict[str, object]:
        self.summary = summary
        assert summary["raw_html_included"] is False
        assert "notes" in summary
        return self.decision


def _db_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    return Session()


def _write_package_files(repo: Path, package_dir: Path) -> None:
    for relative in ("contracts", "notes", "reviews"):
        (package_dir / relative).mkdir(parents=True, exist_ok=True)
    (repo / "site_packages").mkdir(parents=True, exist_ok=True)
    (repo / "site_packages" / "global_prompt.md").write_text("# Global prompt\n", encoding="utf-8")
    (repo / "site_packages" / "global_notes.md").write_text("# Global notes\n", encoding="utf-8")
    (package_dir / "manifest.json").write_text('{"status":"approved"}\n', encoding="utf-8")
    (package_dir / "contracts" / "extraction_contract.json").write_text("{}\n", encoding="utf-8")
    (package_dir / "notes" / "local_notes.md").write_text("# Local notes\n", encoding="utf-8")
    (package_dir / "reviews" / "review_history.jsonl").write_text("", encoding="utf-8")
    (package_dir / "0.py").write_text("VALUE = 1\n", encoding="utf-8")


def _init_git_repo(root: Path) -> None:
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")


def _git(root: Path, *args: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)
