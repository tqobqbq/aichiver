"""Backfill public-suffix-aware apex domain rows."""

from __future__ import annotations

from urllib.parse import urlsplit

from alembic import op
import sqlalchemy as sa

try:  # pragma: no cover - import guard keeps migration importable in minimal envs
    import tldextract
except ImportError:  # pragma: no cover
    tldextract = None  # type: ignore[assignment]


revision = "0039_backfill_psl_apex_domains"
down_revision = "0038_add_artifact_storage_deletion_approvals"
branch_labels = None
depends_on = None

_PSL_EXTRACTOR = None


def upgrade() -> None:
    bind = op.get_bind()
    if not (_has_table(bind, "apex_domains") and _has_table(bind, "full_domains")):
        return

    rows = bind.execute(
        sa.text(
            """
            SELECT
                fd.id AS full_domain_id,
                fd.apex_domain_id AS old_apex_domain_id,
                fd.subdomain AS old_subdomain,
                ad.apex_hostname AS old_apex_hostname
            FROM full_domains fd
            JOIN apex_domains ad ON ad.id = fd.apex_domain_id
            WHERE COALESCE(fd.is_deleted, false) = false
              AND COALESCE(ad.is_deleted, false) = false
            ORDER BY fd.id
            """
        )
    ).mappings().all()

    target_apex_ids_by_old_apex: dict[int, set[int]] = {}
    for row in rows:
        old_host = _join_domain_parts(row["old_subdomain"], row["old_apex_hostname"])
        new_apex, new_subdomain = _canonical_domain_parts(old_host)
        if not new_apex:
            continue
        old_apex_id = int(row["old_apex_domain_id"])
        source_full_domain_id = int(row["full_domain_id"])
        target_apex_id = _ensure_apex_domain(bind, source_apex_id=old_apex_id, apex_hostname=new_apex)
        target_apex_ids_by_old_apex.setdefault(old_apex_id, set()).add(target_apex_id)

        current_apex = str(row["old_apex_hostname"] or "").strip().lower()
        current_subdomain = _normalize_subdomain(row["old_subdomain"])
        if current_apex == new_apex and current_subdomain == new_subdomain:
            continue

        existing_full_domain_id = _find_full_domain_id(bind, target_apex_id, new_subdomain)
        if existing_full_domain_id is None:
            _update_full_domain(bind, source_full_domain_id, target_apex_id, new_subdomain)
            _update_frontier_ready_queue_for_full_domain(bind, source_full_domain_id, target_apex_id)
            continue

        if existing_full_domain_id == source_full_domain_id:
            _update_frontier_ready_queue_for_full_domain(bind, source_full_domain_id, target_apex_id)
            continue

        _merge_full_domain_references(
            bind,
            source_full_domain_id=source_full_domain_id,
            target_full_domain_id=existing_full_domain_id,
            target_apex_domain_id=target_apex_id,
        )
        _soft_delete_full_domain(bind, source_full_domain_id)

    _merge_single_target_apex_references(bind, target_apex_ids_by_old_apex)


def downgrade() -> None:
    # This is a one-way data backfill. Reconstructing the pre-PSL apex split
    # would be lossy after URLs and ready rows have been merged.
    return None


def _canonical_domain_parts(host: str) -> tuple[str, str | None]:
    normalized_host = _bare_host(host)
    if not normalized_host:
        return "", None
    extractor = _public_suffix_extractor()
    if extractor is None:
        return normalized_host, None
    result = extractor(normalized_host)
    apex = (result.top_domain_under_public_suffix or "").strip().lower()
    if not apex:
        return normalized_host, None
    subdomain = (result.subdomain or "").strip().lower() or None
    return apex, subdomain


def _public_suffix_extractor():
    global _PSL_EXTRACTOR
    if _PSL_EXTRACTOR is not None:
        return _PSL_EXTRACTOR
    if tldextract is None:
        return None
    _PSL_EXTRACTOR = tldextract.TLDExtract(
        include_psl_private_domains=True,
        suffix_list_urls=(),
    )
    return _PSL_EXTRACTOR


def _bare_host(value: str) -> str:
    candidate = str(value or "").strip().lower().rstrip(".")
    if not candidate:
        return ""
    if "://" in candidate or candidate.startswith("//"):
        return (urlsplit(candidate).hostname or "").strip().lower().rstrip(".")
    return candidate


def _join_domain_parts(subdomain: object, apex_hostname: object) -> str:
    apex = str(apex_hostname or "").strip().lower().rstrip(".")
    sub = _normalize_subdomain(subdomain)
    if sub:
        return f"{sub}.{apex}"
    return apex


def _normalize_subdomain(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower().strip(".")
    return normalized or None


def _has_table(bind, table_name: str) -> bool:
    return sa.inspect(bind).has_table(table_name)


def _has_column(bind, table_name: str, column_name: str) -> bool:
    if not _has_table(bind, table_name):
        return False
    return any(column["name"] == column_name for column in sa.inspect(bind).get_columns(table_name))


def _ensure_apex_domain(bind, *, source_apex_id: int, apex_hostname: str) -> int:
    existing = bind.execute(
        sa.text("SELECT id FROM apex_domains WHERE apex_hostname = :apex_hostname LIMIT 1"),
        {"apex_hostname": apex_hostname},
    ).scalar_one_or_none()
    if existing is not None:
        return int(existing)

    source = bind.execute(
        sa.text(
            """
            SELECT status, seen_http, seen_https, crawl_count, success_count, failure_count, cooldown_until, notes_json
            FROM apex_domains
            WHERE id = :source_apex_id
            """
        ),
        {"source_apex_id": source_apex_id},
    ).mappings().one()
    inserted = bind.execute(
        sa.text(
            """
            INSERT INTO apex_domains (
                apex_hostname, status, seen_http, seen_https, crawl_count, success_count, failure_count,
                cooldown_until, notes_json, created_at, updated_at, deleted_at, is_deleted
            )
            VALUES (
                :apex_hostname, :status, :seen_http, :seen_https, 0, 0, 0,
                :cooldown_until, :notes_json, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL, false
            )
            RETURNING id
            """
        ),
        {
            "apex_hostname": apex_hostname,
            "status": source["status"],
            "seen_http": source["seen_http"],
            "seen_https": source["seen_https"],
            "cooldown_until": source["cooldown_until"],
            "notes_json": source["notes_json"],
        },
    ).scalar_one()
    return int(inserted)


def _find_full_domain_id(bind, apex_domain_id: int, subdomain: str | None) -> int | None:
    if subdomain is None:
        result = bind.execute(
            sa.text(
                """
                SELECT id FROM full_domains
                WHERE apex_domain_id = :apex_domain_id
                  AND subdomain IS NULL
                  AND COALESCE(is_deleted, false) = false
                LIMIT 1
                """
            ),
            {"apex_domain_id": apex_domain_id},
        ).scalar_one_or_none()
    else:
        result = bind.execute(
            sa.text(
                """
                SELECT id FROM full_domains
                WHERE apex_domain_id = :apex_domain_id
                  AND subdomain = :subdomain
                  AND COALESCE(is_deleted, false) = false
                LIMIT 1
                """
            ),
            {"apex_domain_id": apex_domain_id, "subdomain": subdomain},
        ).scalar_one_or_none()
    return int(result) if result is not None else None


def _update_full_domain(bind, full_domain_id: int, apex_domain_id: int, subdomain: str | None) -> None:
    bind.execute(
        sa.text(
            """
            UPDATE full_domains
            SET apex_domain_id = :apex_domain_id,
                subdomain = :subdomain,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = :full_domain_id
            """
        ),
        {"full_domain_id": full_domain_id, "apex_domain_id": apex_domain_id, "subdomain": subdomain},
    )


def _merge_full_domain_references(
    bind,
    *,
    source_full_domain_id: int,
    target_full_domain_id: int,
    target_apex_domain_id: int,
) -> None:
    if _has_column(bind, "urls", "full_domain_id"):
        bind.execute(
            sa.text("UPDATE urls SET full_domain_id = :target WHERE full_domain_id = :source"),
            {"source": source_full_domain_id, "target": target_full_domain_id},
        )
    if _has_column(bind, "frontier_ready_queue", "full_domain_id"):
        bind.execute(
            sa.text(
                """
                UPDATE frontier_ready_queue
                SET full_domain_id = :target_full_domain_id,
                    apex_domain_id = :target_apex_domain_id,
                    updated_at = CURRENT_TIMESTAMP
                WHERE full_domain_id = :source_full_domain_id
                """
            ),
            {
                "source_full_domain_id": source_full_domain_id,
                "target_full_domain_id": target_full_domain_id,
                "target_apex_domain_id": target_apex_domain_id,
            },
        )


def _update_frontier_ready_queue_for_full_domain(bind, full_domain_id: int, target_apex_domain_id: int) -> None:
    if not _has_column(bind, "frontier_ready_queue", "full_domain_id"):
        return
    bind.execute(
        sa.text(
            """
            UPDATE frontier_ready_queue
            SET apex_domain_id = :target_apex_domain_id,
                updated_at = CURRENT_TIMESTAMP
            WHERE full_domain_id = :full_domain_id
            """
        ),
        {"full_domain_id": full_domain_id, "target_apex_domain_id": target_apex_domain_id},
    )


def _soft_delete_full_domain(bind, full_domain_id: int) -> None:
    bind.execute(
        sa.text(
            """
            UPDATE full_domains
            SET is_deleted = true,
                deleted_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = :full_domain_id
            """
        ),
        {"full_domain_id": full_domain_id},
    )


def _merge_single_target_apex_references(bind, target_apex_ids_by_old_apex: dict[int, set[int]]) -> None:
    for old_apex_id, target_apex_ids in target_apex_ids_by_old_apex.items():
        if len(target_apex_ids) != 1:
            continue
        target_apex_id = next(iter(target_apex_ids))
        if target_apex_id == old_apex_id:
            continue
        _merge_apex_reference_table(
            bind,
            table_name="host_budget_states",
            source_apex_id=old_apex_id,
            target_apex_id=target_apex_id,
            unique_per_apex=True,
        )
        _merge_apex_reference_table(
            bind,
            table_name="domain_route_packages",
            source_apex_id=old_apex_id,
            target_apex_id=target_apex_id,
            unique_per_apex=False,
        )


def _merge_apex_reference_table(
    bind,
    *,
    table_name: str,
    source_apex_id: int,
    target_apex_id: int,
    unique_per_apex: bool,
) -> None:
    if not _has_column(bind, table_name, "apex_domain_id"):
        return
    if unique_per_apex:
        target_exists = bind.execute(
            sa.text(f"SELECT id FROM {table_name} WHERE apex_domain_id = :target_apex_id LIMIT 1"),
            {"target_apex_id": target_apex_id},
        ).scalar_one_or_none()
        if target_exists is not None:
            bind.execute(
                sa.text(f"DELETE FROM {table_name} WHERE apex_domain_id = :source_apex_id"),
                {"source_apex_id": source_apex_id},
            )
            return
    bind.execute(
        sa.text(
            f"""
            UPDATE {table_name}
            SET apex_domain_id = :target_apex_id
            WHERE apex_domain_id = :source_apex_id
            """
        ),
        {"source_apex_id": source_apex_id, "target_apex_id": target_apex_id},
    )
