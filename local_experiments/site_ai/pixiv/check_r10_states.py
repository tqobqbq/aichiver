"""Small independent rollback probes of r10 public package entrypoints."""
from __future__ import annotations

from dataclasses import asdict
import importlib
import json
import os
import sys
from types import ModuleType
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from site_package_sdk import FetchedResponse, ProcessUrlRequest, RateLimitDeferred
from tests.helpers.sdk_host import sdk_call
from local_experiments.site_ai.pixiv.run_round import DEFAULT_EXTERNAL_ROOT, ROUNDS_ROOT

ROUND = "sol61-xhigh-20261013-r10"
ROOT = ROUNDS_ROOT / ROUND


def response(url, body, status=200):
    return FetchedResponse(requested_url=url, request_method="GET", request_body=None,
                           request_content_type=None, body=json.dumps({"error": status != 200, "body": body}).encode(),
                           status_code=status, content_type="application/json", final_url=url)


def main():
    sys.dont_write_bytecode = True
    os.environ.update(json.loads((DEFAULT_EXTERNAL_ROOT / ROUND / "round-config.json").read_text())["environment"])
    package = ModuleType("r10_evaluated")
    package.__path__ = [str(ROOT / "candidate")]
    sys.modules[package.__name__] = package
    router, store, periodic = [importlib.import_module(f"{package.__name__}.{name}")
                               for name in ("router", "storage", "periodic")]
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    identity, owner = "970000000070", "970000000099"
    detail = {"id": identity, "title": "Collection A", "userId": owner}
    state = {"blocked": None}
    calls = []
    report = {}

    def fetch(url, **kwargs):
        page = int(parse_qs(urlsplit(url).query)["p"][0])
        calls.append(page)
        return response(url, {"illustSeries": [detail],
                              "page": {"seriesId": identity, "total": 3,
                                       "series": [{"workId": f"97000000000{page}", "order": page}]}},
                        404 if page == state["blocked"] else 200)

    def limited(*args, **kwargs):
        raise RateLimitDeferred("pixiv.net", 37.2, 1)

    with Session(engine) as session:
        def execute(sql, parameters=None):
            result = session.execute(text(sql), parameters or {})
            return {"rows": [dict(r) for r in result.mappings()] if result.returns_rows else [], "rowcount": result.rowcount}

        functions = {"db.execute": execute,
                     "db.scalar": lambda sql, parameters=None: session.scalar(text(sql), parameters or {}),
                     "db.scalars": lambda sql, parameters=None: list(session.scalars(text(sql), parameters or {})),
                     "http.get": limited, "urls.submit_many": lambda candidates: None}
        with sdk_call(functions):
            def process(url, fetcher=None, budget=1):
                request = ProcessUrlRequest(url, 1, -2147483648, "pixiv.net")
                kwargs = {"request": request, "publish": lambda candidates: None, "budget": budget}
                if fetcher is not None:
                    kwargs["fetch"] = fetcher
                return router.select(url, "process_url", kwargs)

            def snapshot():
                row = store.current("art-series", identity)
                progress = store.rows("SELECT cursor FROM pixiv_archive.collection_job WHERE kind='art-series' AND source_id=:id", {"id": identity})
                return {"current_revision": row["current_revision"], "status": row["status"],
                        "payload": row["payload_hash"], "cursor": progress[0]["cursor"] if progress else None,
                        "members": session.scalar(text("SELECT count(*) FROM pixiv_archive.payload_item WHERE payload_hash=:h AND role='member'"), {"h": row["payload_hash"]})}

            def call():
                calls.clear()
                outcome = process(f"https://www.pixiv.net/user/{owner}/series/{identity}", fetch)
                return {"result": asdict(outcome), "requests": list(calls), "after": snapshot()}

            def settle():
                result = []
                for _ in range(6):
                    result.append(call())
                    if result[-1]["result"]["outcome"] == "completed":
                        break
                return result

            report["separate_short_calls"] = settle()
            baseline = snapshot()
            report["baseline"] = baseline
            report["refresh_first_page"] = call()
            state["blocked"] = 2
            report["later_page_unavailable"] = call()
            state["blocked"] = None
            report["recovery"] = settle()
            detail["title"] = "Collection B"
            report["metadata_edit"] = settle()
            detail["title"] = "Collection A"
            report["metadata_reversion"] = settle()
            report["original_revision_reused"] = snapshot()["current_revision"] == baseline["current_revision"]
            report["revision_count"] = session.scalar(text("SELECT count(*) FROM pixiv_archive.revision WHERE kind='art-series' AND source_id=:id"), {"id": identity})

            report["sdk_rate_limit"] = {}
            for label, run in {
                "entity_router": lambda: process("https://www.pixiv.net/artworks/970000000088"),
                "search_router": lambda: process("https://www.pixiv.net/tags/probe/novels?scd=2026-10-01&ecd=2026-10-01"),
                "periodic": lambda: periodic.discover(-2147483648, budget=1),
            }.items():
                savepoint = session.begin_nested()
                try:
                    report["sdk_rate_limit"][label] = {"result": asdict(run())}
                except Exception as exc:
                    report["sdk_rate_limit"][label] = {"error": type(exc).__name__, "message": str(exc)}
                finally:
                    savepoint.rollback()

            def overlapping_pages(url, **kwargs):
                page = int(parse_qs(urlsplit(url).query)["p"][0])
                ids = ("970000000081", "970000000082") if page == 1 else ("970000000082",)
                rows = [{"id": ident, "title": "Work", "createDate": "2026-10-01T12:00:00+09:00"} for ident in ids]
                return response(url, {"illustManga": {"data": rows, "lastPage": 2, "total": 3}})

            savepoint = session.begin_nested()
            url = "https://www.pixiv.net/tags/probe/artworks?scd=2026-10-01&ecd=2026-10-01"
            result = process(url, overlapping_pages, budget=4)
            rows = store.rows("SELECT hash,state FROM pixiv_archive.search WHERE spec->>'word'='probe'")
            report["search_overlapping_pages"] = {"result": asdict(result), "searches": rows,
                "distinct_retained": session.scalar(text("SELECT count(*) FROM pixiv_archive.discovery WHERE search_hash=:h"), {"h": rows[0]["hash"]}),
                "reported_total": 3}
            savepoint.rollback()
        session.rollback()
    engine.dispose()
    path = ROOT / "state-semantics-probe.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"report": str(path), "rate_limit": report["sdk_rate_limit"],
                      "search": report["search_overlapping_pages"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
