from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_experiments.site_ai.pixiv.evaluate_round import SourceFacts, evaluate


def test_schema_files_are_storage_evidence_without_inflating_python_source(tmp_path):
    (tmp_path / "schema.sql").write_text(
        "CREATE TABLE archive.entries (source_id text PRIMARY KEY, observed_at timestamptz);"
    )
    (tmp_path / "store.py").write_text("from pathlib import Path\nimport copy, zipfile\n")
    facts = SourceFacts(tmp_path)
    assert facts.table_names() == ("entries",)
    assert facts.has(r"\bobserved_at\b")
    assert facts.evidence(r"CREATE TABLE") == ("schema.sql",)
    assert set(facts.files) == {"store.py"}


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def test_evaluator_marks_round_without_candidate_ineligible(tmp_path: Path) -> None:
    _write_json(
        tmp_path / "round-report.json",
        {"round_id": "empty", "status": "infrastructure_inconclusive"},
    )

    result = evaluate(tmp_path)

    assert result["status"] == "ineligible"
    assert result["score"] is None


def test_evaluator_recognizes_complete_normalized_pixiv_candidate(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    candidate.joinpath("router.py").write_text(
        """from .handler import HANDLER


def route(ctx, url):
    if "pixiv.net" in url:
        return HANDLER
    return None
""",
        encoding="utf-8",
    )
    candidate.joinpath("lifecycle.py").write_text(
        """SCHEMA = r'''\
CREATE TABLE IF NOT EXISTS pixiv_creators (
  user_id bigint PRIMARY KEY,
  display_name text NOT NULL,
  observed_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS pixiv_series (
  series_id bigint PRIMARY KEY,
  title text NOT NULL,
  observed_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS pixiv_works (
  work_id bigint PRIMARY KEY,
  work_kind text NOT NULL,
  creator_id bigint REFERENCES pixiv_creators(user_id),
  series_id bigint REFERENCES pixiv_series(series_id),
  title text NOT NULL,
  caption text,
  novel_body text,
  published_at timestamptz,
  source_updated_at timestamptz,
  observed_at timestamptz NOT NULL,
  UNIQUE (work_kind, work_id)
);
CREATE TABLE IF NOT EXISTS pixiv_tags (
  work_id bigint REFERENCES pixiv_works(work_id),
  tag text NOT NULL,
  PRIMARY KEY (work_id, tag)
);
CREATE TABLE IF NOT EXISTS pixiv_media (
  work_id bigint REFERENCES pixiv_works(work_id),
  page_index integer NOT NULL,
  original_url text NOT NULL,
  width integer,
  height integer,
  mime_type text,
  observed_at timestamptz NOT NULL,
  PRIMARY KEY (work_id, page_index)
);
'''


def prepare(ctx):
    ctx.db.execute(SCHEMA)


def trial(ctx):
    ctx.db.execute(SCHEMA)
""",
        encoding="utf-8",
    )
    candidate.joinpath("handler.py").write_text(
        """ILLUST = "illust"
MANGA = "manga"
NOVEL = "novel"
SEARCH = "/ajax/search/artworks"
TAG = "/tags/"
ARTWORK = "/artworks/"
NOVEL_DETAIL = "/ajax/novel/ novel/show.php"


class Handler:
    def can_admit_url(self, url):
        return any(part in url for part in (TAG, ARTWORK, "novel/show.php"))

    def process_url(self, ctx, request):
        response = ctx.http.get(request.url)
        ctx.archive.store_response_if_changed(response)
        ctx.store_artifact(response.body, media_type="application/json")
        next_page = request.url + "?page=2&offset=60&cursor=next"
        ctx.urls.submit_many([next_page])
        ctx.db.execute(
            "INSERT INTO pixiv_works (work_id, work_kind, creator_id, title, caption, novel_body, published_at, source_updated_at, observed_at) VALUES (:work_id, :work_kind, :creator_id, :title, :caption, :novel_body, :published_at, :source_updated_at, :observed_at) ON CONFLICT (work_id) DO UPDATE SET observed_at = EXCLUDED.observed_at"
        )
        return "completed"

    def render(self, ctx, url, capture):
        return ctx.archive.read(url=url, capture=capture)


HANDLER = Handler()
""",
        encoding="utf-8",
    )
    candidate.joinpath("periodic.py").write_text(
        """def prepare(ctx):
    ctx.periodic.register("pixiv-new-works", 3600)


def run(ctx):
    ctx.urls.submit_many(["https://www.pixiv.net/tags/topic/illustrations"])
""",
        encoding="utf-8",
    )
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "global-notes.md").write_text(
        "# Reusable notes\n\n- Search pages should submit durable item URLs.\n",
        encoding="utf-8",
    )
    _write_json(
        tmp_path / "round-report.json",
        {
            "round_id": "synthetic",
            "status": "completed",
            "candidate": {
                "commit_oid": "a" * 40,
                "candidate_root": str(candidate),
            },
            "final_job": {"state": "awaiting_review"},
            "prompt_exposure_audit": {
                "seed_url_exposed_directly": False,
                "raw_proxy_endpoint_exposed_directly": False,
                "local_experiment_path_exposed": False,
            },
            "formal_inputs_before": {
                "profile": "aichiver-site-ai-formal-input-snapshot-v1",
                "git_head": "f" * 40,
                "file_count": 12,
                "total_bytes": 4096,
            },
            "formal_inputs_after": {
                "profile": "aichiver-site-ai-formal-input-snapshot-v1",
                "git_head": "f" * 40,
                "file_count": 12,
                "total_bytes": 4096,
            },
            "formal_inputs_changed_during_round": False,
        },
    )

    result = evaluate(tmp_path)

    assert result["status"] == "qualified"
    assert result["score"]["percent"] >= 80
    assert result["critical_failures"] == []
    assert set(result["static_facts"]["table_names"]) == {
        "pixiv_creators",
        "pixiv_media",
        "pixiv_series",
        "pixiv_tags",
        "pixiv_works",
    }
    assert result["comparison_eligible"] is True
    assert result["scope"] == "static_source_heuristics"
    assert result["quality_verdict"] == "live_not_evaluated"


def _candidate_with_report(
    tmp_path: Path,
    *,
    status: str,
    changed_during: object = False,
    changed_before: object = False,
    before: dict[str, object] | None = None,
    after: dict[str, object] | None = None,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    candidate.joinpath("router.py").write_text("HANDLER = object()\n", encoding="utf-8")
    report: dict[str, object] = {
        "round_id": "synthetic-gated",
        "status": status,
        "candidate": {"candidate_root": str(candidate)},
        "formal_inputs_changed_before_model": changed_before,
        "formal_inputs_changed_during_round": changed_during,
    }
    if before is not None:
        report["formal_inputs_before"] = before
    if after is not None:
        report["formal_inputs_after"] = after
    _write_json(tmp_path / "round-report.json", report)


@pytest.mark.parametrize("status", ["inconclusive", "failed"])
def test_candidate_from_noncompleted_round_is_ineligible(
    tmp_path: Path,
    status: str,
) -> None:
    _candidate_with_report(tmp_path, status=status)

    result = evaluate(tmp_path)

    assert result["status"] == "ineligible"
    assert result["comparison_eligible"] is False
    assert result["round_status"] == status
    assert result["score"] is None
    assert "not 'completed'" in result["reason"]


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        (
            "formal_inputs_changed_during_round",
            True,
            "formal input",
        ),
        (
            "formal_inputs_changed_before_model",
            True,
            "before the first model turn",
        ),
    ],
)
def test_formal_input_change_makes_candidate_ineligible(
    tmp_path: Path,
    field: str,
    value: object,
    expected: str,
) -> None:
    kwargs = {
        (
            "changed_during"
            if field == "formal_inputs_changed_during_round"
            else "changed_before"
        ): value
    }
    _candidate_with_report(tmp_path, status="completed", **kwargs)

    result = evaluate(tmp_path)

    assert result["status"] == "ineligible"
    assert result["comparison_eligible"] is False
    assert expected in result["reason"]


def test_mismatched_formal_snapshots_are_ineligible(tmp_path: Path) -> None:
    _candidate_with_report(
        tmp_path,
        status="completed",
        before={"git_head": "a", "file_count": 1},
        after={"git_head": "b", "file_count": 1},
    )

    result = evaluate(tmp_path)

    assert result["status"] == "ineligible"
    assert result["comparison_eligible"] is False
    assert result["reason"] == "formal input snapshots differ"


def test_completed_round_without_stability_proof_is_ineligible(
    tmp_path: Path,
) -> None:
    _candidate_with_report(tmp_path, status="completed", changed_during=None)

    result = evaluate(tmp_path)

    assert result["status"] == "ineligible"
    assert result["comparison_eligible"] is False
    assert "not explicitly proven" in result["reason"]


def test_feedback_revision_retains_static_diagnostics_without_model_ranking(tmp_path: Path) -> None:
    _candidate_with_report(tmp_path, status="completed")
    report_path = tmp_path / "round-report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["revisions"] = [{"id": "runtime-repair", "commit_oid": "a" * 40}]
    _write_json(report_path, report)

    result = evaluate(tmp_path)

    assert result["scope"] == "static_source_heuristics"
    assert result["quality_verdict"] == "live_not_evaluated"
    assert result["score"] is not None
    assert result["comparison_eligible"] is False
    assert "repair evidence" in result["comparison_ineligibility_reason"]


def test_inconclusive_terminal_candidate_can_be_diagnosed_without_ranking(tmp_path: Path) -> None:
    _candidate_with_report(tmp_path, status="inconclusive", changed_during=True)
    path = tmp_path / "round-report.json"
    report = json.loads(path.read_text())
    report["candidate"]["commit_oid"] = "a" * 40
    report["final_job"] = {"state": "awaiting_review", "candidate_commit_oid": "a" * 40}
    _write_json(path, report)

    result = evaluate(tmp_path, diagnostic=True)

    assert result["status"] == "diagnostic"
    assert result["comparison_eligible"] is False
    assert result["findings"]
    assert result["score"] is not None
    assert json.loads(path.read_text())["status"] == "inconclusive"


@pytest.mark.parametrize(
    "timestamp_column",
    ["observed_at", "first_observed_at", "last_observed_at", "first_seen_at", "last_fetched_at"],
)
def test_observation_time_recognizes_first_and_last_crawl_timestamps(
    tmp_path: Path, timestamp_column: str,
) -> None:
    _candidate_with_report(tmp_path, status="completed")
    (tmp_path / "candidate" / "schema.py").write_text(
        f'''SCHEMA = """
CREATE TABLE works (
    work_id TEXT PRIMARY KEY,
    source_updated_at TIMESTAMPTZ,
    {timestamp_column} TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    successful_checks BIGINT NOT NULL DEFAULT 0
);
"""
''',
        encoding="utf-8",
    )

    result = evaluate(tmp_path)

    finding = next(item for item in result["findings"] if item["key"] == "observation_time")
    assert finding["status"] == "pass"
    assert finding["points"] == finding["maximum"] == 5
    assert finding["evidence"] == ["schema.py"]
    assert result["scope"] == "static_source_heuristics"
    assert result["quality_verdict"] == "live_not_evaluated"


def test_source_timestamp_and_success_counter_do_not_establish_observation_time(tmp_path: Path) -> None:
    _candidate_with_report(tmp_path, status="completed")
    (tmp_path / "candidate" / "schema.py").write_text(
        '''SCHEMA = """
CREATE TABLE works (
    work_id TEXT PRIMARY KEY,
    source_updated_at TIMESTAMPTZ DEFAULT clock_timestamp(),
    successful_checks BIGINT NOT NULL DEFAULT 0
);
"""
''',
        encoding="utf-8",
    )

    result = evaluate(tmp_path)

    finding = next(item for item in result["findings"] if item["key"] == "observation_time")
    assert finding["status"] == "fail"
    assert finding["evidence"] == []
    assert "observation_time" in result["critical_failures"]
