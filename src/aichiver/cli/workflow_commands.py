"""Local archive reads and stopped-server database maintenance."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import sys

from sqlalchemy.orm import Session

SessionFactory = Callable[[], Session]


def run_bootstrap(*, session_factory: SessionFactory) -> None:
    from aichiver.archive.artifacts.factory import build_artifact_storage
    from aichiver.db.bootstrap import bootstrap_database

    with session_factory() as db:
        result = bootstrap_database(db, storage=build_artifact_storage())
    print(json.dumps(result, indent=2, sort_keys=True))


def run_maintain(*, session_factory: SessionFactory) -> None:
    """Reclaim the package store once; a failed pass is safe to rerun."""

    from aichiver.application.platform.maintenance import (
        build_package_store_maintenance,
    )

    report = build_package_store_maintenance(session_factory).run()
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["failed"]:
        raise SystemExit(1)


def run_replay_capture(args: object, *, session_factory: SessionFactory) -> None:
    from aichiver.archive.artifacts.factory import build_artifact_storage
    from aichiver.archive.replay import capture_lookup

    kind, capture_id = getattr(args, "kind"), getattr(args, "capture_id")
    with session_factory() as db:
        selection = capture_lookup.capture_selection(db, capture_kind=kind, capture_id=capture_id)
        if selection is None:
            raise LookupError(f"archive capture not found: {kind}:{capture_id}")
        if selection.capture.error_kind is not None:
            raise ValueError(f"archived capture failed: {selection.capture.error_kind}: {selection.capture.error_message}")
        payload = capture_lookup.read_decoded_selection_bytes(selection, storage=build_artifact_storage())
    rendered = payload.decode("utf-8", errors="replace")
    if getattr(args, "output"):
        output_path = Path(getattr(args, "output"))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered, encoding="utf-8")
        print(f"# capture -> {output_path} ({len(rendered.encode('utf-8'))} bytes)")
    else:
        sys.stdout.write(rendered)
