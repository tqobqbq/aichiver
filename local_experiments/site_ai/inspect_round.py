"""Read-only, bounded progress summaries of native CLI authoring events."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path


def inspect(root: Path, tail: int = 8) -> list[dict]:
    sessions = []
    for path in sorted(root.glob("*/events.jsonl")):
        events = []
        for line in path.read_text().splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # An active writer can leave the last line incomplete.
        activity = []
        counts = Counter()
        init = {}
        for event in events:
            if event.get("type") == "system" and event.get("subtype") == "init":
                init = {key: event.get(key) for key in ("model", "tools", "mcp_servers", "plugins", "skills")}
            message = event.get("message")
            content = message.get("content", []) if isinstance(message, dict) else []
            for block in content:
                if block.get("type") == "tool_use":
                    name = block.get("name")
                    counts[name] += 1
                    activity.append({"tool": name, "input": json.dumps(block.get("input"), ensure_ascii=False)[:1500]})
                elif block.get("type") == "text":
                    activity.append({"text": block.get("text", "")[:800]})
            item = event.get("item", {})
            if item.get("type") == "agent_message":
                activity.append({"text": item.get("text", "")[:1000]})
            if item.get("type") == "command_execution" and event.get("type") == "item.started":
                counts["command_execution"] += 1
                activity.append({"command": item.get("command", "")[:1500]})
            if event.get("type") == "result":
                activity.append({key: event.get(key) for key in ("subtype", "is_error", "result", "structured_output", "total_cost_usd", "usage")})
            if event.get("type") in {"error", "turn.failed"}:
                activity.append(event)
        state_path = path.with_name("session.json")
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        sessions.append({
            "session": path.parent.name, "state": state.get("state"),
            "phase": state.get("phase"), "turns": state.get("turns"),
            "event_bytes": path.stat().st_size, "event_count": len(events),
            "init": init, "tools": dict(counts), "recent": activity[-tail:],
        })
    return sessions


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--tail", type=int, default=8)
    args = parser.parse_args()
    print(json.dumps(inspect(args.root, args.tail), ensure_ascii=False, indent=2))
