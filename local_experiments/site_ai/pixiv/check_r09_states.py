"""Rollback-only independent state probes of the unmodified r09 package."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
import importlib
import json
import os
from types import ModuleType
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlRequest, RateLimitDeferred
from tests.helpers.sdk_host import sdk_call
from local_experiments.site_ai.pixiv.run_round import DEFAULT_EXTERNAL_ROOT, ROUNDS_ROOT


ROUND = "sol61-xhigh-20261012-r09"
ROOT = ROUNDS_ROOT / ROUND


def main() -> None:
    sys.dont_write_bytecode = True
    config = json.loads((DEFAULT_EXTERNAL_ROOT / ROUND / "round-config.json").read_text())
    os.environ.update(config["environment"])
    package = ModuleType("r09_evaluated")
    package.__path__ = [str(ROOT / "candidate")]
    sys.modules[package.__name__] = package
    crawler, store, site, periodic = (
        importlib.import_module(f"{package.__name__}.{name}")
        for name in ("crawler", "store", "site", "periodic")
    )
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    report = {}
    identity = "970000000070"
    detail = {"id": identity, "title": "Collection A", "userId": "970000000099"}
    responses = {
        f"/ajax/series/{identity}?p={page}": {
            "illustSeries": [detail],
            "page": {"seriesId": identity, "total": 3,
                     "series": [{"workId": f"97000000000{page}", "order": page}]},
        }
        for page in (1, 2, 3)
    }

    class Client:
        def __init__(self):
            self.blocked = None
            self.calls = []

        def api(self, path):
            self.calls.append(path)
            if path == self.blocked:
                raise crawler.NotAvailable("http_404", 15, "unavailable")
            return deepcopy(responses[path])

        def submit_many(self, candidates):
            pass

    with Session(engine) as session:
        def execute(sql, parameters=None):
            result = session.execute(text(sql), parameters or {})
            return {"rows": [dict(row) for row in result.mappings()] if result.returns_rows else [],
                    "rowcount": result.rowcount}

        def limited(*args, **kwargs):
            raise RateLimitDeferred("pixiv.net", 37.2, 1)

        functions = {
            "db.execute": execute,
            "db.scalar": lambda sql, parameters=None: session.scalar(text(sql), parameters or {}),
            "db.scalars": lambda sql, parameters=None: list(session.scalars(text(sql), parameters or {})),
            "http.get": limited,
            "urls.submit_many": lambda candidates: None,
        }
        with sdk_call(functions):
            client = Client()

            def snapshot():
                row = store.rows("SELECT * FROM pixiv_archive.entity WHERE kind='artwork_series' AND source_id=:id",
                                 {"id": identity})[0]
                current = store.read_entity("artwork_series", identity, load_media=False)
                progress = store.rows("SELECT next_page FROM pixiv_archive.collection_progress "
                                      "WHERE kind='artwork_series' AND source_id=:id", {"id": identity})
                return {"current_version": row["current_version"], "completeness": row["completeness"],
                        "members": len(current["version"]["members"]) if current["version"] else 0,
                        "next_page": progress[0]["next_page"] if progress else None}

            def call():
                client.calls.clear()
                result = crawler.process_entity("artwork_series", identity, client)
                return {"result": asdict(result), "requests": list(client.calls), "after": snapshot()}

            report["separate_short_calls"] = [call() for _ in range(3)]
            baseline = snapshot()
            report["baseline"] = baseline
            report["refresh_first_page"] = call()
            client.blocked = f"/ajax/series/{identity}?p=2"
            report["later_page_unavailable"] = call()
            client.blocked = None
            report["recovered_calls"] = [call() for _ in range(2)]
            detail["title"] = "Collection B"
            report["metadata_edit"] = [call() for _ in range(3)]
            detail["title"] = "Collection A"
            report["metadata_reversion"] = [call() for _ in range(3)]
            report["metadata_reversion"][2]["reuses_original_version"] = snapshot()["current_version"] == baseline["current_version"]
            report["version_count"] = session.scalar(text(
                "SELECT count(*) FROM pixiv_archive.entity_version WHERE kind='artwork_series' AND source_id=:id"
            ), {"id": identity})

            report["sdk_rate_limit"] = {}
            for label, run in {
                "entity_router": lambda: site.SITE.process_url(ProcessUrlRequest(
                    url="https://www.pixiv.net/artworks/970000000001", url_id=1,
                    apex_domain_id=-2147483648, apex_hostname="pixiv.net")),
                "search_router": lambda: site.SITE.process_url(ProcessUrlRequest(
                    url="https://www.pixiv.net/tags/test/novels", url_id=1,
                    apex_domain_id=-2147483648, apex_hostname="pixiv.net")),
                "periodic": lambda: periodic.refresh(apex_id=-2147483648),
            }.items():
                savepoint = session.begin_nested()
                try:
                    report["sdk_rate_limit"][label] = {"result": asdict(run())}
                except Exception as exc:
                    report["sdk_rate_limit"][label] = {"error": type(exc).__name__, "message": str(exc)}
                finally:
                    savepoint.rollback()
        session.rollback()
    engine.dispose()
    path = ROOT / "state-semantics-probe.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")
    print(json.dumps({"report": str(path), "version_count": report["version_count"],
                      "sdk_rate_limit": report["sdk_rate_limit"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
