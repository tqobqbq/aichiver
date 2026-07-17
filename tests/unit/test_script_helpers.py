from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import webarchiver.script_runtime.helpers as script_helpers
from webarchiver.db.enums import ScriptStatus
from webarchiver.script_runtime.helpers import get_script_trial_summary, load_script_review_metadata


class _FakeScriptQuery:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def filter(self, *args: object) -> "_FakeScriptQuery":
        return self

    def one_or_none(self) -> object:
        return self.rows[0] if self.rows else None

    def all(self) -> list[object]:
        return list(self.rows)


class _FakeDb:
    def __init__(self, script: object, packages: list[object] | None = None) -> None:
        self.script = script
        self.packages = list(packages or [])

    def query(self, *models: object) -> _FakeScriptQuery:
        model_name = getattr(models[0], "__name__", "") if models else ""
        return _FakeScriptQuery(self.packages if model_name == "SiteAiPackage" else [self.script])


class _FakeCodebook:
    def __init__(self, code_id: int) -> None:
        self.code_id = code_id
        self.calls: list[tuple[object, str]] = []

    def get_or_create(self, db: object, name: str) -> int:
        self.calls.append((db, name))
        return self.code_id


def test_codebook_helpers_pass_db_session_to_db_codebooks(monkeypatch) -> None:
    db = object()
    scheme_codebook = _FakeCodebook(11)
    content_type_codebook = _FakeCodebook(13)
    monkeypatch.setattr(script_helpers, "scheme_codes", scheme_codebook)
    monkeypatch.setattr(script_helpers, "content_type_codes", content_type_codebook)

    assert script_helpers.get_or_create_scheme_code(db, "https") == 11
    assert script_helpers.get_or_create_content_type_code(db, "text/html") == 13

    assert scheme_codebook.calls == [(db, "https")]
    assert content_type_codebook.calls == [(db, "text/html")]


def test_record_script_trial_can_join_callers_transaction() -> None:
    row = SimpleNamespace()

    class Db:
        def __init__(self) -> None:
            self.added = None
            self.committed = False
            self.flushed = False
            self.refreshed = None

        def add(self, value) -> None:
            self.added = value

        def commit(self) -> None:
            self.committed = True

        def flush(self) -> None:
            self.flushed = True

        def refresh(self, value) -> None:
            self.refreshed = value

    db = Db()
    with patch("webarchiver.script_runtime.helpers.ScriptTrial", return_value=row):
        result = script_helpers.record_script_trial(
            db,
            script_id=7,
            capture_kind="get",
            capture_id=9,
            success=True,
            self_validation_passed=True,
            validation_report_json=None,
            commit=False,
        )

    assert result is row
    assert db.added is row
    assert db.flushed is True
    assert db.committed is False
    assert db.refreshed is row


def test_record_script_trial_still_commits_by_default() -> None:
    row = SimpleNamespace()
    db = MagicMock()

    with patch("webarchiver.script_runtime.helpers.ScriptTrial", return_value=row):
        script_helpers.record_script_trial(
            db,
            script_id=7,
            capture_kind="get",
            capture_id=9,
            success=True,
            self_validation_passed=True,
            validation_report_json=None,
        )

    db.commit.assert_called_once_with()
    db.flush.assert_not_called()


def test_approved_active_plan_script_can_apply_its_cursor_ddl() -> None:
    script = SimpleNamespace(
        script_path="/scripts/site_packages/7/plans.py",
        status=ScriptStatus.ACTIVE,
        is_active=True,
        reviewed_at=datetime.now(UTC),
    )

    package = SimpleNamespace(
        script_id=7,
        package_path="/scripts/site_packages/7",
        status="approved",
        approved_at=datetime.now(UTC),
        manifest_json={"plans": [{"entry": "plans.py:incremental"}]},
    )

    assert script_helpers.can_enable_real_ddl(_FakeDb(script, [package]), script_id=7) is True


def test_unrelated_active_plan_filename_does_not_bypass_trial_gate() -> None:
    script = SimpleNamespace(
        script_path="/scripts/site_packages/rogue/plans.py",
        status=ScriptStatus.ACTIVE,
        is_active=True,
        reviewed_at=datetime.now(UTC),
    )

    with patch("webarchiver.script_runtime.helpers.count_successful_validated_trials", return_value=0):
        assert script_helpers.can_enable_real_ddl(_FakeDb(script), script_id=7) is False


def test_get_script_trial_summary_exposes_generated_spec_save_policy_metadata(tmp_path) -> None:
    script_path = tmp_path / "example.py"
    script_path.write_text(
        "class GeneratedExampleScript:\n"
        "    extraction_schema = {'record_type': 'article'}\n"
        "    capability_policy = {'status': 'allowed'}\n"
        "    generated_spec_save_policy = {\n"
        "        'useful_information': ['article body'],\n"
        "        'template_noise': ['site navigation'],\n"
        "        'evidence_requirements': ['raw capture id'],\n"
        "        'raw_capture_policy': 'required',\n"
        "    }\n\n"
        "    generated_spec_browser_action_plan = [\n"
        "        {'step': 'open-latest', 'tool_name': 'browser.click', 'action': 'click'}\n"
        "    ]\n"
        "    generated_spec_field_quality_expectations = [\n"
        "        {'field': 'title', 'quality_expectations': ['non-empty'], 'evidence_selectors': ['h1']}\n"
        "    ]\n\n"
        "_SCRIPT = GeneratedExampleScript()\n",
        encoding="utf-8",
    )
    script = SimpleNamespace(
        id=7,
        script_path=str(script_path),
        status=ScriptStatus.TRIAL,
        reviewed_at=None,
        review_note=None,
    )

    with patch("webarchiver.script_runtime.helpers.count_successful_validated_trials", return_value=0), patch(
        "webarchiver.script_runtime.helpers.can_enable_real_ddl", return_value=False
    ), patch("webarchiver.script_runtime.helpers.recent_script_trials", return_value=[]):
        summary = get_script_trial_summary(_FakeDb(script), script_id=7)

    assert summary["script_metadata"]["generated_spec_save_policy"] == {
        "useful_information": ["article body"],
        "template_noise": ["site navigation"],
        "evidence_requirements": ["raw capture id"],
        "raw_capture_policy": "required",
    }
    assert summary["script_metadata"]["extraction_schema"] == {"record_type": "article"}
    assert summary["script_metadata"]["capability_policy"] == {"status": "allowed"}
    assert summary["script_metadata"]["generated_spec_browser_action_plan"] == [
        {"step": "open-latest", "tool_name": "browser.click", "action": "click"}
    ]
    assert summary["script_metadata"]["generated_spec_field_quality_expectations"] == [
        {"field": "title", "quality_expectations": ["non-empty"], "evidence_selectors": ["h1"]}
    ]


def test_load_script_review_metadata_reads_literals_without_importing_script(tmp_path) -> None:
    script_path = tmp_path / "generated_example.py"
    script_path.write_text(
        "raise RuntimeError('top-level execution should not happen')\n\n"
        "class GeneratedExampleScript:\n"
        "    extraction_schema = {'record_type': 'article'}\n"
        "    capability_policy = {'status': 'allowed'}\n"
        "    generated_spec_save_policy = {\n"
        "        'useful_information': ['article body'],\n"
        "        'template_noise': ['global nav'],\n"
        "        'evidence_requirements': ['raw capture id'],\n"
        "        'raw_capture_policy': 'required',\n"
        "    }\n\n"
        "_SCRIPT = GeneratedExampleScript()\n",
        encoding="utf-8",
    )

    metadata = load_script_review_metadata(str(script_path))

    assert metadata["generated_spec_save_policy"]["useful_information"] == ["article body"]
    assert metadata["extraction_schema"] == {"record_type": "article"}
    assert metadata["capability_policy"] == {"status": "allowed"}
