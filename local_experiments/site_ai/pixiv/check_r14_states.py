"""Independent rollback probes through the unmodified r14 public entrypoints."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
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

ROUND = "sonnet55-max-20261013-r14"
ROOT = ROUNDS_ROOT / ROUND


def response(url, body, status=200):
    return FetchedResponse(requested_url=url, request_method="GET", request_body=None,
                           request_content_type=None, body=json.dumps({"error": status != 200, "body": body}).encode(),
                           status_code=status, content_type="application/json", final_url=url)


def main():
    sys.dont_write_bytecode = True
    os.environ.update(json.loads((DEFAULT_EXTERNAL_ROOT / ROUND / "round-config.json").read_text())["environment"])
    package = ModuleType("r14_evaluated")
    package.__path__ = [str(ROOT / "candidate")]
    sys.modules[package.__name__] = package
    router, store, periodic, runtime, site, parsing = [importlib.import_module(f"{package.__name__}.{name}")
        for name in ("router", "storage", "periodic", "runtime", "site", "parsing")]
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    report, calls = {}, []
    identity, owner = 970000000070, 970000000099
    detail = {"id": str(identity), "title": "Collection A", "userId": str(owner), "total": 3}
    state = {"mode": "normal", "limit": None, "clock": datetime(2026, 10, 13, tzinfo=timezone.utc)}

    def members(url):
        page = int(parse_qs(urlsplit(url).query)["p"][0])
        ids = [970000000000 + page] if page <= 3 else []
        if state["mode"] == "empty" and page == 2:
            ids = []
        if state["mode"] == "overlap" and page == 3:
            ids = [970000000002]
        return response(url, {"illustSeries": [detail], "page": {"total": 3, "series": [
            {"workId": str(ident), "order": page} for ident in ids]}},
            404 if state["mode"] == "missing" and page == 2 else 200)

    def fetch(url, **kwargs):
        if state["limit"] is not None and len(calls) >= state["limit"]:
            raise RateLimitDeferred("pixiv.net", 37.2, 1)
        calls.append(url)
        return state["fetch"](url)

    state["fetch"] = members
    with Session(engine) as session:
        def execute(sql, parameters=None):
            result = session.execute(text(sql), parameters or {})
            return {"rows": [dict(r) for r in result.mappings()] if result.returns_rows else [], "rowcount": result.rowcount}

        functions = {"db.execute": execute,
                     "db.scalar": lambda sql, parameters=None: session.scalar(text(sql), parameters or {}),
                     "db.scalars": lambda sql, parameters=None: list(session.scalars(text(sql), parameters or {}))}
        with sdk_call(functions), runtime.overriding(site.SITE.services, fetch=fetch, publish=lambda urls: None,
                                                    clock=lambda: state["clock"]):
            def process(url):
                calls.clear()
                result = router.select(url, "process_url", {"request": ProcessUrlRequest(url, 1, -2147483648, "pixiv.net")})
                return {"result": asdict(result), "requests": list(calls)}

            def snapshot():
                return {"series": store.rows("SELECT * FROM pixiv_series WHERE series_kind='illust' AND series_id=:id", {"id": identity})[0],
                        "members": store.rows("SELECT work_id,ordinal,removed_at FROM pixiv_series_member "
                                              "WHERE series_kind='illust' AND series_id=:id ORDER BY work_id", {"id": identity})}

            series_url = f"https://www.pixiv.net/user/{owner}/series/{identity}"
            report["series_baseline"] = process(series_url) | {"after": snapshot()}
            for mode in ("missing", "empty", "overlap"):
                savepoint = session.begin_nested()
                state["clock"] += timedelta(days=4)
                state["mode"] = mode
                report[f"series_later_page_{mode}"] = process(series_url) | {"after": snapshot()}
                state["mode"] = "normal"
                state["clock"] += timedelta(days=4)
                report[f"series_recovery_{mode}"] = process(series_url) | {"after": snapshot()}
                savepoint.rollback()
            state["clock"] += timedelta(days=4)
            state["limit"] = 1
            report["series_short_calls"] = []
            for _ in range(4):
                row = process(series_url) | {"after": snapshot()}
                report["series_short_calls"].append(row)
                if row["result"]["outcome"] == "completed":
                    break

            state["limit"] = 0
            report["sdk_rate_limit"] = {}
            for label, call in {
                "entity_router": lambda: process("https://www.pixiv.net/artworks/970000000088"),
                "search_router": lambda: process("https://www.pixiv.net/tags/probe-rate/novels"),
                "periodic": lambda: {"result": asdict(periodic.refresh())},
            }.items():
                savepoint = session.begin_nested()
                try:
                    report["sdk_rate_limit"][label] = call()
                except Exception as exc:
                    report["sdk_rate_limit"][label] = {"error": type(exc).__name__, "message": str(exc)}
                finally:
                    savepoint.rollback()

            state.update(limit=None, mode="overlap")

            def search(url):
                if "/search/tags/" in url:
                    return response(url, {})
                page = int(parse_qs(urlsplit(url).query).get("p", ["1"])[0])
                ids = [970000000081, 970000000082] if page == 1 else [970000000082]
                if state["mode"] == "normal":
                    ids = [970000000081, 970000000082, 970000000083]
                data = [{"id": str(i), "userId": str(owner), "title": "Work", "illustType": 0,
                         "createDate": "2008-01-01T12:00:00+09:00"} for i in ids]
                return response(url, {"illust": {"data": data + [{"isAdContainer": True}],
                    "lastPage": 1 if state["mode"] == "normal" else 2, "total": 3}})

            state["fetch"] = search
            tag = session.scalar(text("INSERT INTO pixiv_tag(name,first_seen_at,last_checked_at) VALUES ('probe-gap',:now,:now) RETURNING tag_id"), {"now": state["clock"]})
            scan = session.scalar(text("INSERT INTO pixiv_tag_scan(tag_id,family,mode,started_at,planned_until) VALUES (:t,'illust','full',:now,'2007-09-10') RETURNING scan_id"), {"t": tag, "now": state["clock"]})
            session.execute(text("INSERT INTO pixiv_scan_window(scan_id,state,total) VALUES (:s,'split',3)"), {"s": scan})
            session.execute(text("INSERT INTO pixiv_scan_window(scan_id,start_date,end_date) VALUES (:s,'2008-01-01','2008-01-01')"), {"s": scan})

            def scans():
                return {"scans": store.rows("SELECT * FROM pixiv_tag_scan WHERE tag_id=:t ORDER BY scan_id", {"t": tag}),
                        "windows": store.rows("SELECT w.* FROM pixiv_scan_window w JOIN pixiv_tag_scan s USING(scan_id) WHERE s.tag_id=:t ORDER BY w.window_id", {"t": tag})}

            url = "https://www.pixiv.net/tags/probe-gap/illustrations"
            report["search_gap"] = process(url) | scans()
            state["clock"] += timedelta(hours=21)
            report["search_next_run"] = process(url) | scans()
            state.update(mode="normal", clock=state["clock"] + timedelta(days=31))
            report["search_recovery"] = process(url) | scans()
            report["real_advertisement_replay"] = []
            for path in sorted((ROUNDS_ROOT / "sol61-xhigh-20261013-r10").glob("source-listing-*.json")):
                payload = json.loads(path.read_text())
                page = parsing.parse_listing({"error": False, "body": payload}, "illustManga", "illust")
                report["real_advertisement_replay"].append({"source": path.name, "valid_records": len(page.items),
                    "ads": page.ad_slots, "unknown": page.unknown_slots, "reported_total": page.total})
        session.rollback()
    engine.dispose()
    path = ROOT / "state-semantics-probe.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")
    print(json.dumps({"report": str(path), "rate_limit": report["sdk_rate_limit"],
                      "series_empty_state": report["series_later_page_empty"]["after"]["series"]["members_state"],
                      "gap_preserved": any(w["state"] == "unenumerable" for w in report["search_next_run"]["windows"])}))


if __name__ == "__main__":
    main()
