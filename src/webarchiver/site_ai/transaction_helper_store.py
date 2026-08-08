"""Transaction-bound durable effects for Site-AI platform helpers.

This module deliberately has no SQLAlchemy dependency.  Every row touched by
an invocation helper is serialized through ``BrokeredTransaction.helper_execute``
on the package's already-open PostgreSQL root transaction.  Artifact bytes are
synced before their metadata can become committable; rollback may leave only an
unreferenced packfile tail.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import urlsplit

import xxhash

from webarchiver.http_content_type import normalize_content_type_header
from webarchiver.request_identity import normalize_request_identity
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.settings import get_settings
from webarchiver.site_ai.db_broker_transaction import BrokeredTransaction
from webarchiver.site_ai.platform_helpers import (
    ArchiveRequest,
    FetchResult,
    TransactionHelperStore,
)
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.local_backend import packfile_storage_key
from webarchiver.url_identity import canonical_wire_url


_DEFAULT_RESPONSE_CONTENT_TYPE = "application/octet-stream"
_DEFAULT_PORTS = {"http": 80, "https": 443}
_NON_DEFAULT_PORT_PATH_PREFIX = "@port="


class ArtifactStorageIntegrityError(RuntimeError):
    """Artifact metadata and its committed physical range disagree."""


class AllocatedArtifactStorage(Protocol):
    """Physical storage used after the DB transaction reserves a pack range."""

    def write_allocated_bytes(
        self,
        data: bytes,
        *,
        file_id: int,
        offset: int,
    ) -> None: ...

    def matches_bytes(self, key: str, expected: bytes) -> bool: ...


class PostgresTransactionHelperStore(TransactionHelperStore):
    """Concrete helper effects on one broker-owned PostgreSQL transaction."""

    def __init__(
        self,
        transaction: BrokeredTransaction,
        *,
        storage_factory: Callable[[], AllocatedArtifactStorage],
        packfile_max_bytes: int,
        multipart_boundary: str,
    ) -> None:
        if not callable(getattr(transaction, "helper_execute", None)):
            raise TypeError("transaction helper store requires helper_execute()")
        if not callable(storage_factory):
            raise TypeError("artifact storage factory must be callable")
        if (
            isinstance(packfile_max_bytes, bool)
            or not isinstance(packfile_max_bytes, int)
            or packfile_max_bytes <= 0
        ):
            raise ValueError("packfile_max_bytes must be a positive integer")
        if not isinstance(multipart_boundary, str) or not multipart_boundary:
            raise ValueError("multipart_boundary must be non-empty text")
        self._transaction = transaction
        self._storage_factory = storage_factory
        self._packfile_max_bytes = packfile_max_bytes
        self._multipart_boundary = multipart_boundary
        self._storage: AllocatedArtifactStorage | None = None

    def submit_url(self, url: str) -> int:
        return self._ensure_get_url(url, discovered=True)

    def store_artifact(self, data: bytes, content_type: str | None) -> int:
        _ = content_type  # Artifact has no content-type relation in the fresh schema.
        if not isinstance(data, bytes):
            raise TypeError("artifact data must be bytes")
        return self._store_artifact(data)

    def archive_capture(
        self,
        request: ArchiveRequest,
        response: FetchResult,
    ) -> Mapping[str, object]:
        if not isinstance(request, ArchiveRequest):
            raise TypeError("archive request is invalid")
        if not isinstance(response, FetchResult):
            raise TypeError("archive response is invalid")
        body = response.body
        if not isinstance(body, bytes):
            raise TypeError("archive response body must be bytes")
        status = _http_status(response.status_code)
        content_type = (
            normalize_content_type_header(response.content_type)
            or _DEFAULT_RESPONSE_CONTENT_TYPE
        )
        final_url = canonical_wire_url(response.final_url or request.url)
        started_at = request.started_at
        finished_at = request.finished_at or datetime.now(UTC)
        if not isinstance(started_at, datetime) or not isinstance(
            finished_at, datetime
        ):
            raise TypeError("archive timestamps are invalid")

        if request.method == "POST":
            assert request.content_type is not None
            identity = normalize_request_identity(
                request.content_type,
                request.body,
                fixed_boundary=self._multipart_boundary,
            )
            request_content_type_id = self._content_type_id(identity.content_type)
            url_id = self._ensure_post_url(
                request.url,
                request_content_type_id=request_content_type_id,
            )
            request_artifact_id = self._store_artifact(identity.body)
            request_body_id = _positive_id(
                self._one(
                    """
                    INSERT INTO public.request_bodies (
                        artifact_id,
                        request_content_type_code
                    )
                    VALUES (%(artifact_id)s, %(content_type_id)s)
                    ON CONFLICT ON CONSTRAINT
                        uq_request_bodies_artifact_content_type
                    DO UPDATE SET artifact_id = EXCLUDED.artifact_id
                    RETURNING id
                    """,
                    {
                        "artifact_id": request_artifact_id,
                        "content_type_id": request_content_type_id,
                    },
                    ("id",),
                )[0],
                "request body",
            )
            response_artifact_id = self._store_artifact(body)
            response_content_type_id = self._content_type_id(content_type)
            capture_id, persisted_finished_at = self._one(
                """
                INSERT INTO public.post_captures (
                    url_id,
                    request_body_id,
                    response_artifact_id,
                    proxy_endpoint_id,
                    trigger_type,
                    status,
                    http_status,
                    content_type_code,
                    final_url,
                    started_at,
                    finished_at,
                    is_deleted
                )
                VALUES (
                    %(url_id)s,
                    %(request_body_id)s,
                    %(artifact_id)s,
                    NULL,
                    'manual',
                    'completed',
                    %(http_status)s,
                    %(content_type_id)s,
                    %(final_url)s,
                    %(started_at)s,
                    %(finished_at)s,
                    false
                )
                RETURNING id, finished_at
                """,
                {
                    "url_id": url_id,
                    "request_body_id": request_body_id,
                    "artifact_id": response_artifact_id,
                    "http_status": status,
                    "content_type_id": response_content_type_id,
                    "final_url": final_url,
                    "started_at": started_at,
                    "finished_at": finished_at,
                },
                ("id", "finished_at"),
            )
            capture_id = _positive_id(capture_id, "POST capture")
            return {
                "capture_kind": "post",
                "capture_id": capture_id,
                "url_id": url_id,
                "artifact_id": response_artifact_id,
                "request_body_id": request_body_id,
                "response_artifact_id": response_artifact_id,
                "http_status": status,
                "content_type": content_type,
                "final_url": final_url,
                "finished_at": _timestamp(persisted_finished_at),
            }

        if request.method != "GET":
            raise ValueError("archive method must be GET or POST")
        url_id = self._ensure_get_url(request.url, discovered=False)
        artifact_id = self._store_artifact(body)
        content_type_id = self._content_type_id(content_type)
        capture_id, persisted_finished_at = self._one(
            """
            INSERT INTO public.get_captures (
                url_id,
                artifact_id,
                proxy_endpoint_id,
                trigger_type,
                status,
                http_status,
                content_type_code,
                final_url,
                started_at,
                finished_at,
                is_deleted
            )
            VALUES (
                %(url_id)s,
                %(artifact_id)s,
                NULL,
                'manual',
                'completed',
                %(http_status)s,
                %(content_type_id)s,
                %(final_url)s,
                %(started_at)s,
                %(finished_at)s,
                false
            )
            RETURNING id, finished_at
            """,
            {
                "url_id": url_id,
                "artifact_id": artifact_id,
                "http_status": status,
                "content_type_id": content_type_id,
                "final_url": final_url,
                "started_at": started_at,
                "finished_at": finished_at,
            },
            ("id", "finished_at"),
        )
        capture_id = _positive_id(capture_id, "GET capture")
        return {
            "capture_kind": "get",
            "capture_id": capture_id,
            "url_id": url_id,
            "artifact_id": artifact_id,
            "http_status": status,
            "content_type": content_type,
            "final_url": final_url,
            "finished_at": _timestamp(persisted_finished_at),
        }

    def _ensure_get_url(self, url: str, *, discovered: bool) -> int:
        canonical, scheme, apex, subdomain, path = _url_identity(url)
        scheme_id = self._scheme_id(scheme)
        apex_id = self._apex_id(apex, scheme=scheme)
        domain_id = self._full_domain_id(apex_id, subdomain=subdomain)
        statement = (
            """
            INSERT INTO public.get_urls (
                full_domain_id,
                scheme_code,
                path,
                original_url,
                score,
                topic_score,
                uncertainty,
                first_seen_at,
                last_seen_at,
                consecutive_failures,
                is_deleted
            )
            VALUES (
                %(domain_id)s,
                %(scheme_id)s,
                %(path)s,
                %(url)s,
                0,
                0,
                100,
                statement_timestamp(),
                statement_timestamp(),
                0,
                false
            )
            ON CONFLICT ON CONSTRAINT uq_get_urls_identity
            DO UPDATE SET
                first_seen_at = COALESCE(
                    get_urls.first_seen_at,
                    EXCLUDED.first_seen_at
                ),
                last_seen_at = EXCLUDED.last_seen_at,
                is_deleted = false,
                deleted_at = NULL,
                updated_at = statement_timestamp()
            RETURNING id
            """
            if discovered
            else
            """
            INSERT INTO public.get_urls (
                full_domain_id,
                scheme_code,
                path,
                original_url,
                score,
                topic_score,
                uncertainty,
                consecutive_failures,
                is_deleted
            )
            VALUES (
                %(domain_id)s,
                %(scheme_id)s,
                %(path)s,
                %(url)s,
                0,
                0,
                100,
                0,
                false
            )
            ON CONFLICT ON CONSTRAINT uq_get_urls_identity
            DO UPDATE SET
                is_deleted = false,
                deleted_at = NULL,
                updated_at = statement_timestamp()
            RETURNING id
            """
        )
        return _positive_id(
            self._one(
                statement,
                {
                    "domain_id": domain_id,
                    "scheme_id": scheme_id,
                    "path": path,
                    "url": canonical,
                },
                ("id",),
            )[0],
            "GET URL",
        )

    def _ensure_post_url(
        self,
        url: str,
        *,
        request_content_type_id: int,
    ) -> int:
        canonical, scheme, apex, subdomain, path = _url_identity(url)
        scheme_id = self._scheme_id(scheme)
        apex_id = self._apex_id(apex, scheme=scheme)
        domain_id = self._full_domain_id(apex_id, subdomain=subdomain)
        return _positive_id(
            self._one(
                """
                INSERT INTO public.post_urls (
                    full_domain_id,
                    scheme_code,
                    path,
                    request_content_type_code,
                    original_url,
                    is_deleted
                )
                VALUES (
                    %(domain_id)s,
                    %(scheme_id)s,
                    %(path)s,
                    %(content_type_id)s,
                    %(url)s,
                    false
                )
                ON CONFLICT ON CONSTRAINT uq_post_urls_identity
                DO UPDATE SET
                    is_deleted = false,
                    deleted_at = NULL,
                    updated_at = statement_timestamp()
                RETURNING id
                """,
                {
                    "domain_id": domain_id,
                    "scheme_id": scheme_id,
                    "path": path,
                    "content_type_id": request_content_type_id,
                    "url": canonical,
                },
                ("id",),
            )[0],
            "POST URL",
        )

    def _scheme_id(self, scheme: str) -> int:
        return _positive_id(
            self._one(
                "SELECT id FROM public.scheme_codes WHERE name = %(name)s",
                {"name": scheme},
                ("id",),
            )[0],
            "scheme code",
        )

    def _apex_id(self, apex: str, *, scheme: str) -> int:
        return _positive_id(
            self._one(
                """
                INSERT INTO public.apex_domains AS current (
                    apex_hostname,
                    status,
                    seen_http,
                    seen_https,
                    crawl_count,
                    success_count,
                    failure_count,
                    site_ai_package_id,
                    site_ai_package_waiting,
                    is_deleted
                )
                VALUES (
                    %(apex)s,
                    'active',
                    %(seen_http)s,
                    true,
                    0,
                    0,
                    0,
                    0,
                    false,
                    false
                )
                ON CONFLICT (apex_hostname)
                DO UPDATE SET
                    seen_http = current.seen_http OR EXCLUDED.seen_http,
                    seen_https = current.seen_https OR %(seen_https)s,
                    is_deleted = false,
                    deleted_at = NULL,
                    updated_at = statement_timestamp()
                RETURNING id
                """,
                {
                    "apex": apex,
                    "seen_http": scheme == "http",
                    "seen_https": scheme == "https",
                },
                ("id",),
            )[0],
            "apex domain",
        )

    def _full_domain_id(self, apex_id: int, *, subdomain: str | None) -> int:
        statement = (
            """
            INSERT INTO public.full_domains AS current (
                apex_domain_id,
                subdomain,
                is_deleted
            )
            VALUES (%(apex_id)s, NULL, false)
            ON CONFLICT (apex_domain_id) WHERE subdomain IS NULL
            DO UPDATE SET
                is_deleted = false,
                deleted_at = NULL,
                updated_at = statement_timestamp()
            RETURNING id
            """
            if subdomain is None
            else
            """
            INSERT INTO public.full_domains AS current (
                apex_domain_id,
                subdomain,
                is_deleted
            )
            VALUES (%(apex_id)s, %(subdomain)s, false)
            ON CONFLICT (apex_domain_id, subdomain)
                WHERE subdomain IS NOT NULL
            DO UPDATE SET
                is_deleted = false,
                deleted_at = NULL,
                updated_at = statement_timestamp()
            RETURNING id
            """
        )
        return _positive_id(
            self._one(
                statement,
                {"apex_id": apex_id, "subdomain": subdomain},
                ("id",),
            )[0],
            "full domain",
        )

    def _content_type_id(self, content_type: str) -> int:
        return _positive_id(
            self._one(
                """
                INSERT INTO public.content_type_codes (name)
                VALUES (%(name)s)
                ON CONFLICT (name)
                DO UPDATE SET name = EXCLUDED.name
                RETURNING id
                """,
                {"name": content_type},
                ("id",),
            )[0],
            "content type code",
        )

    def _store_artifact(self, data: bytes) -> int:
        content_hash = xxhash.xxh3_128_hexdigest(data)
        size_bytes = len(data)
        lock_key = int(content_hash[:16], 16)
        if lock_key >= 1 << 63:
            lock_key -= 1 << 64
        self._one(
            "SELECT pg_advisory_xact_lock(%(key)s) AS locked",
            {"key": lock_key},
            ("locked",),
        )

        existing = self._optional_one(
            """
            SELECT
                artifact.id,
                artifact.file_id,
                artifact."offset",
                artifact.size_bytes,
                artifact.content_hash,
                artifact.is_deleted,
                artifact.deleted_at,
                pack.written_bytes
            FROM public.artifacts AS artifact
            JOIN public.artifact_files AS pack ON pack.id = artifact.file_id
            WHERE
                artifact.size_bytes = %(size_bytes)s
                AND artifact.content_hash = %(content_hash)s
            FOR UPDATE OF artifact
            """,
            {"size_bytes": size_bytes, "content_hash": content_hash},
            (
                "id",
                "file_id",
                "offset",
                "size_bytes",
                "content_hash",
                "is_deleted",
                "deleted_at",
                "written_bytes",
            ),
        )
        if existing is not None:
            (
                artifact_id,
                file_id,
                offset,
                stored_size,
                stored_hash,
                is_deleted,
                deleted_at,
                written_bytes,
            ) = existing
            artifact_id = _positive_id(artifact_id, "artifact")
            file_id = _positive_id(file_id, "artifact file")
            offset = _nonnegative_int(offset, "artifact offset")
            stored_size = _nonnegative_int(stored_size, "artifact size")
            written_bytes = _nonnegative_int(written_bytes, "artifact file size")
            if (
                stored_size != size_bytes
                or stored_hash != content_hash
                or written_bytes < offset + size_bytes
            ):
                raise ArtifactStorageIntegrityError(
                    "existing artifact metadata does not cover its byte range"
                )
            key = packfile_storage_key(
                file_id=file_id,
                offset=offset,
                size_bytes=size_bytes,
            )
            try:
                matches = self._artifact_storage().matches_bytes(key, data)
            except Exception as exc:
                raise ArtifactStorageIntegrityError(
                    "existing artifact bytes are unavailable"
                ) from exc
            if matches is not True:
                raise ArtifactStorageIntegrityError(
                    "existing artifact bytes differ from their content identity"
                )
            if is_deleted is True or deleted_at is not None:
                revived = self._one(
                    """
                    UPDATE public.artifacts
                    SET is_deleted = false, deleted_at = NULL
                    WHERE id = %(id)s
                    RETURNING id
                    """,
                    {"id": artifact_id},
                    ("id",),
                )[0]
                if _positive_id(revived, "artifact") != artifact_id:
                    raise RuntimeError("artifact identity changed while reviving")
            elif is_deleted is not False:
                raise RuntimeError("artifact deletion state is invalid")
            return artifact_id

        allocation = None
        if size_bytes <= self._packfile_max_bytes:
            allocation = self._optional_one(
                """
                SELECT id, written_bytes
                FROM public.artifact_files
                WHERE written_bytes <= %(remaining)s
                ORDER BY id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """,
                {"remaining": self._packfile_max_bytes - size_bytes},
                ("id", "written_bytes"),
            )
        if allocation is None:
            allocation = self._one(
                """
                INSERT INTO public.artifact_files (written_bytes)
                VALUES (0)
                RETURNING id, written_bytes
                """,
                None,
                ("id", "written_bytes"),
            )
        file_id = _positive_id(allocation[0], "artifact file")
        offset = _nonnegative_int(allocation[1], "artifact offset")
        self._artifact_storage().write_allocated_bytes(
            data,
            file_id=file_id,
            offset=offset,
        )
        artifact_id = self._one(
            """
            WITH claimed AS (
                UPDATE public.artifact_files
                SET written_bytes = %(new_end)s
                WHERE id = %(file_id)s AND written_bytes = %(offset)s
                RETURNING id
            )
            INSERT INTO public.artifacts (
                file_id,
                "offset",
                size_bytes,
                content_hash,
                is_deleted
            )
            SELECT
                id,
                %(offset)s,
                %(size_bytes)s,
                %(content_hash)s,
                false
            FROM claimed
            RETURNING id
            """,
            {
                "new_end": offset + size_bytes,
                "file_id": file_id,
                "offset": offset,
                "size_bytes": size_bytes,
                "content_hash": content_hash,
            },
            ("id",),
        )[0]
        return _positive_id(artifact_id, "artifact")

    def _artifact_storage(self) -> AllocatedArtifactStorage:
        if self._storage is None:
            storage = self._storage_factory()
            if not callable(getattr(storage, "write_allocated_bytes", None)) or not callable(
                getattr(storage, "matches_bytes", None)
            ):
                raise TypeError("artifact storage lacks reserved-range operations")
            self._storage = storage
        return self._storage

    def _one(
        self,
        statement: str,
        parameters: Mapping[str, object] | None,
        columns: tuple[str, ...],
    ) -> tuple[object, ...]:
        row = self._optional_one(statement, parameters, columns)
        if row is None:
            raise RuntimeError("transaction helper SQL returned no row")
        return row

    def _optional_one(
        self,
        statement: str,
        parameters: Mapping[str, object] | None,
        columns: tuple[str, ...],
    ) -> tuple[object, ...] | None:
        result = self._transaction.helper_execute(
            statement,
            parameters,
            max_rows=1,
        )
        observed_columns = getattr(result, "columns", None)
        observed_rows = getattr(result, "rows", None)
        if observed_columns != columns or not isinstance(observed_rows, tuple):
            raise RuntimeError("transaction helper SQL returned an invalid shape")
        if len(observed_rows) > 1:
            raise RuntimeError("transaction helper SQL returned too many rows")
        if not observed_rows:
            return None
        row = observed_rows[0]
        if not isinstance(row, tuple) or len(row) != len(columns):
            raise RuntimeError("transaction helper SQL returned a malformed row")
        return row


def build_transaction_helper_store(
    transaction: BrokeredTransaction,
    limits: Mapping[str, object],
) -> PostgresTransactionHelperStore:
    """Default local-packfile store factory used by production composition."""

    _ = limits
    settings = get_settings()
    return PostgresTransactionHelperStore(
        transaction,
        storage_factory=build_artifact_storage,
        packfile_max_bytes=settings.local_artifact_packfile_max_bytes,
        multipart_boundary=settings.multipart_boundary,
    )


def _url_identity(value: str) -> tuple[str, str, str, str | None, str]:
    canonical = canonical_wire_url(value)
    parts = urlsplit(canonical)
    scheme = parts.scheme
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    if parts.port is not None and parts.port != _DEFAULT_PORTS[scheme]:
        path = f"{_NON_DEFAULT_PORT_PATH_PREFIX}{parts.port}:{path}"
    apex, subdomain = extract_domain_parts(canonical)
    if not apex:
        raise ValueError("URL has no persistable apex identity")
    return canonical, scheme, apex, subdomain, path


def _positive_id(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RuntimeError(f"{label} identifier is invalid")
    return value


def _nonnegative_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuntimeError(f"{label} is invalid")
    return value


def _http_status(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 100 <= value <= 599:
        raise TypeError("archive HTTP status is invalid")
    return value


def _timestamp(value: object) -> datetime:
    if not isinstance(value, datetime):
        raise RuntimeError("capture finish timestamp is invalid")
    return value


__all__ = [
    "AllocatedArtifactStorage",
    "ArtifactStorageIntegrityError",
    "PostgresTransactionHelperStore",
    "build_transaction_helper_store",
]
