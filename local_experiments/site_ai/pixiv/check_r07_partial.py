"""Rollback-only probes of partial observations using r07's unmodified storage code."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
import importlib
import json
import os
import sys
from types import ModuleType
from unittest.mock import patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from local_experiments.site_ai.pixiv.probe_r07 import DEFAULT_EXTERNAL_ROOT, ROOT, ROUND


def main() -> None:
    config = json.loads((DEFAULT_EXTERNAL_ROOT / ROUND / "round-config.json").read_text())
    os.environ.update(config["environment"])
    package = ModuleType("r07_evaluated")
    package.__path__ = [str(ROOT / "candidate")]
    sys.modules[package.__name__] = package
    handlers = importlib.import_module("r07_evaluated.handlers")
    store = importlib.import_module("r07_evaluated.store")
    gateway = importlib.import_module("r07_evaluated.gateway")
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    outcomes = []

    for family in ("illustrations", "manga"):
        original = json.loads((ROOT / f"live-source-{family}.json").read_text())
        partial = deepcopy(original)
        if family == "illustrations":
            partial["urls"] = {}
        else:
            partial["urls"]["original"] += "?updated=1"

        class PartialGateway:
            def json(self, url):
                if "/pages?" in url:
                    raise gateway.Unavailable("restricted", 403)
                return partial

        with Session(engine) as session:
            class ActualDatabase:
                def execute(self, sql, params=None):
                    result = session.execute(text(sql), params or {})
                    return {"rows": list(result.mappings()) if result.returns_rows else [], "rowcount": result.rowcount}

            def current():
                return dict(session.execute(text("SELECT current_rev,state FROM px_artwork WHERE illust_id=:id"),
                            {"id": int(original["id"])}).mappings().one()) | dict(session.execute(text(
                            "SELECT manifest_id FROM px_artwork_current WHERE illust_id=:id"),
                            {"id": int(original["id"])}).mappings().one())

            before = current()
            with patch.object(store, "db", ActualDatabase()):
                outcome = handlers.artwork(
                    handlers.Context(PartialGateway(), datetime.now(UTC)),
                    handlers.targets.Target("artwork", int(original["id"])),
                )
            after = current()
            outcomes.append({"family": family, "case": "missing_media_locator" if family == "illustrations" else "page_list_unavailable",
                             "before": before, "after": after, "outcome": type(outcome).__name__,
                             "preserves_complete_current_record": after == before})
            session.rollback()
    engine.dispose()
    (ROOT / "partial-observation-probe.json").write_text(json.dumps(outcomes, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(outcomes, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
