"""Small views must preserve the evidence behind the displayed summaries."""
import json

import pytest

from aichiver.authoring.inspection import _changes
from scripts import site_ai_authoring_evidence_tool as tool


def test_source_outline_symbol_and_release_diff(tmp_path, monkeypatch, capsys):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    release = tmp_path / "release"
    release.mkdir()
    monkeypatch.setenv("AICHIVER_CANDIDATE_ROOT", str(candidate))
    monkeypatch.delenv("AICHIVER_RELEASE_ROOT", raising=False)

    def source(*args, expected=0):
        assert tool.main(["source", "read.py", *args]) == expected
        return json.loads(capsys.readouterr().out)

    code = "class Reader:\n    @staticmethod\n    async def read():\n        return 2\n"
    path = candidate / "read.py"
    path.write_text(code)
    assert source()["lines"] == ["1-4 Reader", "2-4 Reader.read"]
    page = source("--symbol", "Reader.read", "--limit", "2")
    assert page["total_lines"] == 3 and page["lines"][0] == "2     @staticmethod"
    assert source("--lines", "--start", "4")["lines"] == ["4         return 2"]
    assert "no published source" in source("--diff", expected=1)["message"]
    monkeypatch.setenv("AICHIVER_RELEASE_ROOT", str(release))
    assert "+class Reader:" in source("--diff")["lines"]
    (release / "read.py").write_text(code.replace("return 2", "return 1"))
    assert source("--diff")["lines"][-2:] == ["-        return 1", "+        return 2"]
    path.unlink()
    assert "-class Reader:" in source("--diff")["lines"]
    (release / "read.py").unlink()
    assert source("--diff", expected=1)["error_type"] == "FileNotFoundError"


def test_changes_compares_full_values_within_each_entity():
    text = "a" * 300
    stats = _changes(["entity", "observed_at", "version", "title", "body"], [
        (1, 1, "A", None, text), (2, 1, "A", "other", "different"),
        (1, 2, "A", None, text), (1, 3, "B", None, text + "b"),
        (2, 3, "B", "other", "different"), (1, 4, "A", "changed", text),
    ])
    # Unchanged compares selected fields, even if the package issued a new version.
    assert (stats["observations"], stats["entities"], stats["pairs"], stats["unchanged"]) == (6, 2, 4, 2)
    assert stats["fields"] == {"title": {"changed": 1, "only": 0}, "body": {"changed": 2, "only": 1}}
    assert stats["versions"] == {
        "distinct_per_entity_total": 4, "transitions": 3, "returns_to_prior": 1, "changed_with_equal_fields": 1,
    }
    assert stats["examples"][1]["changed"] == []
    assert stats["examples"][-1]["versions"] == ["B", "A"]
    assert stats["examples"][-1]["sample"]["title"] == [None, "changed"]


def test_without_repeated_observations_no_stability_inference():
    columns = ["entity", "observed_at", "value"]
    rows = [(1, 1, "one"), (2, 1, "one")]
    for sample in ([], rows):
        stats = _changes(columns, sample)
        assert stats["insufficient_history"] and stats["pairs"] == 0 and "fields" not in stats
    stats = _changes(columns, [*rows, (1, 2, "one")])
    assert stats["unchanged"] == 1 and "versions" not in stats


@pytest.mark.parametrize("row", [(1, 1, 3, 5), (1, 0, 3, 5), (None, 2, 3, 5), (1, None, 3, 5), (1, 2, None, 5)])
def test_changes_rejects_ambiguous_pairs(row):
    with pytest.raises(ValueError):
        _changes(["entity", "observed_at", "version", "value"], [(1, 1, 2, 5), row])
