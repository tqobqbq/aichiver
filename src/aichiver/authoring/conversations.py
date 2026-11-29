"""Read the authoring audit directly from migagent's durable FileRunStore."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from migagent import FileRunStore, RunMetrics, event_to_blocks, summarize_checkpoint

_SESSION_NAME = re.compile(r"job-(-?\d+)-(discovery|authoring|review)-[\w-]+\Z")


def _message_text(value: str) -> str:
    """Structured final answers remain inspectable in raw events, with readable prose."""
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        return value
    if isinstance(parsed, dict) and isinstance(parsed.get("reason"), str):
        return parsed["reason"]
    return value


def event_blocks(event: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Project aichiver host milestone events and normalized migagent events."""
    kind = event.get("event")
    if kind == "turn_completed":
        value = event.get("value")
        if isinstance(value, dict) and isinstance(value.get("reason"), str):
            return [{
                "kind": "status", "name": "turn_completed", "status": "completed",
                "visible": True, "text": value["reason"],
            }]
        return [{
            "kind": "status", "name": "turn_completed", "status": "completed",
            "visible": False, "text": "turn_completed",
        }]
    if kind == "turn_failed":
        detail = event.get("error") or event.get("message") or "turn_failed"
        return [{
            "kind": "status", "name": "turn_failed", "status": "failed",
            "visible": True, "text": str(detail),
        }]
    if kind == "turn_interrupted":
        return [{
            "kind": "status", "name": "turn_interrupted", "status": "failed",
            "visible": True, "text": "本轮执行已中断。",
        }]
    if kind == "candidate_submitted":
        return [{
            "kind": "status", "name": "candidate_submitted", "status": "completed",
            "visible": True, "text": "已提交候选改动，等待验证。",
        }]
    if kind == "validation_completed":
        return [{
            "kind": "status", "name": "validation_completed", "status": "completed",
            "visible": True, "text": "候选验证已完成，可在执行详情查看结果。",
        }]
    blocks = event_to_blocks(event)
    for block in blocks:
        if block.get("kind") == "message" and isinstance(block.get("text"), str):
            block["text"] = _message_text(block["text"])
    return blocks


def _usage_summary(metrics: RunMetrics | None) -> dict[str, Any]:
    if metrics is None:
        return {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
            "reasoning_output_tokens": 0,
            "tool_call_count": 0,
            "elapsed_seconds": 0.0,
            "usage_status": "unavailable",
        }
    return {
        "input_tokens": metrics.input_tokens,
        "cached_input_tokens": metrics.cached_input_tokens,
        "output_tokens": metrics.output_tokens,
        "reasoning_output_tokens": metrics.reasoning_output_tokens,
        "tool_call_count": metrics.tool_call_count,
        "elapsed_seconds": metrics.elapsed_seconds,
        "usage_status": metrics.usage_status,
    }


def _structured_reason(checkpoint: Mapping[str, Any]) -> str | None:
    result = checkpoint.get("result")
    if not isinstance(result, Mapping):
        return None
    structured = result.get("structured_output")
    if isinstance(structured, Mapping) and isinstance(structured.get("reason"), str):
        return structured["reason"]
    return None


class ConversationAudit:
    """Thin projection over migagent.FileRunStore scoped to a conversation's workflow IDs."""

    def __init__(self, root: Path | FileRunStore) -> None:
        if isinstance(root, FileRunStore):
            self.store = root
            self.root = root.run_root
        else:
            self.root = Path(root).resolve()
            self.store = FileRunStore(self.root, event_projector=event_blocks)

    def _require_session_id(self, session_id: str, job_ids: Iterable[int]) -> str:
        match = _SESSION_NAME.fullmatch(session_id)
        if match is None or int(match[1]) not in set(job_ids):
            raise LookupError("conversation session does not exist")
        if self.store.load_checkpoint(session_id) is None:
            raise LookupError("conversation session does not exist")
        return session_id

    def candidate_evidence(self, job_id: int, commit: str | None) -> dict[str, object]:
        """Only evidence bound to the exact reviewed revision may describe it."""
        result: dict[str, object] = {"submission": None, "validation": None}
        if commit is None:
            return result
        runs = self.store.list_runs(limit=200, prefix=f"job-{job_id}-authoring-")
        for checkpoint in runs:
            run_id = str(checkpoint.get("run_id") or "")
            if not run_id:
                continue
            if result["submission"] is None:
                sub_name = f"submission-{commit}.json"
                if sub_name in self.store.list_artifacts(run_id, sub_name):
                    record = self.store.read_json_artifact(run_id, sub_name)
                    if isinstance(record, dict) and record.get("candidate_commit_oid") == commit:
                        result["submission"] = record
            if result["validation"] is None:
                for val_name in reversed(self.store.list_artifacts(run_id, "validation-*.json")):
                    record = self.store.read_json_artifact(run_id, val_name)
                    if isinstance(record, dict) and record.get("candidate_commit_oid") == commit:
                        result["validation"] = record
                        break
            if result["submission"] is not None and result["validation"] is not None:
                break
        return result

    def sessions(self, job_ids: Iterable[int], *, details: bool = True) -> list[dict[str, object]]:
        result: list[dict[str, object]] = []
        wanted = sorted(set(job_ids))
        if not wanted:
            return result
        for job_id in wanted:
            for checkpoint in self.store.list_runs(limit=500, prefix=f"job-{job_id}-"):
                run_id = str(checkpoint.get("run_id") or "")
                match = _SESSION_NAME.fullmatch(run_id)
                if match is None or int(match[1]) != job_id:
                    continue
                req = checkpoint.get("request") or {}
                meta = req.get("metadata") if isinstance(req, Mapping) else {}
                meta = meta if isinstance(meta, Mapping) else {}
                summary = summarize_checkpoint(checkpoint)
                provider = summary.adapter or (
                    "human" if isinstance(checkpoint.get("human_request"), Mapping) else None
                )
                started = summary.started_at or ""
                updated = summary.updated_at or started
                session: dict[str, object] = {
                    "session_id": run_id,
                    "job_id": job_id,
                    "provider": provider,
                    "model": summary.model,
                    "started_at": started,
                    "updated_at": updated,
                    "reason": _structured_reason(checkpoint) or summary.reason,
                }
                result.append(session)
                if not details:
                    continue
                files = self.store.list_files(run_id)
                events_entry = next((item for item in files if item["name"] == "events.jsonl"), None)
                raw_state = summary.state or "idle"
                state = "completed" if raw_state == "succeeded" else raw_state
                session.update({
                    "llm_job_id": meta.get("llm_job_id"),
                    "phase": meta.get("phase") or match[2],
                    "scene": req.get("scene") or meta.get("scene") or match[2],
                    "state": state,
                    "event_bytes": int(events_entry["size"]) if events_entry else 0,
                    "files": files,
                    "usage": _usage_summary(summary.metrics),
                })
        return sorted(result, key=lambda item: (str(item["started_at"]), str(item["session_id"])))

    def events(self, session_id: str, job_ids: Iterable[int], *, offset: int, limit: int) -> dict[str, object]:
        run_id = self._require_session_id(session_id, job_ids)
        page = self.store.read_events(run_id, offset=offset, limit=limit)
        return {
            "items": page["items"],
            "offset": page["offset"],
            "next_offset": page["next_offset"],
            "has_more": page["has_more"],
            "active": page["active"],
        }

    def file(self, session_id: str, job_ids: Iterable[int], name: str, *, offset: int, limit: int) -> dict[str, object]:
        run_id = self._require_session_id(session_id, job_ids)
        try:
            return self.store.read_file(run_id, name, offset=offset, limit=limit)
        except FileNotFoundError as exc:
            raise LookupError("conversation audit file does not exist") from exc


__all__ = ["ConversationAudit", "event_blocks"]
