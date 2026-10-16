from __future__ import annotations

import json

from aichiver.api.inventory import route_inventory
from aichiver.cli.gate import build_productization_gate
from aichiver.cli.output import _public_settings_payload
from aichiver.db.schema_status import reset_schema
from aichiver.db.session import SessionLocal
from aichiver.infra.database_maintenance import migration_bootstrap_lock


def run_print_config(settings: object) -> None:
    print(json.dumps(_public_settings_payload(settings), indent=2))


def run_route_inventory() -> None:
    from aichiver.api.app import create_app

    print(route_inventory(create_app()), end="")


def run_productization_gate() -> None:
    gate_result = build_productization_gate()
    print(json.dumps(gate_result, indent=2, sort_keys=True))
    if gate_result.get("status") != "ready":
        raise SystemExit(1)


def require_reset_local_schema_confirmation(args: object) -> None:
    if not getattr(args, "i_understand_data_loss"):
        print(
            json.dumps(
                {
                    "status": "error",
                    "error_kind": "ConfirmationRequired",
                    "message": "Pass --i-understand-data-loss to drop and recreate the configured schema.",
                },
                indent=2,
                sort_keys=True,
            )
        )
        raise SystemExit(2)


def run_reset_local_schema(args: object) -> None:
    from aichiver.archive.artifacts.factory import build_artifact_storage
    from aichiver.db.bootstrap import bootstrap_database

    with SessionLocal() as db, db.get_bind().connect() as connection:
        result: dict[str, object] = {"schema": reset_schema(connection)}
        if getattr(args, "bootstrap"):
            with migration_bootstrap_lock(connection), SessionLocal() as bootstrap_db:
                result["bootstrap"] = bootstrap_database(bootstrap_db, storage=build_artifact_storage())
    print(json.dumps(result, indent=2, sort_keys=True))
