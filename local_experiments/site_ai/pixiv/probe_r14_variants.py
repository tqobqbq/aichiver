"""Two additional real examples: an animation and a short novel series."""
from __future__ import annotations

import io
import json
import os
import zipfile

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.artifact_identity import artifact_content_key, artifact_size_bytes
from aichiver.cli.http_client import OperatorHttpClient
from aichiver.db.url_persistence import get_or_create_url
from local_experiments.site_ai.pixiv.run_round import DEFAULT_EXTERNAL_ROOT, ROUNDS_ROOT

ROUND = "sonnet55-max-20261013-r14"
ROOT = ROUNDS_ROOT / ROUND


def main():
    config = json.loads((DEFAULT_EXTERNAL_ROOT / ROUND / "round-config.json").read_text())
    os.environ.update(config["environment"])
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    storage = LocalArtifactStorage(os.environ["AICHIVER_LOCAL_ARTIFACT_ROOT"], packfile_max_bytes=64 * 1024**2)
    report = {"runs": []}

    def save():
        (ROOT / "variant-live-probe.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")

    def query(sql, **params):
        with engine.connect() as connection:
            return [dict(row) for row in connection.execute(text(sql), params).mappings()]

    def read_artifact(ident):
        key = query("SELECT content_key FROM artifacts WHERE id=:id", id=ident)[0]["content_key"]
        return storage.get_bytes(ident, artifact_size_bytes(key)), key

    try:
        with OperatorHttpClient.from_environment() as client:
            for label, url in (("animation", "https://www.pixiv.net/artworks/143399083"),
                               ("novel_series", "https://www.pixiv.net/novel/series/8790780")):
                with Session(engine) as session:
                    ident = get_or_create_url(session, url).id
                    session.commit()
                client.request("POST", f"/api/frontier/{ident}/retry")
                result = client.request("POST", "/api/operator/topic/run", payload={
                    "seed": False, "max_iterations": 1, "max_seconds": 180}, operation_seconds=180)
                outcomes = result["phases"]["crawl"]["outcomes"]
                report["runs"].append({"label": label, "url": url, "url_id": ident, "outcomes": outcomes,
                    "exact_url_completed": any(v.get("url_id") == ident and v.get("status") == "completed" for v in outcomes)})
                save()
        meta = json.loads((ROOT / "variant-animation-meta.json").read_text())["body"]
        animation = query("SELECT v.content_state,m.* FROM pixiv_work w JOIN pixiv_work_version v ON v.version_id=w.current_version_id "
                          "JOIN pixiv_manifest_item i USING(manifest_id) JOIN pixiv_media m USING(media_id) "
                          "WHERE w.work_kind='illust' AND w.work_id=143399083 AND i.role='ugoira'")
        if animation:
            row = animation[0]
            blob, key = read_artifact(row["artifact_id"])
            frames = [[f["file"], f["delay"]] for f in meta["frames"]]
            with zipfile.ZipFile(io.BytesIO(blob)) as archive:
                files = set(archive.namelist())
                damaged = archive.testzip()
            report["animation"] = {"complete": row["content_state"] == "complete", "bytes": len(blob),
                "original_archive_matches": row["source_url"] == meta.get("originalSrc", meta["src"]),
                "hash_matches": artifact_content_key(blob) == key,
                "frame_count": len(frames), "frame_delays_match": row["meta"]["frames"] == frames,
                "all_frames_in_archive": all(name in files for name, _ in frames), "bad_zip_member": damaged}
        with httpx.Client(proxy=config["proxy_url"], trust_env=False, timeout=45,
                          headers={"Referer": "https://www.pixiv.net/"}) as source:
            detail = source.get("https://www.pixiv.net/ajax/novel/series/8790780").json()
            listing = source.get("https://www.pixiv.net/ajax/novel/series_content/8790780",
                                 params={"last_order": 0, "limit": 30, "order_by": "asc"}).json()
            (ROOT / "variant-series-detail.json").write_text(json.dumps(detail, ensure_ascii=False))
            (ROOT / "variant-series-members.json").write_text(json.dumps(listing, ensure_ascii=False))
        rows = query("SELECT * FROM pixiv_series WHERE series_kind='novel' AND series_id=8790780")
        members = query("SELECT work_id,ordinal FROM pixiv_series_member WHERE series_kind='novel' "
                        "AND series_id=8790780 AND removed_at IS NULL ORDER BY ordinal")
        expected = sorted((int(m["id"]), m["series"]["contentOrder"]) for m in listing["body"]["page"]["seriesContents"])
        report["novel_series"] = {"stored": bool(rows), "state": rows[0]["members_state"] if rows else None,
            "reported_members": detail["body"].get("publishedContentCount", detail["body"].get("total")),
            "stored_members": len(members), "ordered_members_match": sorted((m["work_id"], m["ordinal"]) for m in members) == expected}
    finally:
        save()
        engine.dispose()
    print(json.dumps(report, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
