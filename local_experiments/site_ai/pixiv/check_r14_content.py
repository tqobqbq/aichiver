"""Readback and edit/recovery checks using recorded live payloads and real storage."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import importlib
import json
import os
import sys
from types import ModuleType

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.artifact_identity import artifact_size_bytes
from site_package_sdk import FetchedResponse, ProcessUrlRequest
from tests.helpers.sdk_host import sdk_call
from local_experiments.site_ai.pixiv.run_round import DEFAULT_EXTERNAL_ROOT, ROUNDS_ROOT

ROUND = "sonnet55-max-20261013-r14"
ROOT = ROUNDS_ROOT / ROUND


def main():
    sys.dont_write_bytecode = True
    os.environ.update(json.loads((DEFAULT_EXTERNAL_ROOT / ROUND / "round-config.json").read_text())["environment"])
    package = ModuleType("r14_content")
    package.__path__ = [str(ROOT / "candidate")]
    sys.modules[package.__name__] = package
    router, site, runtime = [importlib.import_module(f"{package.__name__}.{name}") for name in ("router", "site", "runtime")]
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    storage = LocalArtifactStorage(os.environ["AICHIVER_LOCAL_ARTIFACT_ROOT"], packfile_max_bytes=64 * 1024**2)
    state = {"clock": datetime.now(timezone.utc), "unavailable": False, "media_missing": False}
    report = {}
    with Session(engine) as session:
        def rows(sql, parameters=None):
            return [dict(row) for row in session.execute(text(sql), parameters or {}).mappings()]

        def execute(sql, parameters=None):
            result = session.execute(text(sql), parameters or {})
            return {"rows": [dict(r) for r in result.mappings()] if result.returns_rows else [], "rowcount": result.rowcount}

        def read_artifact(ident):
            key = session.scalar(text("SELECT content_key FROM artifacts WHERE id=:id"), {"id": ident})
            return storage.get_bytes(ident, artifact_size_bytes(key))

        media = rows("SELECT source_url,artifact_id,content_type FROM pixiv_media WHERE state='stored'")
        archived = {r["source_url"]: (read_artifact(r["artifact_id"]), r["content_type"]) for r in media}
        exemplar = next(iter(archived.values()))

        def fetch(url, **kwargs):
            state["requests"].append(url)
            if "/ajax/" in url:
                body = json.dumps({"error": state["unavailable"], "body": state["detail"]}).encode()
                status, content_type = (404 if state["unavailable"] else 200), "application/json"
            elif state["media_missing"]:
                body, status, content_type = b"missing", 404, "text/plain"
            else:
                body, content_type = archived.get(url, exemplar)
                status = 200
            return FetchedResponse(requested_url=url, request_method="GET", request_body=None,
                request_content_type=None, body=body, status_code=status, content_type=content_type, final_url=url)

        functions = {"db.execute": execute,
            "db.scalar": lambda sql, parameters=None: session.scalar(text(sql), parameters or {}),
            "db.scalars": lambda sql, parameters=None: list(session.scalars(text(sql), parameters or {})),
            "archive.store_artifact": lambda data: store_artifact(session, data, storage=storage).id,
            "archive.read_artifact": read_artifact}
        with sdk_call(functions), runtime.overriding(site.SITE.services, fetch=fetch, publish=lambda urls: None,
                                                     clock=lambda: state["clock"]):
            for family, kind in (("illustrations", "illust"), ("novels", "novel")):
                original = json.loads((ROOT / f"live-source-{family}.json").read_text())
                ident = int(original["id"])
                url = f"https://www.pixiv.net/artworks/{ident}" if kind == "illust" else f"https://www.pixiv.net/novel/show.php?id={ident}"
                state.update(detail=deepcopy(original), unavailable=False, media_missing=False)
                params = {"k": kind, "id": ident}

                def snapshot():
                    work = rows("SELECT * FROM pixiv_work WHERE work_kind=:k AND work_id=:id", params)[0]
                    versions = rows("SELECT version_id,title,manifest_id,text_artifact_id,content_state FROM pixiv_work_version "
                                    "WHERE work_kind=:k AND work_id=:id ORDER BY version_id", params)
                    return {"work": work, "versions": versions}

                def process():
                    state["clock"] += timedelta(days=8)
                    state["requests"] = []
                    result = router.select(url, "process_url", {"request": ProcessUrlRequest(url, 1, -2147483648, "pixiv.net")})
                    return {"result": asdict(result), "requests": list(state["requests"]), "after": snapshot()}

                before = snapshot()
                checks = {"baseline": before, "unchanged": process()}
                assert checks["unchanged"]["after"]["versions"] == before["versions"]
                assert checks["unchanged"]["after"]["work"]["last_checked_at"] > before["work"]["last_checked_at"]
                state["detail"]["title"] += " (edit probe)"
                checks["metadata_edit"] = process()
                versions = checks["metadata_edit"]["after"]["versions"]
                assert len(versions) == len(before["versions"]) + 1
                assert len({(v["manifest_id"], v["text_artifact_id"]) for v in versions}) == 1
                state["detail"]["title"] = original["title"]
                checks["metadata_reversion"] = process()
                assert checks["metadata_reversion"]["after"]["work"]["current_version_id"] == before["work"]["current_version_id"]
                state["unavailable"] = True
                checks["unavailable"] = process()
                assert checks["unavailable"]["after"]["work"]["complete_version_id"] == before["work"]["complete_version_id"]
                state["unavailable"] = False
                checks["available_again"] = process()
                assert checks["available_again"]["after"]["work"]["availability"] == "available"
                if kind == "illust":
                    state["detail"]["urls"]["original"] += "?independent-revision-probe=1"
                    state["media_missing"] = True
                    checks["new_incomplete_media"] = process()
                    partial = checks["new_incomplete_media"]["after"]["work"]
                    assert partial["complete_version_id"] == before["work"]["complete_version_id"]
                    assert partial["current_version_id"] != partial["complete_version_id"]
                    state["media_missing"] = False
                    checks["media_recovered"] = process()
                    recovered = checks["media_recovered"]["after"]["work"]
                    assert recovered["current_version_id"] == recovered["complete_version_id"]
                else:
                    state["detail"]["content"] += "\nIndependent body edit probe."
                    checks["text_edit"] = process()
                    current = checks["text_edit"]["after"]["work"]["current_version_id"]
                    version = next(v for v in checks["text_edit"]["after"]["versions"] if v["version_id"] == current)
                    assert read_artifact(version["text_artifact_id"]).decode() == state["detail"]["content"]
                    assert read_artifact(before["versions"][0]["text_artifact_id"]).decode() == original["content"]
                checks["assertions_passed"] = True
                report[family] = checks
        session.rollback()
    engine.dispose()
    (ROOT / "content-semantics-probe.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")
    print(json.dumps({name: row["assertions_passed"] for name, row in report.items()}))


if __name__ == "__main__":
    main()
