from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.site_ai.source.contracts import (
    RuntimeSnapshot,
    require_source_revision,
)


@pytest.mark.parametrize(
    "revision",
    ("application-deployment", "0" * 40, "a" * 64),
)
def test_source_revision_is_opaque_normalized_text(revision: str) -> None:
    assert require_source_revision(revision) == revision


@pytest.mark.parametrize(
    "revision",
    (None, "", " leading", "trailing ", "nul\x00revision", "a" * 129, 7, True),
)
def test_source_revision_rejects_non_normalized_values(revision: object) -> None:
    with pytest.raises(ValueError, match="source revision must be normalized text"):
        require_source_revision(revision)


def test_runtime_snapshot_requires_an_absolute_source() -> None:
    with pytest.raises(ValueError, match="runtime source must be an absolute path"):
        RuntimeSnapshot(package_id=1, source=Path("relative"), revision="revision")
