from __future__ import annotations

import subprocess
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage, SiteAiRecordView
from webarchiver.db.session import Base
from webarchiver.site_ai.gitops import (
    prepare_approval_package_commit,
    publish_prepared_package_commit,
)
from webarchiver.site_ai.production_review import production_review_summary, run_due_production_review
from webarchiver.site_ai.records import PRODUCTION_STAGE
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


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
        apex.route_script_id = script.id
        approved = prepare_approval_package_commit(
            package_path=str(package_dir),
            apex_hostname="example.com",
            package_id=7,
        )
        assert approved is not None
        publish_prepared_package_commit(approved)
        package = SiteAiPackage(
            id=7,
            apex_domain_id=apex.id,
            script_id=script.id,
            apex_hostname="example.com",
            package_path=str(package_dir),
            package_version="test-v1",
            status="approved",
            approved_git_commit=approved.commit,
            production_success_count=100,
            review_checkpoint_json={"action": "llm_review_due", "milestone": 100, "raw_html_included": False},
            change_plan_json={"decision": "generate", "reason": "test"},
            contract_json={},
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
            review_runner=_Provider(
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
        assert package.approved_git_commit == approved.commit
    finally:
        db.close()


def test_production_review_summary_reads_each_manifest_codec_contract(tmp_path) -> None:
    db = _db_session()
    try:
        package_dir = tmp_path / "site_packages" / "7"
        _write_package_files(tmp_path, package_dir)
        (package_dir / "1.py").write_text("VALUE = 2\n", encoding="utf-8")
        (package_dir / "1.codec.html").write_text(to_codec_html(_listing_template()), encoding="utf-8")
        (package_dir / "manifest.json").write_text(
            (
                '{"apex_hostname":"example.com","apex_domain_id":7,"status":"approved",'
                '"crawlers":['
                '{"script_id":1,"script":"0.py","codec":"0.codec.html","active":false},'
                '{"script_id":2,"script":"1.py","codec":"1.codec.html","supersedes":1}'
                ']}\n'
            ),
            encoding="utf-8",
        )
        package = SiteAiPackage(
            id=7,
            apex_domain_id=1,
            script_id=2,
            apex_hostname="example.com",
            package_path=str(package_dir),
            package_version="test-v2",
            status="approved",
            contract_json={"routes": ["retired"]},
        )
        db.add(package)
        db.flush()

        summary = production_review_summary(db, package=package, checkpoint={"action": "llm_review_due"})

        assert "contract" not in summary
        contracts = summary["codec_contracts"]
        assert [row["script"] for row in contracts] == ["0.py", "1.py"]
        assert [row["record_schema"]["record_type"] for row in contracts] == ["article", "listing"]
        assert contracts[0]["active"] is False
        assert contracts[1]["supersedes"] == 1
        assert all("routes" not in row for row in contracts)
    finally:
        db.close()


class _Provider:
    def __init__(self, decision: dict[str, object]) -> None:
        self.decision = decision
        self.summary: dict[str, object] | None = None

    def __call__(self, *, summary: dict[str, object]) -> dict[str, object]:
        self.summary = summary
        assert summary["raw_html_included"] is False
        assert "notes" in summary
        assert "contract" not in summary
        contracts = summary["codec_contracts"]
        assert isinstance(contracts, list)
        assert contracts[0]["script"] == "0.py"
        assert contracts[0]["codec"] == "0.codec.html"
        assert contracts[0]["record_schema"]["record_type"] == "article"
        assert "routes" not in contracts[0]
        return self.decision


def _db_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    return Session()


def _write_package_files(repo: Path, package_dir: Path) -> None:
    for relative in ("notes", "reviews"):
        (package_dir / relative).mkdir(parents=True, exist_ok=True)
    (repo / "site_packages").mkdir(parents=True, exist_ok=True)
    (repo / "site_packages" / "global_prompt.md").write_text("# Global prompt\n", encoding="utf-8")
    (repo / "site_packages" / "global_notes.md").write_text("# Global notes\n", encoding="utf-8")
    (package_dir / "manifest.json").write_text(
        (
            '{"apex_hostname":"example.com","apex_domain_id":7,"status":"approved",'
            '"crawlers":[{"script_id":1,"script":"0.py","codec":"0.codec.html"}]}\n'
        ),
        encoding="utf-8",
    )
    (package_dir / "notes" / "local_notes.md").write_text("# Local notes\n", encoding="utf-8")
    (package_dir / "reviews" / "review_history.jsonl").write_text("", encoding="utf-8")
    (package_dir / "0.py").write_text("VALUE = 1\n", encoding="utf-8")
    (package_dir / "0.codec.html").write_text(to_codec_html(_article_template()), encoding="utf-8")


def _article_template() -> Template:
    return Template(
        page_type="article",
        sample_count=2,
        meta={
            "record_schema": {
                "record_type": "article",
                "required_fields": ["source_url", "title", "body"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["title", "body"]},
        },
        parts=[
            "<main><h1>",
            Hole(field="title"),
            "</h1><article>",
            Hole(field="body", content_kind="rich_html"),
            "</article></main>",
        ],
    )


def _listing_template() -> Template:
    return Template(
        page_type="listing",
        sample_count=2,
        meta={
            "record_schema": {
                "record_type": "listing",
                "required_fields": ["source_url", "name"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["name"]},
        },
        parts=[
            "<main><a>",
            Hole(field="name"),
            "</a></main>",
        ],
    )


def _init_git_repo(root: Path) -> None:
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")


def _git(root: Path, *args: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)
