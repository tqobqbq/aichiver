"""Local archive reads and stopped-server database maintenance."""

from __future__ import annotations

from argparse import Namespace
import json
from pathlib import Path
import sys

from sqlalchemy.engine import Connection

from aichiver.api.inventory import route_inventory
from aichiver.cli.gate import build_productization_gate


def run_print_config(_args: Namespace) -> None:
    from aichiver.config import get_settings

    payload = get_settings().model_dump(mode="json")
    payload = {
        key: "[REDACTED]" if value is not None and key.endswith("database_url") else value
        for key, value in payload.items()
    }
    print(json.dumps(payload, indent=2))


def run_route_inventory(_args: Namespace) -> None:
    from aichiver.api.app import create_app

    print(route_inventory(create_app()), end="")


def run_productization_gate(_args: Namespace) -> None:
    gate_result = build_productization_gate()
    print(json.dumps(gate_result, indent=2, sort_keys=True))
    if gate_result.get("status") != "ready":
        raise SystemExit(1)


def require_reset_local_schema_confirmation(args: Namespace) -> None:
    if not args.i_understand_data_loss:
        print(json.dumps({
            "status": "error",
            "error_kind": "ConfirmationRequired",
            "message": "Pass --i-understand-data-loss to drop and recreate the configured schema.",
        }, indent=2, sort_keys=True))
        raise SystemExit(2)


def run_reset_local_schema(args: Namespace) -> None:
    from aichiver.db.reset import reset_schema
    from aichiver.db.session import get_default_engine

    with get_default_engine().connect() as connection:
        result: dict[str, object] = {"schema": reset_schema(connection)}
        if args.bootstrap:
            result["bootstrap"] = _bootstrap(connection)
    print(json.dumps(result, indent=2, sort_keys=True))


def _bootstrap(connection: Connection) -> dict[str, object]:
    """Create the schema on an empty database, then seed its required rows."""
    from sqlalchemy import inspect

    from aichiver.archive.artifacts.factory import build_artifact_storage
    from aichiver.db.bootstrap import bootstrap_database
    from aichiver.db.models import SiteAiPackage
    from aichiver.db.schema import create_schema
    from aichiver.db.session import SessionLocal

    if not inspect(connection).has_table(SiteAiPackage.__tablename__):
        create_schema(connection)
    connection.commit()
    with SessionLocal() as db:
        return bootstrap_database(db, storage=build_artifact_storage())


def run_bootstrap(_args: Namespace) -> None:
    from aichiver.db.session import get_default_engine

    with get_default_engine().connect() as connection:
        result = _bootstrap(connection)
    print(json.dumps(result, indent=2, sort_keys=True))


def run_maintain(_args: Namespace) -> None:
    """Reclaim the package store once; a failed pass is safe to rerun."""
    from aichiver.application.platform.maintenance import build_package_store_maintenance
    from aichiver.db.session import SessionLocal

    report = build_package_store_maintenance(SessionLocal).run()
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["failed"]:
        raise SystemExit(1)


def run_replay_capture(args: Namespace) -> None:
    from aichiver.archive.artifacts.factory import build_artifact_storage
    from aichiver.archive.replay import capture_lookup
    from aichiver.db.session import SessionLocal

    kind, capture_id = args.kind, args.capture_id
    with SessionLocal() as db:
        selection = capture_lookup.capture_selection(db, capture_kind=kind, capture_id=capture_id)
        if selection is None:
            raise LookupError(f"archive capture not found: {kind}:{capture_id}")
        if selection.capture.error_kind is not None:
            raise ValueError(f"archived capture failed: {selection.capture.error_kind}: {selection.capture.error_message}")
        payload = capture_lookup.read_decoded_selection_bytes(selection, storage=build_artifact_storage())
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(payload)
        print(f"# capture -> {output_path} ({len(payload)} bytes)")
    else:
        sys.stdout.buffer.write(payload)
