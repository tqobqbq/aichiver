from __future__ import annotations

import pytest

from aichiver.site_ai.authoring.tools import error_projection

from aichiver.site_ai.authoring.tools.draft_files import DraftFileConflictError


@pytest.mark.parametrize(
    ("attribute", "invalid_value"),
    (("replacement_index", True), ("match_count", -1)),
)
def test_draft_patch_conflict_metadata_is_revalidated_before_model_output(
    attribute: str,
    invalid_value: object,
) -> None:
    failure = DraftFileConflictError(
        "fixed safe message",
        reason_code="replacement_cardinality_mismatch",
        path="module.py",
        replacement_index=0,
        match_count=2,
    )
    setattr(failure, attribute, invalid_value)

    result = error_projection.model_safe_exception_payload(failure)

    assert result["reason_code"] == "replacement_cardinality_mismatch"
    assert result["path"] == "module.py"
    for omitted in ("replacement_index", "match_count", "recovery"):
        assert omitted not in result
