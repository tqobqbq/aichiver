"""Host-only audit and resumable-session storage for one authoring run.

Layout (``Settings.site_ai_authoring_run_root``)::

    runs/<run_id>/
      input/     evidence.json  prompt.md  control_schema.json
      sessions/  <provider>.json          # persisted CLI session ids, for resume
      output/    final.json  events.jsonl
      audit/     leases.jsonl

The workflow-owned candidate workspace is intentionally outside this object.
"""

from __future__ import annotations

import json
from pathlib import Path

from aichiver.site_ai.package.path_safety import (
    PathSafetyError,
    require_outside,
)

_SUBDIRS = ("input", "sessions", "output", "audit")


class AgentRunError(PathSafetyError):
    pass


class AgentRun:
    def __init__(self, run_root: str | Path, run_id: str, *, repo_root: str | Path | None = None) -> None:
        if "/" in run_id or run_id in {"", ".", ".."}:
            raise AgentRunError(f"unsafe run_id: {run_id!r}")
        self.run_id = run_id
        self.root = (Path(run_root) / run_id).resolve(strict=False)
        if repo_root is not None:
            try:
                require_outside(self.root, repo_root, label="site-ai run root")
            except PathSafetyError as exc:
                raise AgentRunError(str(exc)) from exc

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

    def discard_session(self, provider: str) -> None:
        (self.root / "sessions" / f"{_safe_segment(provider)}.json").unlink(
            missing_ok=True
        )

    def append_supervisor_event(self, event: dict[str, object]) -> None:
        self._append_jsonl("supervisor_events.jsonl", event)

    def supervisor_turn_count(self) -> int:
        return self.supervisor_event_count("turn")

    def supervisor_event_count(self, event_name: str) -> int:
        path = self.root / "audit" / "supervisor_events.jsonl"
        if not path.exists():
            return 0
        count = 0
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("event") == event_name:
                count += 1
        return count

    def _append_jsonl(self, name: str, event: dict[str, object]) -> None:
        path = self.root / "audit" / _safe_segment(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    def _write(self, path: Path, content: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path


def _safe_segment(value: str) -> str:
    cleaned = str(value).strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
        raise AgentRunError(f"unsafe path segment: {value!r}")
    return cleaned
