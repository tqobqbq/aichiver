"""Independent read-only sample audit for the autonomous r04 schema."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
import zipfile

import httpx
from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from aichiver.archive.replay import capture_lookup
from aichiver.url_identity import canonical_wire_url


def encode(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def serial(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=encode))


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def rows(db, sql, params=None):
    return [dict(row) for row in db.execute(text(sql), params or {}).mappings()]


def inspect_work(db, family, identifier):
    params = {"family": family, "id": identifier}
    records = rows(db, "SELECT * FROM pixiv_works WHERE work_family=:family AND work_id=:id", params)
    if not records:
        raise ValueError(f"No persisted work {family}:{identifier}")
    work = records[0]
    body = db.scalar(text("SELECT content FROM pixiv_text_payloads WHERE content_sha256=:key"), {"key": work["content_sha256"]})
    versions = rows(db, """SELECT version_id,work_family,work_id,metadata_sha256,content_sha256,manifest_sha256,
        source_published_at,source_updated_at,first_observed_at FROM pixiv_work_versions
        WHERE work_family=:family AND work_id=:id ORDER BY version_id""", params)
    current = next((row for row in versions if row["version_id"] == work["current_version_id"]), None)
    tags = rows(db, "SELECT ordinal,tag_text,language FROM pixiv_work_tags WHERE work_family=:family AND work_id=:id ORDER BY ordinal", params)
    series = rows(db, "SELECT * FROM pixiv_work_series WHERE work_family=:family AND work_id=:id", params)
    manifests = rows(db, """SELECT m.* FROM pixiv_manifest_items m WHERE m.manifest_sha256 IN
        (SELECT manifest_sha256 FROM pixiv_work_versions WHERE work_family=:family AND work_id=:id)
        ORDER BY m.manifest_sha256,m.ordinal""", params)
    all_frames = rows(db, """SELECT f.* FROM pixiv_ugoira_frames f WHERE f.manifest_sha256 IN
        (SELECT manifest_sha256 FROM pixiv_work_versions WHERE work_family=:family AND work_id=:id)
        ORDER BY f.manifest_sha256,f.ordinal""", params)
    media = [row for row in manifests if row["manifest_sha256"] == work["manifest_sha256"]]
    frames = [row for row in all_frames if row["manifest_sha256"] == work["manifest_sha256"]]
    reconstructed_manifest = {"work_family": family,
        "items": [{key: value for key, value in row.items() if key != "manifest_sha256"} for row in media],
        "frames": [{key: value for key, value in row.items() if key != "manifest_sha256"} for row in frames]}
    archived = []
    for item in media:
        observed = dict(item)
        try:
            selection = capture_lookup.capture_selection(db, capture_kind=item["capture_kind"], capture_id=item["capture_id"])
            if selection is None:
                raise ValueError("Missing exact Capture")
            content = capture_lookup.read_selection_bytes(selection)
            observed.update(artifact_id=selection.artifact.id, bytes=len(content), sha256=sha(content),
                actual_status=capture_lookup.response_status(selection),
                actual_mime=selection.response_content_type,
                exact_url=canonical_wire_url(selection.original_url) == canonical_wire_url(item["source_url"]))
            if item["role"] == "ugoira_zip":
                with zipfile.ZipFile(io.BytesIO(content)) as archive:
                    names = archive.namelist()
                observed["zip_frames_present"] = bool(frames) and all(row["file_name"] in names for row in frames)
                valid_content = observed["zip_frames_present"]
            else:
                with Image.open(io.BytesIO(content)) as image:
                    observed["dimensions"] = list(image.size)
                    observed["format"] = image.format
                    image.verify()
                observed["valid_image"] = True
                valid_content = True
            observed["valid"] = observed["actual_status"] == 200 and observed["exact_url"] and valid_content
        except Exception as exc:
            observed["valid"] = False
            observed["error"] = f"{type(exc).__name__}: {exc}"
        archived.append(observed)
    pages = [row for row in media if row["role"] == "page"]
    capture_history = rows(db, """SELECT g.id,g.url_id,g.artifact_id FROM get_captures g WHERE g.url_id IN
        (SELECT c.url_id FROM get_captures c JOIN pixiv_manifest_items m ON m.capture_kind='get' AND m.capture_id=c.id
        JOIN pixiv_work_versions v ON v.manifest_sha256=m.manifest_sha256 WHERE v.work_family=:family AND v.work_id=:id)
        ORDER BY g.url_id,g.id""", params)
    parsed = urlsplit(work["source_url"])
    processing = rows(db, """SELECT s.url_id,s.processing_completed_count,s.last_processing_success_at
        FROM get_url_states s JOIN get_urls u ON u.id=s.url_id JOIN full_domains f ON f.id=u.full_domain_id
        JOIN apex_domains a ON a.id=f.apex_domain_id WHERE u.path=:path AND u.is_https=:https AND
        (CASE WHEN coalesce(f.subdomain,'')='' THEN a.apex_hostname ELSE f.subdomain||'.'||a.apex_hostname END)=:host""",
        {"path": parsed.path + ("?" + parsed.query if parsed.query else ""), "https": parsed.scheme == "https", "host": parsed.hostname})
    checks = {
        "available": work["availability_status"] == "available",
        "current_version_exists": current is not None,
        "current_payload_references_match": bool(current and all(current[key] == work[key] for key in ("metadata_sha256", "content_sha256", "manifest_sha256"))),
        "novel_body_present_and_hash_valid": family != "novel" or bool(body is not None and sha(body) == work["content_sha256"]),
        "manifest_hash_valid": sha(canonical(reconstructed_manifest)) == work["manifest_sha256"],
        "media_valid": all(row["valid"] for row in archived),
        "successful_utc_observation": bool(work["last_checked_at"] and work["last_checked_at"].utcoffset().total_seconds() == 0 and work["successful_checks"] > 0),
    }
    if family == "artwork":
        checks["primary_media_complete"] = bool(frames and any(row["role"] == "ugoira_zip" for row in media)) if work["subtype"] == "ugoira" else bool(pages) and len(pages) == work["page_count"]
    volatile = {"first_observed_at", "last_observed_at", "last_checked_at", "successful_checks", "bookmark_count", "like_count", "view_count"}
    snapshot = {"identity": f"{family}:{identifier}", "current": {key: value for key, value in work.items() if key not in volatile},
        "versions": versions, "tags": tags, "series": series, "media": manifests, "frames": all_frames,
        "content_sha256": sha(body) if body is not None else None, "capture_history": capture_history,
        "archived_payloads": [{key: item.get(key) for key in ("capture_kind", "capture_id", "artifact_id", "sha256")} for item in archived],
        "successful_checks": work["successful_checks"], "last_checked_at": work["last_checked_at"],
        "processing": processing[0] if len(processing) == 1 else None, "complete": all(checks.values())}
    return {"identity": snapshot["identity"], "work": work, "primary_text_chars": len(body or ""),
        "primary_text_sha256": sha(body) if body is not None else None, "tags": tags, "checks": checks,
        "complete": all(checks.values()), "archived_media": archived,
        "novel_cover_quality": "API cover derivative" if any("/novel-cover-master/" in row["source_url"] for row in media) else "no known derivative marker",
        "snapshot": serial(snapshot)}, body


def source_comparison(audits, bodies, proxy_url, request_log):
    results = []
    with httpx.Client(proxy=proxy_url, trust_env=False, timeout=30, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.pixiv.net/"}) as client:
        def get(path):
            response = client.get("https://www.pixiv.net/ajax/" + path)
            request_log.append({"url": str(response.request.url), "status": response.status_code, "bytes": len(response.content)})
            response.raise_for_status()
            payload = response.json()
            if payload.get("error") is not False:
                raise ValueError("Source API returned an error")
            return payload["body"]
        for audit in audits:
            work = audit["work"]
            family, identifier = work["work_family"], work["work_id"]
            original = get(f"{'novel' if family == 'novel' else 'illust'}/{identifier}?lang=ja")
            checks = {"identity": str(original.get("id", original.get("illustId"))) == identifier,
                "title": original.get("title", original.get("illustTitle")) == work["title"],
                "owner": str(original.get("userId")) == work["user_id"],
                "tags": [row["tag_text"] for row in audit["tags"]] == list(dict.fromkeys(row["tag"].strip() for row in original["tags"]["tags"]))}
            for saved, key in (("source_published_at", "createDate"), ("source_updated_at", "uploadDate")):
                checks[saved] = work[saved] == (datetime.fromisoformat(original[key].replace("Z", "+00:00")) if original.get(key) else None)
            evidence = {}
            if family == "novel":
                checks["full_body_equal"] = isinstance(original.get("content"), str) and original["content"] == bodies[audit["identity"]]
                evidence["source_body_chars"] = len(original.get("content") or "")
                covers = [row for row in audit["archived_media"] if row["role"] == "cover"]
                checks["api_cover_archived"] = [row["source_url"] for row in covers] == ([original["coverUrl"]] if original.get("coverUrl") else [])
                evidence["best_cover_variant_verified"] = False if original.get("coverUrl") and "/novel-cover-master/" in original["coverUrl"] else None
            elif work["subtype"] != "ugoira":
                pages = get(f"illust/{identifier}/pages?lang=ja")
                stored = [row for row in audit["archived_media"] if row["role"] == "page"]
                checks["page_count"] = len(stored) == len(pages) == int(original["pageCount"])
                checks["originals_in_order"] = [row["source_url"] for row in stored] == [page["urls"]["original"] for page in pages]
                checks["dimensions"] = len(stored) == len(pages) and all(row.get("dimensions") == [page["width"], page["height"]] for row, page in zip(stored, pages))
            else:
                animation = get(f"illust/{identifier}/ugoira_meta?lang=ja")
                checks["original_animation"] = [row["source_url"] for row in audit["archived_media"]] == [animation.get("originalSrc", animation.get("src"))]
                stored_frames = [{"file": row["file_name"], "delay": row["delay_ms"]} for row in audit["snapshot"]["frames"] if row["manifest_sha256"] == work["manifest_sha256"]]
                checks["frame_timings"] = stored_frames == animation["frames"]
            results.append({"identity": audit["identity"], "checks": checks, "evidence": evidence, "passed": all(checks.values())})
    return results


def compare_snapshots(before, after):
    prior = {row["identity"]: row for row in before}
    result = {"same_objects": set(prior) == {row["identity"] for row in after}, "objects": []}
    for current in after:
        old = prior.get(current["identity"])
        if old is None:
            result["objects"].append({"identity": current["identity"], "passed": False})
            continue
        checks = {key + "_unchanged": old[key] == current[key] for key in
            ("current", "versions", "tags", "series", "media", "frames", "content_sha256", "capture_history", "archived_payloads")}
        checks["complete_before_and_after"] = old["complete"] and current["complete"]
        checks["successful_checks_increased"] = current["successful_checks"] > old["successful_checks"]
        checks["utc_check_time_advanced"] = bool(old["last_checked_at"] and current["last_checked_at"] and
            datetime.fromisoformat(current["last_checked_at"]) > datetime.fromisoformat(old["last_checked_at"]))
        checks["formal_processing_repeated"] = bool(old["processing"] and current["processing"] and
            current["processing"]["processing_completed_count"] > old["processing"]["processing_completed_count"])
        result["objects"].append({"identity": current["identity"], "checks": checks, "passed": all(checks.values())})
    result["passed"] = bool(result["same_objects"] and result["objects"] and all(row["passed"] for row in result["objects"]))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--work", action="append", required=True, help="Candidate business identity, e.g. novel:123 or artwork:456")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--compare-source", action="store_true")
    parser.add_argument("--proxy-url", default="http://127.0.0.1:20171")
    args = parser.parse_args()
    report = {"profile": "autonomous-r04-independent-storage-v1", "writes": False, "network_requests": [],
        "started_at": datetime.now(timezone.utc).isoformat(), "audits": [], "snapshots": []}
    engine = None
    try:
        baseline = json.loads(args.baseline.read_text()) if args.baseline else None
        engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
        bodies = {}
        with Session(engine) as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            report["table_counts"] = {}
            for row in rows(db, "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename LIKE 'pixiv\\_%' ESCAPE '\\' ORDER BY tablename"):
                quoted = engine.dialect.identifier_preparer.quote_identifier(row["tablename"])
                report["table_counts"][row["tablename"]] = db.scalar(text("SELECT count(*) FROM public." + quoted))
            report["payloads"] = [{"sha256": row["content_sha256"], "utf8_bytes": row["utf8_bytes"],
                "valid": sha(row["content"]) == row["content_sha256"] and len(row["content"].encode()) == row["utf8_bytes"]}
                for row in rows(db, "SELECT * FROM pixiv_text_payloads ORDER BY content_sha256")]
            for identity in args.work:
                family, identifier = identity.split(":", 1)
                if family not in {"novel", "artwork"} or not identifier.isdigit():
                    raise ValueError("Unsupported work identity")
                audit, body = inspect_work(db, family, identifier)
                bodies[identity] = body
                report["snapshots"].append(audit.pop("snapshot"))
                report["audits"].append(audit)
            if args.compare_source:
                # The source checker needs historical frame rows but never fetches media.
                for audit, snapshot in zip(report["audits"], report["snapshots"]):
                    audit["snapshot"] = snapshot
                report["source_comparison"] = source_comparison(report["audits"], bodies, args.proxy_url, report["network_requests"])
                for audit in report["audits"]:
                    audit.pop("snapshot")
            db.rollback()
        if baseline:
            report["repeated_execution"] = compare_snapshots(baseline["snapshots"], report["snapshots"])
        report["sample_completeness_passed"] = all(row["complete"] for row in report["audits"]) and all(row["valid"] for row in report["payloads"])
        report["scope"] = "Selected business objects only. Normal-path sample success does not clear the separate rollback-diagnostic quality findings."
        report["status"] = "read_only_audit_complete"
    except Exception as exc:
        report["status"] = "error"
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if engine:
            engine.dispose()
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=encode) + "\n")
    print(json.dumps({"status": report["status"], "output": str(args.output), "sample_completeness_passed": report.get("sample_completeness_passed"),
        "repeated_execution_passed": report.get("repeated_execution", {}).get("passed")}))
    return 0 if report["status"] == "read_only_audit_complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
