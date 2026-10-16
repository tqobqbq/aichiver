"""Independent small PostgreSQL rollback probes of the unmodified r12 candidate."""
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

ROUND = "sonnet55-xhigh-20261013-r12"
ROOT = ROUNDS_ROOT / ROUND


def response(url, body, status=200):
    return FetchedResponse(requested_url=url, request_method="GET", request_body=None,
                           request_content_type=None, body=json.dumps({"error": status != 200, "body": body}).encode(),
                           status_code=status, content_type="application/json", final_url=url)


class Services:
    def __init__(self):
        self.clock = datetime(2026, 10, 13, tzinfo=timezone.utc)
        self.calls = []
        self.links = []
        self.limit = None
        self.fetch = None

    def now(self):
        return self.clock

    def submit(self, links):
        self.links.extend(links)

    def get(self, url, headers, timeout):
        if self.limit is not None and len(self.calls) >= self.limit:
            raise RateLimitDeferred("pixiv.net", 37.2, 1)
        self.calls.append(url)
        return self.fetch(url)


def main():
    sys.dont_write_bytecode = True
    os.environ.update(json.loads((DEFAULT_EXTERNAL_ROOT / ROUND / "round-config.json").read_text())["environment"])
    package = ModuleType("r12_evaluated")
    package.__path__ = [str(ROOT / "candidate")]
    sys.modules[package.__name__] = package
    router, store, periodic, source, scan, parse = [importlib.import_module(f"{package.__name__}.{name}")
        for name in ("router", "store", "periodic", "source", "scan", "parse")]
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    services = Services()
    report = {}
    identity, owner = 970000000070, 970000000099
    detail = {"id": str(identity), "title": "Collection A", "userId": str(owner), "total": 3}
    state = {"mode": "normal"}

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

    with Session(engine) as session:
        def execute(sql, parameters=None):
            result = session.execute(text(sql), parameters or {})
            return {"rows": [dict(r) for r in result.mappings()] if result.returns_rows else [], "rowcount": result.rowcount}

        functions = {"db.execute": execute,
                     "db.scalar": lambda sql, parameters=None: session.scalar(text(sql), parameters or {}),
                     "db.scalars": lambda sql, parameters=None: list(session.scalars(text(sql), parameters or {}))}
        with sdk_call(functions), source.use_services(services):
            def process(url):
                services.calls.clear()
                result = router.select(url, "process_url", {"request": ProcessUrlRequest(url, 1, -2147483648, "pixiv.net")})
                return {"result": asdict(result), "requests": list(services.calls)}

            def snapshot():
                return {"entity": store.entity_row(store.SERIES, {"kind": "artwork", "series_id": identity}),
                        "scan": store.scan_get(f"series:artwork:{identity}"),
                        "members": store.rows("SELECT work_id,ordinal,unlisted_at FROM pixiv_series_work "
                                              "WHERE kind='artwork' AND series_id=:id ORDER BY work_id", id=identity)}

            series_url = f"https://www.pixiv.net/user/{owner}/series/{identity}"
            services.fetch = members
            report["series_baseline"] = process(series_url) | {"after": snapshot()}
            for mode in ("missing", "empty", "overlap"):
                savepoint = session.begin_nested()
                services.clock += timedelta(hours=2)
                state["mode"] = mode
                report[f"series_later_page_{mode}"] = process(series_url) | {"after": snapshot()}
                state["mode"] = "normal"
                services.clock += timedelta(hours=2)
                report[f"series_recovery_{mode}"] = process(series_url) | {"after": snapshot()}
                savepoint.rollback()

            services.clock += timedelta(hours=2)
            services.limit = 2
            report["series_short_calls"] = []
            for _ in range(4):
                row = process(series_url) | {"after": snapshot()}
                report["series_short_calls"].append(row)
                if row["result"]["outcome"] == "completed":
                    break

            services.limit = 0
            report["sdk_rate_limit"] = {}
            for label, call in {
                "entity_router": lambda: process("https://www.pixiv.net/artworks/970000000088"),
                "search_router": lambda: process("https://www.pixiv.net/tags/probe-rate/novels"),
                "periodic": lambda: {"result": asdict(periodic.scan_watched_tags())},
            }.items():
                savepoint = session.begin_nested()
                try:
                    report["sdk_rate_limit"][label] = call()
                except Exception as exc:
                    report["sdk_rate_limit"][label] = {"error": type(exc).__name__, "message": str(exc)}
                finally:
                    savepoint.rollback()

            services.limit = None
            historical = "2008-01-01"

            def overlapping(url):
                path, query = urlsplit(url).path, parse_qs(urlsplit(url).query)
                if "/search/tags/" in path:
                    return response(url, {})
                old = query.get("scd", [""])[0] == historical
                page = int(query.get("p", ["1"])[0])
                ids = ([970000000081, 970000000082] if page == 1 else [970000000082]) if old else []
                data = [{"id": str(ident), "title": "Work", "createDate": "2008-01-01T12:00:00+09:00"} for ident in ids]
                return response(url, {"illustManga": {"data": data, "lastPage": 2 if old else 1, "total": 3 if old else 0}})

            services.fetch = overlapping
            key = scan.scan_key("probe-gap", "artworks")
            cursor = scan.initial_cursor(None, services.clock)
            cursor.update(probe=False, queue=[[historical, "2008-01-31"]])
            store.scan_start(key, cursor, services.clock)
            report["search_gap"] = process("https://www.pixiv.net/tags/probe-gap/artworks") | {"scan": store.scan_get(key)}
            services.clock += timedelta(hours=7)
            report["search_next_run"] = process("https://www.pixiv.net/tags/probe-gap/artworks") | {"scan": store.scan_get(key)}
            report["search_old_gap_retried"] = any(historical in url for url in report["search_next_run"]["requests"])
            report["real_advertisement_replay"] = []
            # Previously recorded source bytes are evaluation fixtures only; the generator never reads them.
            for path in sorted((ROUNDS_ROOT / "sol61-xhigh-20261013-r10").glob("source-listing-*.json")):
                payload = json.loads(path.read_text())
                block = payload.get("body", payload)
                block = block.get("illustManga", block)
                total, last, data = parse.search_page(block)
                records = [parse.listing_record("artwork", item) for item in data]
                report["real_advertisement_replay"].append({"source": path.name, "slots": len(data),
                    "valid_records": sum(r is not None for r in records), "ads": sum(r is None for r in records),
                    "total": total, "last_page": last})
        session.rollback()
    engine.dispose()
    path = ROOT / "state-semantics-probe.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")
    print(json.dumps({"report": str(path), "rate_limit": report["sdk_rate_limit"],
                      "old_gap_retried": report["search_old_gap_retried"],
                      "empty_page_members": report["series_later_page_empty"]["after"]["members"]}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
