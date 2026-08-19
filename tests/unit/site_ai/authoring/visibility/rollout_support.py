from __future__ import annotations

import json
from pathlib import Path
def _write_rollout(codex_home: Path, session_id: str, payloads: list[object]) -> None:
    session_root = codex_home / "sessions/2026/07/25"
    session_root.mkdir(parents=True)
    rollout = session_root / f"rollout-2026-07-25T13-39-19-{session_id}.jsonl"
    rollout.write_text(
        "\n".join(
            json.dumps({"type": "response_item", "payload": payload})
            for payload in payloads
        ),
        encoding="utf-8",
    )


def _write_rollout_events(
    codex_home: Path,
    session_id: str,
    events: list[object],
) -> Path:
    session_root = codex_home / "sessions/2026/07/25"
    session_root.mkdir(parents=True)
    rollout = session_root / f"rollout-2026-07-25T13-39-19-{session_id}.jsonl"
    rollout.write_text(
        "\n".join(json.dumps(event) for event in events),
        encoding="utf-8",
    )
    return rollout


