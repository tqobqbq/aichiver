"""Per-run on-disk workspace + realpath-guarded draft folders for the agent.

Layout (``WEBARCHIVER_SITE_AI_RUN_ROOT``, default ``.artifacts/site-ai/runs``)::

    runs/<run_id>/
      input/     evidence.json  prompt.md  control_schema.json
      sessions/  <provider>.json          # persisted CLI session ids, for resume
      drafts/<folder_key>/                # the ONLY writable area granted to the agent
      output/    final.json  events.jsonl
      audit/     leases.jsonl

The draft folder is the agent's single writable mount; everything else (the repo)
is read-only. All draft writes go through :meth:`AgentRun.create_draft`, which
``realpath``-guards against symlink escape so a draft can never resolve outside the
run's ``drafts`` directory.
"""

from __future__ import annotations

import json
import shutil
from contextlib import suppress
from pathlib import Path

_SUBDIRS = ("input", "sessions", "drafts", "output", "audit")


class AgentRunError(RuntimeError):
    pass


class AgentRun:
    def __init__(self, run_root: str | Path, run_id: str) -> None:
        if "/" in run_id or run_id in {"", ".", ".."}:
            raise AgentRunError(f"unsafe run_id: {run_id!r}")
        self.run_id = run_id
        self.root = (Path(run_root) / run_id).resolve(strict=False)

    def ensure_dirs(self) -> "AgentRun":
        for name in _SUBDIRS:
            (self.root / name).mkdir(parents=True, exist_ok=True)
        return self

    # -- input / output / sessions -------------------------------------------------
    def write_input(self, name: str, content: str) -> Path:
        return self._write(self.root / "input" / name, content)

    def write_output(self, name: str, content: str) -> Path:
        return self._write(self.root / "output" / name, content)

    def read_output(self, name: str) -> str | None:
        path = self.root / "output" / name
        return path.read_text(encoding="utf-8") if path.exists() else None

    def save_session(self, provider: str, session_id: str) -> Path:
        return self._write(
            self.root / "sessions" / f"{_safe_segment(provider)}.json",
            json.dumps({"provider": provider, "session_id": session_id}, ensure_ascii=False),
        )

    def load_session(self, provider: str) -> str | None:
        path = self.root / "sessions" / f"{_safe_segment(provider)}.json"
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        session_id = data.get("session_id") if isinstance(data, dict) else None
        return session_id if isinstance(session_id, str) and session_id else None

    def append_audit(self, event: dict[str, object]) -> None:
        path = self.root / "audit" / "leases.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    def latest_lease_event(self) -> dict[str, object] | None:
        path = self.root / "audit" / "leases.jsonl"
        if not path.exists():
            return None
        latest: dict[str, object] | None = None
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                latest = event
        return latest

    # -- cross-run folder locks ----------------------------------------------------
    def acquire_folder_lock(self, folder_key: str, *, lease_id: str) -> Path:
        lock_dir = self.root.parent / ".locks" / _safe_segment(folder_key)
        payload = {"run_id": self.run_id, "lease_id": lease_id, "folder_key": folder_key}
        try:
            lock_dir.mkdir(parents=True)
        except FileExistsError as exc:
            owner_path = lock_dir / "owner.json"
            owner = owner_path.read_text(encoding="utf-8") if owner_path.exists() else "unknown"
            raise AgentRunError(f"folder lease is already locked: {folder_key} owner={owner}") from exc
        self._write(lock_dir / "owner.json", json.dumps(payload, ensure_ascii=False))
        return lock_dir

    def release_folder_lock(self, folder_key: str, *, lease_id: str) -> bool:
        lock_dir = self.root.parent / ".locks" / _safe_segment(folder_key)
        owner_path = lock_dir / "owner.json"
        if not owner_path.exists():
            return False
        try:
            owner = json.loads(owner_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return False
        if owner.get("run_id") != self.run_id or owner.get("lease_id") != lease_id:
            return False
        with suppress(FileNotFoundError):
            owner_path.unlink()
        with suppress(OSError):
            lock_dir.rmdir()
        return True

    # -- draft folders -------------------------------------------------------------
    def draft_root(self, folder_key: str) -> Path:
        drafts = (self.root / "drafts").resolve(strict=False)
        candidate = (drafts / _safe_segment(folder_key)).resolve(strict=False)
        if drafts not in candidate.parents and candidate != drafts:
            raise AgentRunError(f"draft path escapes run drafts dir: {candidate}")
        return candidate

    def create_draft(self, folder_key: str, *, source_dir: str | Path | None = None) -> Path:
        draft = self.draft_root(folder_key)
        if draft.exists():
            raise AgentRunError(f"draft already exists: {folder_key}")
        if source_dir is None:
            draft.mkdir(parents=True, exist_ok=True)
            return draft
        source = Path(source_dir).resolve(strict=False)
        if not source.is_dir():
            raise AgentRunError(f"draft source is not a directory: {source}")
        shutil.copytree(source, draft, symlinks=False)
        return draft

    def discard_draft(self, folder_key: str) -> bool:
        draft = self.draft_root(folder_key)
        if not draft.exists():
            return False
        shutil.rmtree(draft)
        return True

    def draft_size_bytes(self, folder_key: str) -> int:
        draft = self.draft_root(folder_key)
        if not draft.exists():
            return 0
        total = 0
        for path in draft.rglob("*"):
            if path.is_file():
                total += path.stat().st_size
        return total

    def assert_draft_within_limit(self, folder_key: str, max_bytes: int | None) -> None:
        if max_bytes is None:
            return
        size = self.draft_size_bytes(folder_key)
        if size > max_bytes:
            raise AgentRunError(f"draft {folder_key} exceeds size limit: {size}>{max_bytes}")

    def _write(self, path: Path, content: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path


def _safe_segment(value: str) -> str:
    cleaned = str(value).strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
        raise AgentRunError(f"unsafe path segment: {value!r}")
    return cleaned
