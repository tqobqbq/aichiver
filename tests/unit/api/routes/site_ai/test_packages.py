from __future__ import annotations

from pathlib import Path

from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.review.proposals import KnowledgeProposalStore
from aichiver.site_ai.console.errors import ConsoleInvalidRequest
from aichiver.site_ai.console.service import SiteAiConsoleService

from aichiver.site_ai.package.layout import PackageLayout

from aichiver.site_ai.source.repository import PackageRepository


@pytest.mark.parametrize(
    "relative_path",
    ["../secret", "/absolute", "nested\\secret", "./router.py"],
)
def test_package_browser_rejects_noncanonical_paths_before_snapshot(
    tmp_path: Path,
    relative_path: str,
) -> None:
    default = tmp_path / "default-package"
    default.mkdir()
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
    )
    repository = PackageRepository(layout)
    console = SiteAiConsoleService(
        knowledge_proposals=KnowledgeProposalStore(
            layout.knowledge_proposals,
            approved_root=tmp_path / "approved-knowledge",
        ),
        layout=layout,
        repository=repository,
    )
    db = SimpleNamespace(get=lambda *_args: object())

    with pytest.raises(
        ConsoleInvalidRequest,
        match="^package file path is invalid$",
    ):
        console.package_file(
            db,  # type: ignore[arg-type]
            package_id=0,
            relative_path=relative_path,
            offset=0,
            limit=64,
        )
