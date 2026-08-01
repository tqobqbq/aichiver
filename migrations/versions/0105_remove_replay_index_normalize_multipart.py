"""Remove the replay projection and normalize historical multipart requests.

Revision ID: 0105_direct_capture_replay
Revises: 0104_global_apex_rate_limits
"""

from __future__ import annotations

import warnings
from collections import Counter
from datetime import UTC, datetime
from email.message import Message

import sqlalchemy as sa
from alembic import op
from sqlalchemy.orm import Session, aliased

from webarchiver.db.models import (
    Artifact,
    ContentTypeCode,
    PostCapture,
    PostUrl,
    RequestBody,
)
from webarchiver.request_identity import (
    NormalizedRequestIdentity,
    normalize_request_content_type_identity,
    normalize_request_identity,
)
from webarchiver.settings import get_settings
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.shared import store_artifact


revision = "0105_direct_capture_replay"
down_revision = "0104_global_apex_rate_limits"
branch_labels = None
depends_on = None

_REPLAY_TABLE = "replay_urlkey_capture_index"
_MULTIPART_TABLES = frozenset(
    {
        "artifacts",
        "content_type_codes",
        "post_captures",
        "post_urls",
        "request_bodies",
    }
)


def upgrade() -> None:
    bind = op.get_bind()
    report = migrate_historical_multipart_identities(bind)
    if report["skipped_capture_count"]:
        warnings.warn(
            "0105 left malformed historical multipart captures on their legacy "
            f"identity: {report}",
            RuntimeWarning,
            stacklevel=2,
        )
    op.drop_table(_REPLAY_TABLE, if_exists=True)


def downgrade() -> None:
    raise RuntimeError(
        "0105 is irreversible: the removed replay projection must be rebuilt "
        "offline from capture facts by an older release"
    )


def migrate_historical_multipart_identities(bind) -> dict[str, object]:
    """Rewrite referenced multipart identities without a compatibility branch."""

    existing = set(sa.inspect(bind).get_table_names())
    missing = _MULTIPART_TABLES - existing
    if missing:
        raise RuntimeError(
            "0105 cannot normalize multipart identities; missing tables: "
            f"{sorted(missing)}"
        )

    failures: Counter[str] = Counter()
    skipped_capture_ids: list[int] = []
    migrated_capture_count = 0
    old_request_body_ids: set[int] = set()
    old_post_url_ids: set[int] = set()
    storage = None
    fixed_boundary = get_settings().multipart_boundary

    request_content_type = aliased(ContentTypeCode)
    url_content_type = aliased(ContentTypeCode)
    with Session(
        bind=bind,
        join_transaction_mode="rollback_only",
        expire_on_commit=False,
    ) as db:
        rows = (
            db.query(
                PostCapture,
                RequestBody,
                PostUrl,
                request_content_type.name,
                url_content_type.name,
            )
            .join(RequestBody, RequestBody.id == PostCapture.request_body_id)
            .join(PostUrl, PostUrl.id == PostCapture.url_id)
            .join(
                request_content_type,
                request_content_type.id == RequestBody.request_content_type_code,
            )
            .join(
                url_content_type,
                url_content_type.id == PostUrl.request_content_type_code,
            )
            .order_by(PostCapture.id.asc())
            .yield_per(500)
        )
        request_body_cache: dict[tuple[int, str], RequestBody] = {}
        post_url_cache: dict[tuple[int, str], PostUrl] = {}
        body_failures: dict[tuple[int, str], str] = {}

        for capture, request_body, post_url, request_header, url_header in rows:
            request_is_multipart = _is_multipart(request_header)
            url_is_multipart = _is_multipart(url_header)
            if not request_is_multipart and not url_is_multipart:
                continue
            if _already_normalized_pair(request_header, url_header):
                continue
            body_key: tuple[int, str] | None = None
            try:
                normalized_content_type = normalize_request_content_type_identity(
                    request_header,
                    fixed_boundary=fixed_boundary,
                )
                endpoint_content_type = normalize_request_content_type_identity(
                    url_header,
                    fixed_boundary=fixed_boundary,
                )
                if endpoint_content_type != normalized_content_type:
                    raise ValueError(
                        "PostUrl and RequestBody normalize to different "
                        "Content-Type identities"
                    )

                body_key = (int(request_body.id), normalized_content_type)
                cached_failure = body_failures.get(body_key)
                if cached_failure is not None:
                    raise ValueError(cached_failure)
                normalized_body = request_body_cache.get(body_key)
                if normalized_body is None:
                    artifact = db.get(Artifact, request_body.artifact_id)
                    if artifact is None:
                        raise RuntimeError("request Artifact row is missing")
                    if storage is None:
                        storage = build_artifact_storage()
                    body = storage.get_bytes(artifact.storage_path)
                    identity = normalize_request_identity(
                        request_header,
                        body,
                        fixed_boundary=fixed_boundary,
                    )
                    if identity.content_type != normalized_content_type:
                        raise RuntimeError(
                            "multipart Content-Type normalization is not deterministic"
                        )
                    normalized_body = _get_or_create_normalized_request_body(
                        db,
                        identity,
                    )
                    request_body_cache[body_key] = normalized_body

                url_key = (int(post_url.id), normalized_content_type)
                normalized_url = post_url_cache.get(url_key)
                if normalized_url is None:
                    normalized_url = _get_or_create_normalized_post_url(
                        db,
                        source=post_url,
                        content_type=normalized_content_type,
                    )
                    post_url_cache[url_key] = normalized_url
                if (
                    normalized_body.request_content_type_code
                    != normalized_url.request_content_type_code
                ):
                    raise RuntimeError(
                        "normalized PostUrl and RequestBody Content-Type codes diverged"
                    )
            except ValueError as exc:
                reason = str(exc)[:240]
                if body_key is not None:
                    body_failures[body_key] = reason
                failures[reason] += 1
                if len(skipped_capture_ids) < 50:
                    skipped_capture_ids.append(int(capture.id))
                continue

            old_request_body_ids.add(int(request_body.id))
            old_post_url_ids.add(int(post_url.id))
            capture.request_body_id = int(normalized_body.id)
            capture.url_id = int(normalized_url.id)
            if not bool(capture.is_deleted):
                normalized_url.is_deleted = False
                normalized_url.deleted_at = None
            migrated_capture_count += 1

        db.flush()
        removed_request_body_count = _delete_unreferenced_request_bodies(
            db,
            old_request_body_ids,
        )
        retired_post_url_count = _retire_unreferenced_post_urls(
            db,
            old_post_url_ids,
        )
        db.commit()

    return {
        "profile": "multipart-request-identity-migration-v1",
        "migrated_capture_count": migrated_capture_count,
        "skipped_capture_count": sum(failures.values()),
        "skipped_capture_ids": skipped_capture_ids,
        "failure_counts": dict(sorted(failures.items())),
        "removed_request_body_count": removed_request_body_count,
        "retired_post_url_count": retired_post_url_count,
    }


def _get_or_create_normalized_post_url(
    db: Session,
    *,
    source: PostUrl,
    content_type: str,
) -> PostUrl:
    code = _get_or_create_content_type_code(db, content_type)
    row = (
        db.query(PostUrl)
        .filter(
            PostUrl.full_domain_id == source.full_domain_id,
            PostUrl.scheme_code == source.scheme_code,
            PostUrl.path == source.path,
            PostUrl.request_content_type_code == code,
        )
        .one_or_none()
    )
    if row is None:
        row = PostUrl(
            full_domain_id=source.full_domain_id,
            scheme_code=source.scheme_code,
            path=source.path,
            request_content_type_code=code,
            original_url=source.original_url,
            created_at=source.created_at,
            updated_at=source.updated_at,
            is_deleted=source.is_deleted,
            deleted_at=source.deleted_at,
        )
        db.add(row)
        db.flush()
    elif not bool(source.is_deleted):
        row.is_deleted = False
        row.deleted_at = None
    return row


def _get_or_create_normalized_request_body(
    db: Session,
    identity: NormalizedRequestIdentity,
) -> RequestBody:
    artifact = store_artifact(db, identity.body, identity.content_type)
    code = _get_or_create_content_type_code(db, identity.content_type)
    row = (
        db.query(RequestBody)
        .filter(
            RequestBody.artifact_id == artifact.id,
            RequestBody.request_content_type_code == code,
        )
        .one_or_none()
    )
    if row is None:
        row = RequestBody(
            artifact_id=artifact.id,
            request_content_type_code=code,
        )
        db.add(row)
        db.flush()
    return row


def _get_or_create_content_type_code(db: Session, name: str) -> int:
    row = db.query(ContentTypeCode).filter(ContentTypeCode.name == name).one_or_none()
    if row is None:
        row = ContentTypeCode(name=name)
        db.add(row)
        db.flush()
    return int(row.id)


def _delete_unreferenced_request_bodies(
    db: Session,
    request_body_ids: set[int],
) -> int:
    removed = 0
    for request_body_id in sorted(request_body_ids):
        referenced = (
            db.query(PostCapture.id)
            .filter(PostCapture.request_body_id == request_body_id)
            .first()
        )
        if referenced is None:
            row = db.get(RequestBody, request_body_id)
            if row is not None:
                db.delete(row)
                removed += 1
    return removed


def _retire_unreferenced_post_urls(db: Session, post_url_ids: set[int]) -> int:
    retired = 0
    now = datetime.now(UTC)
    for post_url_id in sorted(post_url_ids):
        referenced = (
            db.query(PostCapture.id)
            .filter(PostCapture.url_id == post_url_id)
            .first()
        )
        if referenced is None:
            row = db.get(PostUrl, post_url_id)
            if row is not None and not bool(row.is_deleted):
                row.is_deleted = True
                row.deleted_at = now
                retired += 1
    return retired


def _already_normalized_pair(request_header: str, url_header: str) -> bool:
    return (
        request_header == url_header
        and _is_multipart(request_header)
        and not _has_boundary_parameter(request_header)
    )


def _is_multipart(value: object) -> bool:
    return bool(
        isinstance(value, str)
        and value.split(";", 1)[0].strip().casefold().startswith("multipart/")
    )


def _has_boundary_parameter(value: str) -> bool:
    message = Message()
    message["content-type"] = value
    parameters = message.get_params(header="content-type", unquote=False) or ()
    return any(str(name).strip().casefold() == "boundary" for name, _ in parameters[1:])
