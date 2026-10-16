from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore


class SourceStore:
    def __init__(self, root: Path) -> None:
        default = root / "project" / "scripts" / "site_packages" / "0"
        default.mkdir(parents=True)
        self.layout = PackageLayout(root / "state", default)
        self.layout.ensure_directories()
        self.workspaces = CandidateWorkspaceStore(self.layout)
        self.repository = PackageRepository(self.layout)
        self.repository.ensure()
        self.exports = CommitExportStore(self.layout, self.repository)

    def commit(self, job_id: int, claim_epoch: int, files: dict[str, bytes], *, base: str | None = None) -> str:
        work = self.workspaces.prepare(job_id=job_id, claim_epoch=claim_epoch, source=None)
        for name, content in files.items():
            work.joinpath(name).write_bytes(content)
        return self.repository.commit_candidate(job_id=job_id, claim_epoch=claim_epoch, base_commit=base)


@pytest.fixture
def store(tmp_path: Path) -> SourceStore:
    return SourceStore(tmp_path)
