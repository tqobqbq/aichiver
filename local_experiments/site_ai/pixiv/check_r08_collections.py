"""Small rollback-only collection probes of the unmodified r08 package."""

from __future__ import annotations

from datetime import timedelta
import importlib
import json
import os
from types import ModuleType
import sys
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.helpers.sdk_host import sdk_call
from site_package_sdk import ProcessUrlRequest
from local_experiments.site_ai.pixiv.run_round import DEFAULT_EXTERNAL_ROOT, ROUNDS_ROOT

ROUND = "sonnet55-xhigh-20261012-r08"
ROOT = ROUNDS_ROOT / ROUND


def main() -> None:
    sys.dont_write_bytecode = True
    config = json.loads((DEFAULT_EXTERNAL_ROOT / ROUND / "round-config.json").read_text())
    os.environ.update(config["environment"])
    package = ModuleType("r08_evaluated")
    package.__path__ = [str(ROOT / "candidate")]
    sys.modules[package.__name__] = package
    modules = {name: importlib.import_module(f"r08_evaluated.{name}")
               for name in ("crawl", "pxapi", "trialdata", "entities", "vstore", "site")}
    crawl, pxapi, fixtures, entities, vstore, site = (modules[n] for n in modules)
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    report = {}
    with Session(engine) as session:
        def execute(sql, parameters=None):
            result = session.execute(text(sql), parameters or {})
            return {"rows": [dict(r) for r in result.mappings()] if result.returns_rows else [], "rowcount": result.rowcount}

        functions = {"db.execute": execute,
                     "db.scalar": lambda sql, parameters=None: session.scalar(text(sql), parameters or {}),
                     "db.scalars": lambda sql, parameters=None: list(session.scalars(text(sql), parameters or {}))}
        fake = fixtures.FakePixiv()
        sid = fixtures.ID0 + 777
        info = fixtures.novel_series_body(sid)
        info["cover"] = {"urls": {}}
        info["total"] = 31
        fake.novel_series[sid] = (info, [fixtures.series_content(fixtures.ID0 + i, i, sid) for i in range(1, 32)])
        request = ProcessUrlRequest(url=f"https://www.pixiv.net/novel/series/{sid}", url_id=1,
                                    apex_domain_id=-2147483648, apex_hostname="pixiv.net")
        fault = {"second_page_404": False}

        def get(url, **kwargs):
            query = parse_qs(urlsplit(url).query)
            if fault["second_page_404"] and query.get("last_order") == ["30"]:
                return fake._response(url, 404, b'{"error":true,"body":null}', "application/json")
            return fake.get(url, **kwargs)

        def read():
            row = vstore.current_version(entities.SERIES_V, {"kind": "novel", "series_id": sid})
            return {"ver": row["ver"], "members": len(vstore.manifest_items(row["members_manifest"]))}

        def stale():
            execute("UPDATE px_series SET detail_at=:old WHERE kind='novel' AND series_id=:id",
                    {"old": vstore.utcnow() - timedelta(days=60), "id": sid})

        with sdk_call(functions), pxapi.override(get=get, submit_many=lambda _items: None, stage_fetch=lambda _response: None):
            report["baseline_outcome"] = site.SITE.process_url(request).outcome
            report["baseline"] = read()
            savepoint = session.begin_nested()
            stale()
            fault["second_page_404"] = True
            result = site.SITE.process_url(request)
            report["later_page_unavailable"] = {"outcome": result.outcome, "after": read()}
            savepoint.rollback()
            fault["second_page_404"] = False

            # Two short interrupted calls should not both restart at the first page.
            savepoint = session.begin_nested()
            stale()
            report["interrupted_calls"] = []
            for _ in range(2):
                fake.calls.clear()
                fake.rate_limit_after = 2
                result = site.SITE.process_url(request)
                report["interrupted_calls"].append({"outcome": result.outcome, "reason": result.reason_code,
                                                   "requests": list(fake.calls), "after": read()})
            savepoint.rollback()
        session.rollback()
    engine.dispose()
    (ROOT / "collection-state-probe.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
