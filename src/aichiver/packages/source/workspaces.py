"""Claim-scoped writable directories used only while authoring a commit."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
from uuid import uuid4

from aichiver.infra.durable_fs import atomic_replace_bytes, remove_tree
from aichiver.packages.layout import PackageLayout


class CandidateWorkspaceStore:
    """Model workspaces; Git commits own every durable revision."""

    def __init__(self, layout: PackageLayout) -> None:
        self.layout = layout

    def prepare(self, *, job_id: int, claim_epoch: int, source: Path | None) -> Path:
        """Return this claim's workspace, continuing the latest earlier claim's edits."""

        workspace = self.layout.candidate_workspace(job_id, claim_epoch)
        if workspace.is_dir():
            return workspace
        source = self._latest_prior_workspace(job_id, claim_epoch) or source
        staging = workspace.with_name(f".work.{uuid4().hex}")
        staging.parent.mkdir(parents=True, exist_ok=True)
        if source is None:
            staging.mkdir()
        else:
            shutil.copytree(source, staging)
            for path in (*staging.rglob("*"), staging):
                path.chmod(path.stat().st_mode | 0o200)
        os.rename(staging, workspace)
        return workspace

    def _latest_prior_workspace(self, job_id: int, claim_epoch: int) -> Path | None:
        claims = self.layout.candidate(job_id) / "claims"
        epochs = [
            int(claim.name) for claim in claims.glob("*")
            if int(claim.name) < claim_epoch and (claim / "work").is_dir()
        ] if claims.is_dir() else []
        return claims / str(max(epochs)) / "work" if epochs else None

    def discard_job(self, job_id: int) -> bool:
        return remove_tree(self.layout.candidate(job_id))

    def discard_other_claims(self, job_id: int, *, keep_claim_epoch: int) -> list[int]:
        claims = self.layout.candidate(job_id) / "claims"
        removed = []
        for claim in claims.glob("*"):
            if int(claim.name) != keep_claim_epoch:
                remove_tree(claim)
                removed.append(int(claim.name))
        return sorted(removed)

    def job_ids(self) -> list[int]:
        return sorted(int(path.name) for path in self.layout.candidates.iterdir())

    def mark_recovery(self, job_id: int, *, claim_epoch: int, reason: str) -> None:
        """Retain a failed job's workspace for one explicit operator retry."""
        root = self.layout.candidate(job_id)
        root.mkdir(parents=True, exist_ok=True)
        atomic_replace_bytes(
            root / "recovery.json",
            json.dumps({"claim_epoch": claim_epoch, "reason": reason}).encode(),
            mode=0o600,
        )

    def recovery_available(self, job_id: int) -> bool:
        return (self.layout.candidate(job_id) / "recovery.json").is_file()


__all__ = ["CandidateWorkspaceStore"]
