"""Small read-only SQL check after the two final periodic executions."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from aichiver.db.models import CrawlPlan
from local_experiments.site_ai.pixiv.review_storage_live import digest, encode, json_value, load_payloads, rows


def main():
    root = Path(__file__).parent / "rounds" / "sol6_1-xhigh-r03"
    baseline = json.loads((root / "storage-repeat.json").read_text())
    periodic = json.loads((root / "periodic-final.json").read_text())
    report = {"profile": "pixiv-periodic-storage-readback-v1", "writes": False,
        "network_requests": [], "started_at": datetime.now(timezone.utc).isoformat()}
    engine = create_engine(os.environ["AICHIVER_DATABASE_URL"])
    try:
        with Session(engine) as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            report["searches"] = rows(db, """SELECT q.family,q.observed_total,q.accessible_last_page,q.is_limited,
                q.next_backfill_page,q.last_checked_at,
                ARRAY(SELECT p.page FROM site_pixiv.search_page p WHERE p.query_key=q.query_key ORDER BY p.page) AS stored_pages,
                (SELECT count(*) FROM site_pixiv.search_member m WHERE m.query_key=q.query_key) AS stored_members
                FROM site_pixiv.search q ORDER BY q.family""")
            previous_search = {row["family"]: row for row in baseline["searches"]}
            for row in report["searches"]:
                row["previous_next_backfill_page"] = previous_search[row["family"]]["next_backfill_page"]
                row["cursor_advanced"] = row["next_backfill_page"] > row["previous_next_backfill_page"]
                row["stored_pages_contiguous"] = row["stored_pages"] == list(range(1, row["next_backfill_page"]))

            old_counts = {row["tablename"]: row["rows"] for row in baseline["tables"]}
            unchanged_tables = ("version", "text_payload", "json_payload", "media", "media_manifest",
                "media_manifest_item", "relation_manifest", "relation_manifest_item", "tag", "version_tag")
            report["content_table_counts"] = {name: {"before": old_counts[name],
                "after": db.scalar(text("SELECT count(*) FROM site_pixiv." + name))} for name in unchanged_tables}
            report["refresh_queue_rows"] = db.scalar(text("SELECT count(*) FROM site_pixiv.refresh_queue"))
            report["acquisition_rows"] = db.scalar(text("SELECT count(*) FROM site_pixiv.acquisition"))
            payloads, report["payload_storage"] = load_payloads(db)
            report["detailed_entities"] = []
            prior_audits = {(row["kind"], row["id"]): row for row in baseline["entity_audits"]}
            for snapshot in baseline["idempotence_snapshot"]:
                params = {"kind": snapshot["kind"], "id": snapshot["id"]}
                current = rows(db, """SELECT e.kind,e.source_id,e.status,e.label,e.current_version,e.last_success_at,e.last_complete_at,
                    coalesce(t.body,'') AS primary_text FROM site_pixiv.entity e JOIN site_pixiv.version v
                    ON v.kind=e.kind AND v.source_id=e.source_id AND v.digest=e.current_version
                    LEFT JOIN site_pixiv.text_payload t ON t.digest=v.text_digest
                    WHERE e.kind=:kind AND e.source_id=:id""", params)[0]
                content = current.pop("primary_text")
                versions = rows(db, """SELECT digest,title,caption,caption_digest,text_digest,media_digest,relation_digest,
                    published_at,source_updated_at,attributes,attribute_refs FROM site_pixiv.version
                    WHERE kind=:kind AND source_id=:id ORDER BY digest""", params)
                bindings = rows(db, """SELECT * FROM site_pixiv.media_manifest_item WHERE manifest_digest IN
                    (SELECT media_digest FROM site_pixiv.version WHERE kind=:kind AND source_id=:id)
                    ORDER BY manifest_digest,role,ordinal""", params)
                prior = prior_audits[(snapshot["kind"], snapshot["id"])]
                current["primary_text_chars"] = len(content)
                current["primary_text_sha256"] = digest(content)
                current["checks"] = {
                    "still_active": current["status"] == "active",
                    "current_version_unchanged": current["current_version"] == snapshot["current_version"],
                    "full_text_unchanged": digest(content) == snapshot["primary_text_sha256"],
                    "all_version_payloads_unchanged": [{"digest": row["digest"], "payload_sha256": digest(json.dumps(row, sort_keys=True, ensure_ascii=False, default=encode))} for row in versions]
                        == [{key: row[key] for key in ("digest", "payload_sha256")} for row in snapshot["versions"]],
                    "exact_media_bindings_unchanged": json_value(bindings) == snapshot["media_bindings"],
                    "successful_content_observation_preserved": encode(current["last_success_at"]) == prior["last_success_at"],
                    "completion_preserved": encode(current["last_complete_at"]) == prior["last_complete_at"],
                }
                report["detailed_entities"].append(current)

            report["plans"] = [{"id": plan.id, "task_name": plan.task_name, "enabled": plan.enabled,
                "interval_seconds": plan.interval_seconds, "last_run_at": plan.last_run_at,
                "next_run_at": plan.next_run_at, "consecutive_failures": plan.consecutive_failures,
                "last_error": plan.last_error,
                "next_run_matches_interval": (plan.next_run_at - plan.last_run_at).total_seconds() == plan.interval_seconds}
                for plan in db.scalars(select(CrawlPlan).where(CrawlPlan.site_ai_package_id == periodic["package_id"]))]
            db.rollback()
        report["checks"] = {
            "all_three_cursors_advanced": len(report["searches"]) == 3 and all(row["cursor_advanced"] and row["stored_pages_contiguous"] for row in report["searches"]),
            "work_queues_drained": report["refresh_queue_rows"] == report["acquisition_rows"] == 0,
            "content_counts_unchanged": all(row["before"] == row["after"] for row in report["content_table_counts"].values()),
            "payload_storage_unchanged": report["payload_storage"] == baseline["payload_storage"],
            "summaries_preserve_detailed_content": len(report["detailed_entities"]) == 2 and all(all(row["checks"].values()) for row in report["detailed_entities"]),
            "healthy_daily_plan": len(report["plans"]) == 1 and all(plan["enabled"] and plan["interval_seconds"] == 86400
                and plan["consecutive_failures"] == 0 and plan["last_error"] is None and plan["next_run_matches_interval"] for plan in report["plans"]),
        }
        report["passed"] = all(report["checks"].values())
    finally:
        engine.dispose()
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    output = root / "periodic-storage-readback.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=encode) + "\n")
    print(json.dumps({"output": str(output), "passed": report["passed"], "checks": report["checks"]}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
