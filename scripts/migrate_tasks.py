"""Convert authoring checkpoints and retained page labels on a stopped host."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from aichiver.db.enums import STOPPED_LLM_STATES, LlmState
from aichiver.db.models import AuthoringWorkflow as Row
from migagent import SQLiteStore, WorkflowRun


def convert(db: Session, runs: Path, label_store: SQLiteStore, *, cwd: Path) -> dict[str, int]:
    counts = {"authoring": 0, "labels": 0}
    executions = defaultdict(list)
    if not runs.is_dir():
        raise FileNotFoundError(runs)
    with label_store.ownership(), label_store.transaction():
        for path in sorted(runs.glob("*/checkpoint.json")):
            saved = json.loads(path.read_bytes())
            identity, request = saved["run_id"], saved["request"]
            meta = request.get("metadata") or {}
            if identity != path.parent.name:
                raise ValueError(f"checkpoint identity mismatch: {path}")
            if meta.get("job_id") is not None and identity.startswith("job-"):
                executions[int(meta["job_id"])].append((saved.get("started_at") or "", identity, saved.get("updated_at") or ""))
            if not identity.startswith("label-") or meta.get("kind") != "page_label":
                continue
            try:
                label_store.get(identity)
            except KeyError:
                pass
            else:
                continue
            result = saved.get("result") or {}
            state = result.get("status", "failed")
            error = (result.get("error") or {}).get("message")
            if not result:
                error = "Label execution interrupted before a result was saved"
            label_store.create(WorkflowRun(
                id=identity, workflow="aichiver.label", replayable=False,
                state="cancelled" if state == "failed" else state, cwd=request["cwd"], inputs=request, context=request,
                current_step="run" if state == "failed" else None, run_ids=[identity], output=result, error=error,
                created_at=saved.get("started_at") or "", updated_at=saved.get("updated_at") or "",
            ))
            counts["labels"] += 1

        columns = (Row.id, Row.conversation_id, Row.state, Row.workflow_checkpoint, Row.resolution, Row.runtime_error)
        for identity, conversation, state, document, resolution, error in db.execute(select(*columns)):
            if document is not None and "inputs" in document:
                continue
            if document is None and state not in STOPPED_LLM_STATES:
                # The authoring coordinator initializes new jobs as part of normal admission.
                continue
            known = sorted(executions.get(identity, []))
            inputs = {"job_id": identity, "conversation_id": conversation}
            data = dict(document or {})
            data.update(id=f"job-{identity}", inputs=inputs,
                        run_ids=list(dict.fromkeys([*data.get("run_ids", []), *(item[1] for item in known)])))
            if document is None:
                data.update(workflow="aichiver.authoring", state=state.value, cwd=str(cwd), context=inputs,
                            current_step=None, reason=resolution or "", error=(error or resolution) if state == LlmState.FAILED else None,
                            created_at=known[0][0] if known else "", updated_at=max((item[2] for item in known), default=""))
            elif state in STOPPED_LLM_STATES and data["state"] != state.value:
                data.update(state=state.value, pending_run_id=None, next_run_at=None, waiting_upstream=None,
                            wait_deadline=None, reason=resolution or data.get("reason", ""))
            task = WorkflowRun.from_stored(data)
            # Some retained steps contain provider-specific fields in their history.
            updated = task.model_dump(mode="json", exclude={"id"})
            if document is not None:
                updated.update(data)
                updated.pop("id", None)
            db.execute(update(Row).where(Row.id == identity).values(workflow_checkpoint=updated))
            counts["authoring"] += 1
    return counts


if __name__ == "__main__":
    from aichiver.config import get_settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path)
    parser.add_argument("cwd", type=Path)
    args = parser.parse_args()
    with Session(create_engine(get_settings().database_url)) as session, session.begin():
        print(convert(session, args.runs, SQLiteStore(args.runs / "label-tasks.sqlite3"), cwd=args.cwd))
