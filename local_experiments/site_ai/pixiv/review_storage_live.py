#!/usr/bin/env python3
"""Read-only SQL/archive audit and three-request source comparison for r03."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from aichiver.archive.replay import capture_lookup
from aichiver.url_identity import canonical_wire_url


def rows(db, sql, params=None):
    return [dict(r) for r in db.execute(text(sql), params or {}).mappings()]


def encode(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def digest(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def json_value(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=encode))


def source_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def stable_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def load_payloads(db):
    """Read independent payloads and verify their declared content identities."""
    catalog = {
        "text": {item["digest"]: item["body"] for item in rows(db, "SELECT digest,body FROM site_pixiv.text_payload")},
        "json": {item["digest"]: item["value"] for item in rows(db, "SELECT digest,value FROM site_pixiv.json_payload")},
    }
    summary = {}
    for kind, values in catalog.items():
        encoded = {key: stable_json(value) for key, value in values.items()}
        summary[kind] = {
            "rows": len(values),
            "payload_bytes": sum(len((value if kind == "text" else stable_json(value)).encode()) for value in values.values()),
            "invalid_content_keys": [key for key, value in encoded.items() if digest(value) != key],
            "duplicate_content_rows": len(values) - len(set(encoded.values())),
        }
    return catalog, summary


def expand_attributes(inline, references, payloads):
    if set(inline) & set(references):
        raise ValueError("An attribute is both inline and independently referenced")
    return {**inline, **{name: payloads["json"][key] for name, key in references.items()}}


def resolve_record(record, payloads):
    record["primary_text"] = payloads["text"][record["text_digest"]] if record["text_digest"] else ""
    if record["caption_digest"]:
        if record["caption"]:
            raise ValueError("A caption is stored both inline and by reference")
        record["caption"] = payloads["text"][record["caption_digest"]]
    record["attributes"] = expand_attributes(record["attributes"], record["attribute_refs"], payloads)
    return record


def cover_source_match(stored_url, source_url):
    """A verified original cover may intentionally replace the API thumbnail."""
    if stored_url == source_url:
        return "exact_source_url"
    stored, source = urlsplit(stored_url), urlsplit(source_url)
    marker = "/novel-cover-master/img/"
    if source.hostname != "i.pximg.net" or stored.hostname != source.hostname or marker not in source.path:
        return None
    stem = source.path.split(marker, 1)[1].rsplit(".", 1)[0].removesuffix("_master1200")
    originals = {"/novel-cover-original/img/" + stem + extension for extension in (".jpg", ".png")}
    if stored.scheme == "https" and stored.path in originals and not stored.query and not stored.fragment:
        return "verified_original_variant"
    return None


def audit_entity(db, record, payloads):
    params = {"kind": record["kind"], "id": record["source_id"], "digest": record["digest"]}
    media = rows(db, """SELECT * FROM site_pixiv.media_manifest_item
        WHERE manifest_digest=:manifest ORDER BY role,ordinal""", {"manifest": record["media_digest"]})
    tags = rows(db, """SELECT tag,ordinal,locked FROM site_pixiv.version_tag
        WHERE kind=:kind AND source_id=:id AND digest=:digest ORDER BY ordinal,tag""", params)
    archived = []
    for item in media:
        observed = {key: item[key] for key in ("role", "ordinal", "url", "capture_kind", "capture_id")}
        observed["attributes"] = expand_attributes(item["attributes"], item["attribute_refs"], payloads)
        observed["available"] = item["capture_id"] is not None
        if observed["available"]:
            selection = capture_lookup.capture_selection(
                db, capture_kind=item["capture_kind"], capture_id=item["capture_id"],
            )
            if selection is None:
                raise ValueError("Missing exact Capture graph")
            content = capture_lookup.read_selection_bytes(selection)
            observed.update(
                artifact_id=selection.artifact.id,
                capture_url=selection.original_url,
                capture_url_matches=canonical_wire_url(selection.original_url) == canonical_wire_url(item["url"]),
                bytes=len(content),
                sha256=digest(content),
                mime_type=selection.response_content_type,
                http_status=capture_lookup.response_status(selection),
                archive_content_hash_verification="passed",
            )
            if item["role"] != "animation":
                with Image.open(io.BytesIO(content)) as image:
                    observed.update(dimensions=list(image.size), format=image.format)
                    image.verify()
                observed["image_verification"] = "passed"
        archived.append(observed)
    pages = [item for item in archived if item["role"] == "page"]
    complete_time = record["last_complete_at"]
    success_time = record["last_success_at"]
    checks = {
        "active": record["status"] == "active",
        "successful_check_recorded": success_time is not None,
        "complete_after_success": complete_time is not None and success_time is not None and complete_time >= success_time,
        "observation_times_ordered": success_time is not None and record["last_checked_at"] >= success_time >= record["first_seen_at"],
        "all_media_archived": all(item["available"] and item.get("capture_url_matches") and item.get("http_status") == 200 for item in archived),
        "primary_text_present": record["kind"] != "novel" or bool(record["primary_text"]),
        "completed_acquisition_removed": not rows(db, """SELECT 1 FROM site_pixiv.acquisition
            WHERE kind=:kind AND source_id=:id""", params),
    }
    if record["kind"] == "artwork":
        expected_pages = int(record["attributes"]["pageCount"])
        checks["page_manifest_complete"] = len(pages) == expected_pages
        checks["page_ordinals_contiguous"] = [item["ordinal"] for item in pages] == list(range(expected_pages))
    return {
        **params, "status": record["status"],
        "first_seen_at": record["first_seen_at"], "last_checked_at": record["last_checked_at"],
        "last_success_at": success_time, "last_complete_at": complete_time,
        "primary_text_chars": len(record["primary_text"]), "primary_text_sha256": digest(record["primary_text"]),
        "payload_references": {key: record[key] for key in ("text_digest", "caption_digest", "media_digest", "relation_digest", "attribute_refs")},
        "caption_chars": len(record["caption"]), "caption_sha256": digest(record["caption"]),
        "checks": checks, "complete": all(checks.values()), "archived_media": archived, "tags": tags,
    }


def snapshot_entity(db, record, audit, payloads):
    params = {"kind": record["kind"], "id": record["source_id"]}
    version_rows = rows(db, """SELECT digest,title,caption,caption_digest,text_digest,media_digest,relation_digest,
        published_at,source_updated_at,attributes,attribute_refs
        FROM site_pixiv.version WHERE kind=:kind AND source_id=:id ORDER BY digest""", params)
    versions = [{"digest": row["digest"], "payload_sha256": digest(json.dumps(row, sort_keys=True, ensure_ascii=False, default=encode)),
        "references": {key: row[key] for key in ("text_digest", "caption_digest", "media_digest", "relation_digest", "attribute_refs")}}
        for row in version_rows]
    bindings = rows(db, """SELECT * FROM site_pixiv.media_manifest_item WHERE manifest_digest IN
        (SELECT media_digest FROM site_pixiv.version WHERE kind=:kind AND source_id=:id)
        ORDER BY manifest_digest,role,ordinal""", params)
    tags = rows(db, """SELECT digest,tag,ordinal,locked FROM site_pixiv.version_tag
        WHERE kind=:kind AND source_id=:id ORDER BY digest,ordinal,tag""", params)
    relations = rows(db, """SELECT * FROM site_pixiv.relation_manifest_item WHERE manifest_digest IN
        (SELECT relation_digest FROM site_pixiv.version WHERE kind=:kind AND source_id=:id)
        ORDER BY manifest_digest,role,target_kind,target_id,ordinal""", params)
    text_keys = sorted({row[key] for row in version_rows for key in ("text_digest", "caption_digest") if row[key]})
    json_keys = sorted({key for row in version_rows + bindings + relations for key in row["attribute_refs"].values()})
    referenced_payloads = {
        "text": [{"digest": key, "chars": len(payloads["text"][key]), "sha256": digest(payloads["text"][key])} for key in text_keys],
        "json": [{"digest": key, "sha256": digest(stable_json(payloads["json"][key]))} for key in json_keys],
    }
    captures = rows(db, """SELECT g.id,g.url_id,g.artifact_id FROM get_captures g WHERE g.url_id IN
        (SELECT source.url_id FROM get_captures source JOIN site_pixiv.media_manifest_item mi
         ON mi.capture_kind='get' AND mi.capture_id=source.id JOIN site_pixiv.version v ON v.media_digest=mi.manifest_digest
         WHERE v.kind=:kind AND v.source_id=:id)
        ORDER BY g.url_id,g.id""", params)
    url = urlsplit(record["canonical_url"])
    request_path = url.path + ("?" + url.query if url.query else "")
    processing = rows(db, """SELECT s.url_id,s.processing_completed_count,s.last_processing_success_at
        FROM get_url_states s JOIN get_urls u ON u.id=s.url_id JOIN full_domains f ON f.id=u.full_domain_id
        JOIN apex_domains a ON a.id=f.apex_domain_id
        WHERE u.path=:path AND u.is_https=:https AND
        (CASE WHEN coalesce(f.subdomain,'')='' THEN a.apex_hostname ELSE f.subdomain||'.'||a.apex_hostname END)=:host""",
        {"path": request_path, "https": url.scheme == "https", "host": url.hostname})
    return {
        "kind": record["kind"], "id": record["source_id"], "current_version": record["digest"],
        "versions": versions, "media_bindings": bindings, "tags": tags, "relations": relations,
        "referenced_payloads": referenced_payloads,
        "capture_history_for_media_urls": captures,
        "primary_text_sha256": audit["primary_text_sha256"],
        "archived_content": [{key: item.get(key) for key in ("role", "ordinal", "capture_kind", "capture_id", "artifact_id", "sha256")} for item in audit["archived_media"]],
        "complete": audit["complete"], "last_success_at": encode(record["last_success_at"]) if record["last_success_at"] else None,
        "processing": processing[0] if len(processing) == 1 else None,
    }


def compare_snapshots(before, after):
    index = lambda snapshot: {(item["kind"], item["id"]): item for item in snapshot}
    previous, current = index(before), index(after)
    result = {"same_selected_entities": set(previous) == set(current), "entities": []}
    for key, item in current.items():
        old = previous.get(key)
        if old is None:
            result["entities"].append({"kind": key[0], "id": key[1], "passed": False, "error": "missing baseline entity"})
            continue
        checks = {name + "_unchanged": old[name] == item[name] for name in (
            "current_version", "versions", "media_bindings", "tags", "relations", "referenced_payloads", "capture_history_for_media_urls", "primary_text_sha256", "archived_content",
        )}
        checks["complete_before_and_after"] = old["complete"] and item["complete"]
        checks["successful_observation_advanced"] = bool(old["last_success_at"] and item["last_success_at"] and
            source_time(item["last_success_at"]) > source_time(old["last_success_at"]))
        old_processing, processing = old.get("processing"), item.get("processing")
        checks["actual_processing_completed_again"] = bool(old_processing and processing and
            processing["processing_completed_count"] > old_processing["processing_completed_count"])
        result["entities"].append({"kind": key[0], "id": key[1], "checks": checks, "passed": all(checks.values()),
            "versions_before": len(old["versions"]), "versions_after": len(item["versions"]),
            "text_payloads_before": len(old["referenced_payloads"]["text"]), "text_payloads_after": len(item["referenced_payloads"]["text"]),
            "json_payloads_before": len(old["referenced_payloads"]["json"]), "json_payloads_after": len(item["referenced_payloads"]["json"]),
            "captures_before": len(old["capture_history_for_media_urls"]), "captures_after": len(item["capture_history_for_media_urls"]),
            "processing_before": old_processing, "processing_after": processing})
    result["passed"] = bool(result["same_selected_entities"] and len(current) == 2 and
        {key[0] for key in current} == {"novel", "artwork"} and all(item["passed"] for item in result["entities"]))
    result["interpretation"] = "A difference requires source-change review; equal row counts without another completed processing operation do not pass."
    return result


def compare_source(chosen, audits, proxy_url, report):
    with httpx.Client(proxy=proxy_url, trust_env=False, timeout=30,
                      headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.pixiv.net/"}) as client:
        def get(path):
            url = "https://www.pixiv.net" + path
            response = client.get(url)
            report["network_requests"].append({"url": url, "status": response.status_code, "response_bytes": len(response.content)})
            response.raise_for_status()
            payload = response.json()
            if payload.get("error") is not False:
                raise ValueError("Source returned an API error")
            return payload["body"]

        for record in chosen:
            kind, sid = record["kind"], record["source_id"]
            body = get(f"/ajax/{'novel' if kind == 'novel' else 'illust'}/{sid}?lang=ja")
            item = {"kind": kind, "id": sid, "stored_digest": record["digest"], "comparisons": {}}
            checks = item["comparisons"]
            for field, saved, original in [
                ("identity", sid, str(body.get("id"))),
                ("title", record["title"], body.get("title")),
                ("owner", record["owner_id"], str(body.get("userId"))),
                ("published_at", record["published_at"], source_time(body.get("createDate"))),
                ("source_updated_at", record["source_updated_at"], source_time(body.get("uploadDate"))),
            ]:
                checks[field] = {"stored": saved, "source": original, "equal": saved == original}
            stored_tags = [tag["tag"] for tag in audits[(kind, sid)]["tags"]]
            source_tags = list(dict.fromkeys(tag["tag"] for tag in body["tags"]["tags"]))
            checks["tags_in_order"] = {"stored": stored_tags, "source": source_tags, "equal": stored_tags == source_tags}
            checks["stored_attributes"] = {"fields": sorted(record["attributes"]),
                "equal": all(key in body and value == body[key] for key, value in record["attributes"].items())}
            if kind == "novel":
                stored, original = record["primary_text"], body["content"]
                checks["primary_text"] = {"stored_chars": len(stored), "source_chars": len(original),
                    "stored_sha256": digest(stored), "source_sha256": digest(original), "equal": stored == original}
                stored_media = audits[(kind, sid)]["archived_media"]
                expected_media = ([('cover', 0, body['coverUrl'])] if body.get('coverUrl') else []) + [
                    ('embedded', index, value['urls']['original'])
                    for index, (_, value) in enumerate(sorted((body.get('textEmbeddedImages') or {}).items()))
                ]
                saved_media = [(item['role'], item['ordinal'], item['url']) for item in stored_media]
                cover_matches = []
                manifest_matches = [(role, ordinal) for role, ordinal, _ in saved_media] == [
                    (role, ordinal) for role, ordinal, _ in expected_media
                ]
                for saved, expected, media in zip(saved_media, expected_media, stored_media):
                    if expected[0] == "cover":
                        relation = cover_source_match(saved[2], expected[2])
                        verified = bool(relation and media["available"] and media.get("http_status") == 200
                            and media.get("image_verification") == "passed")
                        cover_matches.append({"api_url": expected[2], "archived_url": saved[2], "relation": relation,
                            "verified_archived_image": verified, "dimensions": media.get("dimensions")})
                        manifest_matches = manifest_matches and verified
                    else:
                        manifest_matches = manifest_matches and saved == expected
                checks["novel_media_manifest"] = {"stored": saved_media, "source": expected_media,
                    "cover_matches": cover_matches, "equal": manifest_matches}
            else:
                pages = get(f"/ajax/illust/{sid}/pages?lang=ja")
                media = [item for item in audits[(kind, sid)]["archived_media"] if item["role"] == "page"]
                checks["page_count"] = {"stored": len(media), "source_manifest": len(pages), "source_detail": body["pageCount"],
                    "equal": len(media) == len(pages) == int(body["pageCount"])}
                checks["original_urls_in_order"] = {"stored": [m["url"] for m in media], "source": [p["urls"]["original"] for p in pages],
                    "equal": [m["url"] for m in media] == [p["urls"]["original"] for p in pages]}
                item["archived_pages"] = []
                for index, m in enumerate(media):
                    if not m["available"]:
                        item["archived_pages"].append({"ordinal": m["ordinal"], "available": False})
                        continue
                    expected = [pages[index].get("width"), pages[index].get("height")] if index < len(pages) else None
                    item["archived_pages"].append({**m, "source_dimensions": expected, "dimensions_equal": m["dimensions"] == expected})
                checks["original_media_dimensions"] = {"equal": bool(item["archived_pages"]) and all(page.get("dimensions_equal") for page in item["archived_pages"])}
            item["all_compared_fields_equal"] = all(x["equal"] for x in checks.values())
            report["entities"].append(item)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compare-source", action="store_true")
    parser.add_argument("--proxy-url", default="http://127.0.0.1:20171")
    parser.add_argument("--novel-id")
    parser.add_argument("--artwork-id")
    parser.add_argument("--baseline", type=Path, help="Complete audit report captured before reprocessing these same entities")
    args = parser.parse_args()
    report = {"profile": "pixiv-r03-readonly-storage-review-v3", "started_at": datetime.now(timezone.utc).isoformat(),
              "schema": "content-v11-independent-payloads",
              "writes": False, "original_media_downloaded_from_source": False}
    engine = None
    try:
        baseline = json.loads(args.baseline.read_text()) if args.baseline else None
        if baseline and (baseline.get("schema") != report["schema"] or baseline.get("status") != "read_only_audit_complete"):
            raise ValueError("Baseline must be a completed audit of this payload schema")
        engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
        with Session(engine) as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            report["tables"] = rows(db, "SELECT tablename FROM pg_tables WHERE schemaname='site_pixiv' ORDER BY tablename")
            for table in report["tables"]:
                name = table["tablename"]
                quoted = engine.dialect.identifier_preparer.quote_identifier(name)
                table["rows"] = db.scalar(text(f'SELECT count(*) FROM site_pixiv.{quoted}'))
            payloads, report["payload_storage"] = load_payloads(db)
            report["entities"] = rows(db, """SELECT kind,status,count(*) AS rows,count(current_version) AS with_content,
                min(first_seen_at) AS first_observed,max(last_checked_at) AS latest_checked,
                max(last_success_at) AS latest_success,max(last_complete_at) AS latest_complete
                FROM site_pixiv.entity GROUP BY kind,status ORDER BY kind,status""")
            report["versions"] = rows(db, """SELECT v.kind,count(*) AS rows,
                min(length(coalesce(t.body,''))) AS min_text_chars,max(length(coalesce(t.body,''))) AS max_text_chars,
                sum(length(coalesce(t.body,''))) AS logical_text_chars,
                count(DISTINCT v.text_digest) AS distinct_text_payloads,
                count(DISTINCT v.caption_digest) AS distinct_caption_payloads,
                count(DISTINCT v.media_digest) AS distinct_media_manifests,
                count(DISTINCT v.relation_digest) AS distinct_relation_manifests
                FROM site_pixiv.version v LEFT JOIN site_pixiv.text_payload t ON t.digest=v.text_digest
                GROUP BY v.kind ORDER BY v.kind""")
            report["integrity"] = rows(db, """SELECT
                (SELECT count(*) FROM site_pixiv.entity e LEFT JOIN site_pixiv.version v
                    ON v.kind=e.kind AND v.source_id=e.source_id AND v.digest=e.current_version
                    WHERE e.current_version IS NOT NULL AND v.digest IS NULL) AS missing_current_version,
                (SELECT count(*) FROM site_pixiv.entity WHERE source_id LIKE '900000000000%') AS leaked_trial_entities,
                (SELECT count(*) FROM site_pixiv.search WHERE word LIKE '__site_pixiv_%validation%') AS leaked_trial_searches,
                (SELECT count(*) FROM site_pixiv.version v LEFT JOIN site_pixiv.text_payload t ON t.digest=v.text_digest
                    LEFT JOIN site_pixiv.text_payload c ON c.digest=v.caption_digest
                    WHERE (v.text_digest IS NOT NULL AND t.digest IS NULL) OR
                    (v.caption_digest IS NOT NULL AND c.digest IS NULL)) AS missing_text_payload,
                (SELECT count(*) FROM site_pixiv.version v LEFT JOIN site_pixiv.media_manifest m ON m.digest=v.media_digest
                    LEFT JOIN site_pixiv.relation_manifest r ON r.digest=v.relation_digest
                    WHERE m.digest IS NULL OR r.digest IS NULL) AS missing_manifest,
                (SELECT count(*) FROM (
                    SELECT attribute_refs FROM site_pixiv.version UNION ALL
                    SELECT attribute_refs FROM site_pixiv.media_manifest_item UNION ALL
                    SELECT attribute_refs FROM site_pixiv.relation_manifest_item) x
                    CROSS JOIN LATERAL jsonb_each_text(x.attribute_refs) ref
                    LEFT JOIN site_pixiv.json_payload p ON p.digest=ref.value WHERE p.digest IS NULL) AS missing_json_payload,
                (SELECT count(*) FROM site_pixiv.media_manifest_item mi LEFT JOIN get_captures gc
                    ON mi.capture_kind='get' AND gc.id=mi.capture_id LEFT JOIN post_captures pc
                    ON mi.capture_kind='post' AND pc.id=mi.capture_id
                    WHERE mi.capture_id IS NOT NULL AND gc.id IS NULL AND pc.id IS NULL) AS missing_media_capture,
                (SELECT count(*) FROM site_pixiv.entity e WHERE e.last_complete_at >= e.last_success_at AND EXISTS
                    (SELECT 1 FROM site_pixiv.version v JOIN site_pixiv.media_manifest_item mi ON mi.manifest_digest=v.media_digest
                    WHERE v.kind=e.kind AND v.source_id=e.source_id AND v.digest=e.current_version AND mi.capture_id IS NULL)) AS false_complete_media,
                (SELECT count(*) FROM information_schema.columns WHERE table_schema='site_pixiv'
                    AND table_name='version' AND column_name='primary_text') AS retired_inline_text_column,
                (SELECT count(*) FROM information_schema.tables WHERE table_schema='site_pixiv'
                    AND table_name IN ('version_media','relation')) AS retired_version_owned_manifest_tables""")[0]
            for kind, summary in report["payload_storage"].items():
                report["integrity"][f"invalid_{kind}_payload_keys"] = len(summary["invalid_content_keys"])
                report["integrity"][f"duplicate_{kind}_payload_rows"] = summary["duplicate_content_rows"]
            report["media"] = rows(db, """SELECT mi.role,count(*) AS manifest_items,count(mi.capture_id) AS bound_captures,
                count(DISTINCT (mi.capture_kind,mi.capture_id)) FILTER (WHERE mi.capture_id IS NOT NULL) AS distinct_captures,
                count(DISTINCT mi.url) AS distinct_urls FROM site_pixiv.media_manifest_item mi GROUP BY mi.role ORDER BY mi.role""")
            report["shared_content_reuse"] = rows(db, """SELECT kind,source_id,text_digest,media_digest,relation_digest,
                count(*) AS version_references FROM site_pixiv.version
                GROUP BY kind,source_id,text_digest,media_digest,relation_digest HAVING count(*)>1
                ORDER BY kind,source_id,text_digest,media_digest,relation_digest""")
            report["shared_content_reuse_scope"] = "Observed reference sharing only; unchanged-source reprocessing alone does not prove metadata-change behavior."
            report["searches"] = rows(db, "SELECT family,observed_total,accessible_last_page,is_limited,next_backfill_page,last_checked_at FROM site_pixiv.search ORDER BY family")
            chosen=[]
            for kind, selected_id in [("novel", args.novel_id), ("artwork", args.artwork_id)]:
                found=rows(db, """SELECT e.owner_id,e.canonical_url,e.status,e.first_seen_at,e.last_checked_at,
                    e.last_success_at,e.last_complete_at,v.* FROM site_pixiv.entity e JOIN site_pixiv.version v
                    ON v.kind=e.kind AND v.source_id=e.source_id AND v.digest=e.current_version
                    WHERE e.kind=:kind AND (CAST(:id AS text) IS NULL OR e.source_id=:id)
                    ORDER BY CASE WHEN v.attributes->>'illustType'='0' THEN 0 ELSE 1 END,
                        CASE WHEN coalesce((v.attributes->>'pageCount')::integer,0)>1 THEN 0 ELSE 1 END,
                        e.last_success_at DESC,e.source_id LIMIT 1""", {"kind":kind,"id":selected_id})
                chosen.extend(resolve_record(record, payloads) for record in found)
            report["selected_entities"] = [{"kind":r["kind"],"id":r["source_id"],"digest":r["digest"]} for r in chosen]
            report["has_novel_and_artwork"] = {r["kind"] for r in chosen} == {"novel","artwork"}
            report["entity_audits"] = []
            report["idempotence_snapshot"] = []
            audit_map = {}
            for record in chosen:
                audit = audit_entity(db, record, payloads)
                audit_map[(record["kind"], record["source_id"])] = audit
                report["entity_audits"].append(audit)
                report["idempotence_snapshot"].append(json_value(snapshot_entity(db, record, audit, payloads)))
            if args.compare_source:
                report["source_comparison"] = {"network_requests": [], "entities": []}
                compare_source(chosen, audit_map, args.proxy_url, report["source_comparison"])
            if baseline:
                report["idempotence_comparison"] = compare_snapshots(
                    baseline["idempotence_snapshot"], report["idempotence_snapshot"],
                )
                report["idempotence_comparison"]["baseline"] = str(args.baseline)
            db.rollback()
        local_passed = report["has_novel_and_artwork"] and not any(report["integrity"].values()) and all(
            audit["complete"] for audit in report["entity_audits"]
        )
        source = report.get("source_comparison")
        source_passed = bool(source and len(source["entities"]) == 2 and all(
            entity["all_compared_fields_equal"] for entity in source["entities"]
        ))
        source_origin = "current_audit" if source else None
        if not source and baseline and report.get("idempotence_comparison", {}).get("passed"):
            source_passed = baseline.get("qualification", {}).get("source_comparison") == "passed"
            source_origin = "baseline_with_unchanged_content" if source_passed else None
        repeat = report.get("idempotence_comparison")
        report["qualification"] = {
            "local_completeness": "passed" if local_passed else "failed",
            "source_comparison": "passed" if source_passed else "failed" if source else "not_checked",
            "source_comparison_evidence": source_origin,
            "repeated_execution": "passed" if repeat and repeat["passed"] else "failed" if repeat else "not_checked",
            "qualified": bool(local_passed and source_passed and repeat and repeat["passed"]),
            "scope": "Selected novel and artwork only; no whole-site coverage claim.",
        }
        report["status"] = "read_only_audit_complete"
    except Exception as exc:
        report["status"] = "error"
        report["error"] = {"type":type(exc).__name__,"message":str(exc)[:1000]}
    finally:
        if engine is not None:
            engine.dispose()
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=encode)+"\n")
    print(json.dumps({"status":report["status"],"output":str(args.output),"selected_entities":report.get("selected_entities",[]),
        "qualification": report.get("qualification")},ensure_ascii=False))
    return 0 if report["status"] == "read_only_audit_complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
