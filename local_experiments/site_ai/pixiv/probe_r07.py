"""Bounded live readback for reviewed candidate layouts; never a generator input."""

from __future__ import annotations

import hashlib
import json
import os
import argparse
from pathlib import Path
from urllib.parse import quote

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.artifact_identity import artifact_content_key, artifact_size_bytes
from aichiver.cli.http_client import OperatorHttpClient
from aichiver.db.url_persistence import get_or_create_url
from local_experiments.site_ai.pixiv.run_round import DEFAULT_EXTERNAL_ROOT, ROUNDS_ROOT, SEED_URLS, SUBJECT_TERM


ROUND = "sonnet55-xhigh-20261012-r07"
ROOT = ROUNDS_ROOT / ROUND
TABLES = ("px_artwork", "px_artwork_rev", "px_novel", "px_novel_rev", "px_text",
          "px_manifest", "px_manifest_item", "px_media", "px_comment", "px_user", "px_series")


def main(round_id: str = ROUND, layout: str = "r07") -> None:
    root = ROUNDS_ROOT / round_id
    tables = TABLES if layout == "r07" else (
        "px_artwork", "px_artwork_ver", "px_novel", "px_novel_ver", "px_manifest", "px_media",
        "px_comment", "px_user", "px_series", "px_series_ver", "px_scan", "px_scan_window", "artifacts",
    )
    config = json.loads((DEFAULT_EXTERNAL_ROOT / round_id / "round-config.json").read_text())
    os.environ.update(config["environment"])
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    if layout in {"r09", "r10"}:
        with engine.connect() as connection:
            tables = tuple("pixiv_archive." + name for name in connection.scalars(text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='pixiv_archive' AND table_type='BASE TABLE' ORDER BY table_name"
            ))) + ("artifacts",)
    elif layout in {"r12", "r14"}:
        with engine.connect() as connection:
            tables = tuple(connection.scalars(text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='public' AND table_name LIKE 'pixiv_%' ORDER BY table_name"
            ))) + ("artifacts",)
    report = {"runs": [], "source_checks": [], "status": "running"}

    def save():
        (root / "bounded-live-probe.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")

    def query(sql, **params):
        with engine.connect() as connection:
            return [dict(row) for row in connection.execute(text(sql), params).mappings()]

    def counts():
        return {name: query(f"SELECT count(*) AS n FROM {name}")[0]["n"] for name in tables}

    storage = LocalArtifactStorage(os.environ["AICHIVER_LOCAL_ARTIFACT_ROOT"], packfile_max_bytes=64 * 1024**2)

    def read_artifact(artifact_id):
        key = query("SELECT content_key FROM artifacts WHERE id=:id", id=artifact_id)[0]["content_key"]
        return storage.get_bytes(artifact_id, artifact_size_bytes(key))

    def process(client, url, label, max_seconds=180):
        with Session(engine) as session:
            url_id = get_or_create_url(session, url).id
            session.commit()
        run = {"label": label, "url": url, "url_id": url_id, "counts_before": counts()}
        report["runs"].append(run)
        save()
        run["retry"] = client.request("POST", f"/api/frontier/{url_id}/retry")
        try:
            run["result"] = client.request("POST", "/api/operator/topic/run", payload={
                "seed": False, "max_iterations": 1, "max_seconds": max_seconds,
            }, operation_seconds=max_seconds)
        finally:
            run["counts_after"] = counts()
            run["state"] = query("SELECT last_processing_success_at, last_processing_error_kind, "
                                 "processing_completed_count FROM get_url_states WHERE url_id=:id", id=url_id)
            save()
        outcomes = run["result"]["phases"]["crawl"]["outcomes"]
        run["exact_url_completed"] = any(row.get("url_id") == url_id and row.get("status") == "completed" for row in outcomes)
        print(json.dumps({"label": label, "completed": run["exact_url_completed"], "outcomes": outcomes}), flush=True)
        save()

    try:
        report["counts_before"] = counts()
        with OperatorHttpClient.from_environment() as client:
            # Select a small real example of each observed content family, using source evidence.
            examples = []
            with httpx.Client(proxy=config["proxy_url"], trust_env=False, timeout=60,
                              headers={"Referer": "https://www.pixiv.net/"}) as source:
                for family in ("illustrations", "manga", "novels"):
                    params = {"word": SUBJECT_TERM, "order": "date_d", "mode": "all", "p": 1,
                              "s_mode": "s_tag_full", "lang": "ja"}
                    if family != "novels":
                        params["type"] = "manga" if family == "manga" else "illust_and_ugoira"
                    response = source.get(f"https://www.pixiv.net/ajax/search/{family}/{quote(SUBJECT_TERM)}", params=params)
                    response.raise_for_status()
                    data = response.json()["body"]
                    listing = data["novel" if family == "novels" else "illust" if family == "illustrations" else "manga"]
                    choices = [row for row in listing["data"] if row.get("id") and row.get("xRestrict", 0) == 0]
                    if family == "manga":
                        choices = [row for row in choices if 2 <= int(row.get("pageCount", 0)) <= 8]
                    elif family == "illustrations":
                        choices = [row for row in choices if row.get("illustType") == 0 and int(row.get("pageCount", 1)) == 1]
                    chosen = choices[0]
                    ident = str(chosen["id"])
                    kind = "novel" if family == "novels" else "illust"
                    detail = source.get(f"https://www.pixiv.net/ajax/{kind}/{ident}").json()["body"]
                    (root / f"live-source-{family}.json").write_text(json.dumps(detail, ensure_ascii=False))
                    url = f"https://www.pixiv.net/novel/show.php?id={ident}" if kind == "novel" else f"https://www.pixiv.net/artworks/{ident}"
                    examples.append((family, kind, ident, url, detail))

            for family, kind, ident, url, detail in examples:
                process(client, url, family)
                if layout == "r07":
                    table, key = ("px_novel_current", "novel_id") if kind == "novel" else ("px_artwork_current", "illust_id")
                    stored = query(f"SELECT * FROM {table} WHERE {key}=:id", id=int(ident))
                elif layout == "r08":
                    table, key = ("px_novel", "novel_id") if kind == "novel" else ("px_artwork", "artwork_id")
                    stored = query(f"SELECT v.*,h.user_id,h.detail_at AS last_checked_at FROM {table} h "
                                   f"JOIN {table}_ver v ON v.{key}=h.{key} AND v.ver=h.cur_ver WHERE h.{key}=:id", id=int(ident))
                elif layout == "r09":
                    stored = query("SELECT v.*,m.title,m.creator_id AS user_id,e.checked_at AS last_checked_at, "
                                   "e.completeness,e.availability,v.text_artifact AS content_artifact_id, "
                                   "m.fields FROM pixiv_archive.entity e "
                                   "JOIN pixiv_archive.version v ON v.key=e.current_version "
                                   "JOIN pixiv_archive.metadata m ON m.key=v.metadata_key "
                                   "WHERE e.kind=:kind AND e.source_id=:id",
                                   kind="novel" if kind == "novel" else "artwork", id=ident)
                elif layout == "r14":
                    stored = query("SELECT *,text_artifact_id AS content_artifact_id,content_state AS completeness "
                                   "FROM pixiv_work_current WHERE work_kind=:kind AND work_id=:id",
                                   kind=kind, id=int(ident))
                elif layout == "r12":
                    stored = query("SELECT v.*,e.content_state AS completeness,e.last_checked_at, "
                                   "v.text_artifact_id AS content_artifact_id FROM pixiv_work e "
                                   "JOIN pixiv_work_version v ON v.version_id=e.current_version_id "
                                   "WHERE e.kind=:kind AND e.work_id=:id",
                                   kind="novel" if kind == "novel" else "artwork", id=int(ident))
                else:
                    stored = query("SELECT r.*,e.status AS completeness,e.last_checked AS last_checked_at, "
                                   "a.target_id AS user_id,p.text_artifact AS content_artifact_id "
                                   "FROM pixiv_archive.entity e "
                                   "JOIN pixiv_archive.revision r ON r.hash=e.current_revision "
                                   "JOIN pixiv_archive.payload p ON p.hash=r.payload_hash "
                                   "LEFT JOIN pixiv_archive.edge a ON a.revision_hash=r.hash AND a.relation='author' "
                                   "WHERE e.kind=:kind AND e.source_id=:id",
                                   kind="novel" if kind == "novel" else "artwork", id=ident)
                check = {"family": family, "id": ident, "stored": bool(stored)}
                if stored:
                    row = stored[0]
                    check["title_matches"] = row["title"] == detail["title"]
                    check["author_matches"] = str(row["user_id"]) == str(detail["userId"])
                    check["utc_crawl_time"] = row["last_checked_at"].utcoffset().total_seconds() == 0
                    if kind == "novel":
                        body = (query("SELECT body FROM px_text WHERE sha256=:sha", sha=row["text_sha256"])[0]["body"]
                                if layout == "r07" else read_artifact(row["content_artifact_id"]).decode("utf-8"))
                        check["full_text_matches"] = body == detail["content"]
                        check["text_characters"] = len(body)
                    else:
                        check["page_count"] = detail["pageCount"] if layout in {"r09", "r10"} else row["page_count"]
                        if layout in {"r12", "r14"}:
                            check["manifest_pages"] = query("SELECT count(*) AS n FROM pixiv_manifest_item "
                                                            "WHERE manifest_id=:id AND role='page'", id=row["manifest_id"])[0]["n"]
                            check["completeness"] = row["completeness"]
                        elif layout == "r10":
                            check["manifest_pages"] = query("SELECT count(*) AS n FROM pixiv_archive.payload_item "
                                                            "WHERE payload_hash=:key AND role='page'", key=row["payload_hash"])[0]["n"]
                            check["completeness"] = row["completeness"]
                        elif layout == "r09":
                            check["manifest_pages"] = query("SELECT item_count FROM pixiv_archive.manifest WHERE key=:key",
                                                            key=row["manifest_key"])[0]["item_count"]
                            check["completeness"] = row["completeness"]
                        else:
                            check["manifest_pages"] = (query("SELECT count(*) n FROM px_manifest_item WHERE manifest_id=:id", id=row["manifest_id"])[0]["n"]
                                                       if layout == "r07" else len(query("SELECT items FROM px_manifest WHERE manifest_id=:id", id=row["pages_manifest"])[0]["items"]))
                        check["all_pages_listed"] = check["page_count"] == check["manifest_pages"]
                report["source_checks"].append(check)
                save()
                process(client, url, family + "-recheck")

            # Verify primary content before spending the host allowance on enumeration.
            for index, url in enumerate(SEED_URLS):
                process(client, url, f"initial-observation-{index+1}", max_seconds=30)

        if layout in {"r09", "r10"}:
            media_table = "asset" if layout == "r10" else "media"
            media = query(f"SELECT m.artifact_id,m.media_type AS content_type,a.content_key FROM pixiv_archive.{media_table} m "
                          "JOIN artifacts a ON a.id=m.artifact_id")
        elif layout in {"r12", "r14"}:
            media = query("SELECT m.artifact_id,m.content_type,a.content_key FROM pixiv_media m "
                          "JOIN artifacts a ON a.id=m.artifact_id WHERE m.state='stored'")
        elif layout == "r07":
            media = query("SELECT artifact_id,size_bytes,sha256,content_type FROM px_media WHERE http_status=200")
        else:
            media = query("SELECT m.artifact_id,m.content_type,a.content_key FROM px_media m "
                          "JOIN artifacts a ON a.id=m.artifact_id WHERE m.state='stored'")
        report["offline_media"] = []
        for row in media:
            body = read_artifact(row["artifact_id"])
            report["offline_media"].append({"artifact_id": row["artifact_id"], "bytes": len(body),
                "content_type": row["content_type"], "hash_matches": (hashlib.sha256(body).digest() == bytes(row["sha256"])
                    if layout == "r07" else artifact_content_key(body) == row["content_key"])})
        report["counts_after"] = counts()
        report["status"] = "evaluated"
    except Exception as exc:
        report.update(status="error", error={"type": type(exc).__name__, "message": str(exc)[:1000]})
        raise
    finally:
        save()
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round-id", default=ROUND)
    parser.add_argument("--layout", choices=("r07", "r08", "r09", "r10", "r12", "r14"), default="r07")
    args = parser.parse_args()
    main(args.round_id, args.layout)
