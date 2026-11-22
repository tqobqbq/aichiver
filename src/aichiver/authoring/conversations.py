"""Read the authoring audit in place, with stable byte positions for live readers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
import json
from pathlib import Path
import re

from aichiver.packages.console.payloads import _content_page

_SESSION_NAME = re.compile(r"job-(-?\d+)-(discovery|authoring|review)-[\w-]+\Z")
_AUDIT_FILE = re.compile(
    r"(?:session\.json|prompt-\d+-[\w-]+\.md|request-\d+-\d+\.json|"
    r"validation-\d+\.json|submission-[0-9a-f]+\.json)\Z"
)
_PAGE_BYTES = 1024 * 1024


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat()


def _text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def _message_text(value: str) -> str:
    """Structured final answers remain inspectable in raw events, with readable prose."""
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        return value
    if isinstance(parsed, dict) and isinstance(parsed.get("reason"), str):
        return parsed["reason"]
    return value


def _plan(items: object) -> str:
    if not isinstance(items, list):
        return _text(items)
    lines = []
    for item in items:
        if not isinstance(item, dict):
            lines.append(_text(item))
            continue
        complete = item.get("completed") is True or item.get("status") == "completed"
        marker = "✓" if complete else "→" if item.get("status") == "in_progress" else "○"
        lines.append(f"{marker} {item.get('text') or item.get('step') or item.get('content') or _text(item)}")
    return "\n".join(lines)


def _claude_message(role: str, text: str, identity: object, index: int) -> dict[str, object]:
    block = {"kind": "message", "role": role, "text": _message_text(text)}
    if isinstance(identity, str) and identity:
        block.update(message_id=identity, block_index=index)
        if block["text"] != text:
            block["source_text"] = text
    return block


def event_blocks(event: Mapping[str, object]) -> list[dict[str, object]]:
    """Project provider messages/tools without inventing events or dropping the raw record."""
    kind = event.get("type") or event.get("event") or event.get("method") or "event"
    item = event.get("item")
    if kind == "conversation_context_reset":
        reason = "模型已切换" if event.get("reason") == "provider_changed" else "原模型会话无法继续"
        model = " · ".join(str(event[key]) for key in ("adapter", "model") if event.get(key))
        target = f"（{model}）" if model else ""
        return [{"kind": "status", "name": kind, "text": f"{reason}{target}，已新开模型会话。本轮未继承旧上下文；旧聊天记录仍保留。"}]
    if kind == "llm_profile_started":
        model = " · ".join(str(event[key]) for key in ("adapter", "model") if event.get(key)) or "已配置模型"
        mode = "继续模型会话" if event.get("resumed") else "新开模型会话"
        return [{"kind": "status", "name": kind, "text": f"开始调用 {model}（{mode}）。"}]
    if kind == "llm_retry_scheduled":
        retry = event.get("retry")
        maximum = event.get("max_retries")
        attempt = f"第 {retry}" + (f" / {maximum}" if maximum is not None else "") + " 次重试" if retry is not None else "重试"
        delay = f"{event['delay_seconds']} 秒后" if event.get("delay_seconds") is not None else "稍后"
        reason = "调用超时" if event.get("timed_out") else f"调用失败（{event['failure_category']}）" if event.get("failure_category") else "调用失败"
        return [{"kind": "status", "name": kind, "text": f"{reason}，将在{delay}进行{attempt}。"}]
    if kind == "llm_profile_failed":
        reason = "调用超时" if event.get("timed_out") else "模型调用失败"
        category = f"：{event['failure_category']}" if event.get("failure_category") else ""
        return [{"kind": "status", "name": kind, "text": f"{reason}{category}。", "status": "failed"}]
    if kind == "turn/plan/updated":
        params = event.get("params", {})
        return [{"kind": "tool", "tool_id": "plan", "name": "计划", "input": _plan(params.get("plan", [])), "text": params.get("explanation")}]
    if str(kind).startswith("item.") and isinstance(item, dict):
        item_type = item.get("type", "")
        if item_type in {"todo_list", "plan"}:
            return [{"kind": "tool", "tool_id": item.get("id"), "name": "计划", "input": _plan(item.get("items", item.get("plan", [])))}]
        if item_type in {"agent_message", "agentMessage"}:
            text = str(item.get("text", ""))
            if not text and not item.get("id"):
                return []
            block = {"kind": "message", "role": "assistant", "text": _message_text(text)}
            if item.get("id"):
                block["message_id"] = item["id"]
            return [block]
        if item_type in {"reasoning", "reasoning_summary"}:
            value = item.get("text") or item.get("summary") or item.get("content") or ""
            return [{"kind": "reasoning", "text": _text(value)}]
        if item_type in {"command_execution", "commandExecution", "file_change", "fileChange", "web_search", "webSearch"} or "tool" in str(item_type).lower():
            completed = kind == "item.completed"
            status = item.get("status") or ("completed" if completed else "running")
            exit_code = item.get("exit_code", item.get("exitCode"))
            if exit_code not in {None, 0} or item.get("error") or item.get("success") is False:
                status = "failed"
            output = item.get("aggregated_output", item.get("aggregatedOutput", item.get("output", item.get("result", item.get("error")))))
            input_value = item.get("command", item.get("arguments", item.get("input", item.get("changes", item.get("query", item.get("action"))))))
            return [{
                "kind": "tool", "tool_id": item.get("id"),
                "name": item.get("tool") or item.get("name") or str(item_type),
                "input": input_value, "output": output, "status": status,
                "exit_code": exit_code,
                "elapsed_seconds": (item["durationMs"] / 1000 if isinstance(item.get("durationMs"), (int, float)) else None),
            }]
    if kind in {"assistant", "user"}:
        message = event.get("message")
        content = message.get("content", []) if isinstance(message, dict) else []
        identity = message.get("id") if isinstance(message, dict) else None
        if isinstance(content, str):
            return [_claude_message(kind, content, identity, 0)]
        blocks = []
        for index, block in enumerate(content):
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "text":
                blocks.append(_claude_message(kind, block.get("text", ""), identity, index))
            elif block_type == "thinking":
                blocks.append({"kind": "reasoning", "text": block.get("thinking", "")})
            elif block_type == "tool_use":
                inputs = block.get("input")
                if block.get("name") == "TodoWrite" and isinstance(inputs, dict):
                    inputs = _plan(inputs.get("todos", []))
                blocks.append({"kind": "tool", "tool_id": block.get("id"), "name": block.get("name"), "input": inputs, "status": "running"})
            elif block_type == "tool_result":
                blocks.append({"kind": "tool", "tool_id": block.get("tool_use_id"), "output": block.get("content"), "status": "failed" if block.get("is_error") else "completed"})
        return blocks
    if kind == "turn_completed":
        value = event.get("value")
        if isinstance(value, dict) and isinstance(value.get("reason"), str):
            return [{"kind": "status", "name": "turn_completed", "text": value["reason"], "status": "completed"}]
    if kind in {"error", "turn.failed", "turn_failed", "turn_interrupted"}:
        return [{"kind": "status", "name": str(kind), "text": _text(event.get("error") or event.get("message") or kind), "status": "failed"}]
    if kind == "result":
        # Claude's assistant events already contain its messages; keep the terminal
        # response as execution evidence instead of duplicating those messages.
        return [{"kind": "status", "name": "result", "text": str(event.get("subtype") or "result"), "status": "failed" if event.get("is_error") else "completed"}]
    return [{"kind": "status", "name": str(kind), "text": str(event.get("message") or kind)}]


class ConversationAudit:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def candidate_evidence(self, job_id: int, commit: str | None) -> dict[str, object]:
        """Only evidence bound to the exact reviewed revision may describe it."""
        result: dict[str, object] = {"submission": None, "validation": None}
        if commit is None:
            return result
        paths = sorted(self.root.glob(f"job-{job_id}-authoring-*/*.json"),
                       key=lambda path: path.stat().st_mtime_ns, reverse=True)
        for path in paths:
            kind = "validation" if re.fullmatch(r"validation-\d+\.json", path.name) else "submission" if path.name == f"submission-{commit}.json" else None
            if kind is None or result[kind] is not None or path.resolve().parent.parent != self.root:
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("candidate_commit_oid") == commit:
                result[kind] = record
        return result

    def session_path(self, session_id: str, job_ids: Iterable[int]) -> Path:
        match = _SESSION_NAME.fullmatch(session_id)
        if match is None or int(match[1]) not in set(job_ids):
            raise LookupError("conversation session does not exist")
        path = self.root / session_id
        if path.resolve().parent != self.root or not path.is_dir():
            raise LookupError("conversation session does not exist")
        return path

    def sessions(self, job_ids: Iterable[int], *, details: bool = True) -> list[dict[str, object]]:
        result = []
        wanted = set(job_ids)
        if not wanted:
            return result
        for root in self.root.glob("job-*"):
            match = _SESSION_NAME.fullmatch(root.name)
            if match is None or int(match[1]) not in wanted or root.resolve().parent != self.root:
                continue
            checkpoint = root / "session.json"
            if not checkpoint.is_file():
                continue
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            config = saved.get("config") or {}
            events = root / "events.jsonl"
            started = _iso(checkpoint.stat().st_mtime)
            if events.exists():
                with events.open("rb") as stream:
                    first = stream.readline()
                if first.endswith(b"\n"):
                    first_event = json.loads(first)
                    started = first_event.get("_audit", {}).get("received_at") or started
            updated = _iso(max(path.stat().st_mtime for path in (checkpoint, events) if path.exists()))
            session = {
                "session_id": root.name, "job_id": int(match[1]), "provider": config.get("adapter"),
                "model": config.get("model"), "started_at": started, "updated_at": updated,
                "reason": (saved.get("result") or {}).get("reason"),
            }
            result.append(session)
            if not details:
                continue
            turns = saved.get("turns", [])
            usage = {
                key: sum(turn.get(key, 0) for turn in turns)
                for key in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "tool_call_count", "elapsed_seconds")
            }
            usage["usage_status"] = (
                "complete" if turns and all(turn.get("usage_status") == "complete" for turn in turns)
                else "partial" if turns else "unavailable"
            )
            session.update({
                "llm_job_id": saved.get("llm_job_id"), "phase": match[2],
                "scene": saved.get("scene") or saved.get("phase") or match[2],
                "state": saved.get("state", "idle"),
                "event_bytes": events.stat().st_size if events.exists() else 0,
                "files": [{"name": path.name, "size": path.stat().st_size} for path in sorted(root.iterdir()) if path.is_file() and _AUDIT_FILE.fullmatch(path.name)],
                "usage": usage,
            })
        return sorted(result, key=lambda item: (item["started_at"], item["session_id"]))

    def events(self, session_id: str, job_ids: Iterable[int], *, offset: int, limit: int) -> dict[str, object]:
        root = self.session_path(session_id, job_ids)
        checkpoint = json.loads((root / "session.json").read_text(encoding="utf-8"))
        path = root / "events.jsonl"
        size = path.stat().st_size if path.exists() else 0
        if offset < 0 or offset > size or limit < 1:
            raise ValueError("invalid event page position")
        items = []
        position = offset
        more = False
        if size:
            with path.open("rb") as stream:
                if offset:
                    stream.seek(offset - 1)
                    if stream.read(1) != b"\n":
                        raise ValueError("event offset must start at a complete record")
                stream.seek(offset)
                while len(items) < limit and position - offset < _PAGE_BYTES:
                    start = stream.tell()
                    line = stream.readline()
                    if not line or not line.endswith(b"\n"):
                        break  # Never consume an in-flight trailing record.
                    position = stream.tell()
                    event = json.loads(line)
                    audit = event.get("_audit", {})
                    items.append({
                        "id": f"{session_id}:{start}", "offset": start, "next_offset": position,
                        "created_at": audit.get("received_at"), "turn": audit.get("turn", event.get("turn")),
                        "phase": audit.get("phase", event.get("phase")), "scene": audit.get("scene", event.get("scene")),
                        "type": event.get("type") or event.get("event") or event.get("method") or "event",
                        "blocks": self._blocks(root, event), "raw": event,
                    })
                if position < size:
                    stream.seek(position)
                    more = stream.readline().endswith(b"\n")
        return {"items": items, "offset": offset, "next_offset": position, "has_more": more, "active": checkpoint.get("state") == "running"}

    def _blocks(self, root: Path, event: Mapping[str, object]) -> list[dict[str, object]]:
        if event.get("event") != "llm_request_prepared":
            return event_blocks(event)
        name = str(event.get("request_file", ""))
        path = root / name
        if not re.fullmatch(r"request-\d+-\d+\.json", name) or not path.is_file() or path.resolve().parent != root:
            return [{"kind": "status", "name": "prompt_unavailable", "status": "failed", "text": "本次调用的输入文件不可用。"}]
        request = json.loads(path.read_text(encoding="utf-8"))
        prompt = request.get("prompt")
        if prompt is None:
            prompt_name = str(request["prompt_file"])
            prompt_path = root / prompt_name
            if not re.fullmatch(r"prompt-\d+-[\w-]+\.md", prompt_name) or prompt_path.resolve().parent != root:
                raise LookupError("conversation prompt does not exist")
            prompt = prompt_path.read_text(encoding="utf-8")
        return [{
            "kind": "prompt", "role": "user", "message_id": name,
            "text": prompt, "prompt_kind": request.get("prompt_kind", "full"),
            "attempt": request["attempt"], "resumed": bool(request.get("continuation")),
        }]

    def file(self, session_id: str, job_ids: Iterable[int], name: str, *, offset: int, limit: int) -> dict[str, object]:
        root = self.session_path(session_id, job_ids)
        if _AUDIT_FILE.fullmatch(name) is None:
            raise LookupError("conversation audit file does not exist")
        path = root / name
        if not path.is_file() or path.resolve().parent != root.resolve():
            raise LookupError("conversation audit file does not exist")
        total = path.stat().st_size
        if offset < 0 or offset > total:
            raise ValueError("offset exceeds the content length")
        with path.open("rb") as stream:
            stream.seek(offset)
            data = stream.read(limit + 1)
        return {"name": name, "total_bytes": total, **_content_page(data, offset=offset, limit=limit)}


__all__ = ["ConversationAudit", "event_blocks"]
