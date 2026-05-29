from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import webarchiver.script_runtime.helpers as script_helpers
from webarchiver.db.enums import ScriptStatus
from webarchiver.script_runtime.helpers import get_script_trial_summary, load_script_review_metadata


class _FakeScriptQuery:
    def __init__(self, script: object) -> None:
        self.script = script

    def filter(self, *args: object) -> "_FakeScriptQuery":
        return self

    def one_or_none(self) -> object:
        return self.script


class _FakeDb:
    def __init__(self, script: object) -> None:
        self.script = script

    def query(self, *models: object) -> _FakeScriptQuery:
        return _FakeScriptQuery(self.script)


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
    method_codebook = _FakeCodebook(12)
    content_type_codebook = _FakeCodebook(13)
    monkeypatch.setattr(script_helpers, "scheme_codes", scheme_codebook)
    monkeypatch.setattr(script_helpers, "request_method_codes", method_codebook)
    monkeypatch.setattr(script_helpers, "content_type_codes", content_type_codebook)

    assert script_helpers.get_or_create_scheme_code(db, "https") == 11
    assert script_helpers.get_or_create_method_code(db, "post") == 12
    assert script_helpers.get_or_create_content_type_code(db, "text/html") == 13

    assert scheme_codebook.calls == [(db, "https")]
    assert method_codebook.calls == [(db, "post")]
    assert content_type_codebook.calls == [(db, "text/html")]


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
