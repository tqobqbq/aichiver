"""Transaction-bound durable effects for Site-AI platform helpers.

This module deliberately has no SQLAlchemy dependency.  Every row touched by
an invocation helper is serialized through ``BrokeredTransaction.helper_execute``
on the package's already-open PostgreSQL root transaction.  Artifact bytes are
synced before their metadata can become committable; rollback may leave only an
unreferenced packfile tail.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
import hashlib
from typing import Generic, Protocol, TypeVar
from urllib.parse import urlsplit

from webarchiver.artifact_identity import (
    artifact_advisory_lock_key,
    artifact_content_key,
)
from webarchiver.application.crawl_plans import normalize_entrypoint
from webarchiver.db.enums import ApexDomainStatus, CrawlPlanStatus
from webarchiver.http_content_type import normalize_persisted_content_type_identity
from webarchiver.integer_limits import (
    checked_nonnegative_signed_int64_sum,
    validate_positive_signed_int32,
    validate_positive_signed_int64,
)
from webarchiver.request_identity import (
    normalize_http_body_identity,
    normalize_request_identity,
)
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.settings import get_settings
from webarchiver.site_ai.db_broker_transaction import BrokeredTransaction
from webarchiver.site_ai.platform_helpers import (
    ArchiveRequest,
    FetchResult,
    TransactionHelperStore,
)
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.url_identity import canonical_wire_url

_DEFAULT_RESPONSE_CONTENT_TYPE = "application/octet-stream"
_DEFAULT_PORTS = {"http": 80, "https": 443}
_NON_DEFAULT_PORT_PATH_PREFIX = "@port="
_IDENTITY_CACHE_MAX_ENTRIES = 4096

_K = TypeVar("_K")
_V = TypeVar("_V")


class _BoundedCache(OrderedDict[_K, _V], Generic[_K, _V]):
    def __init__(self, *, max_entries: int) -> None:
        super().__init__()
        self._max_entries = max_entries

    def get(self, key: _K, default: _V | None = None) -> _V | None:
        value = super().get(key, default)
        if key in self:
            self.move_to_end(key)
        return value

    def __setitem__(self, key: _K, value: _V) -> None:
        super().__setitem__(key, value)
        self.move_to_end(key)
        while len(self) > self._max_entries:
            self.popitem(last=False)


class UrlIdentityCollisionError(RuntimeError):
    """A persisted SHA-256 path digest resolves to different path text."""


class AllocatedArtifactStorage(Protocol):
    """Physical storage used after the DB transaction reserves a pack range."""

    def write_allocated_bytes(
        self,
        data: bytes,
        *,
        file_id: int,
        offset: int,
    ) -> None: ...


class PostgresTransactionHelperStore(TransactionHelperStore):
    """Concrete helper effects on one broker-owned PostgreSQL transaction."""

    def __init__(
        self,
        transaction: BrokeredTransaction,
        *,
        apex_domain_id: int,
        storage_factory: Callable[[], AllocatedArtifactStorage],
        packfile_max_bytes: int,
        multipart_boundary: str,
    ) -> None:
        if not callable(getattr(transaction, "helper_execute", None)):
            raise TypeError("transaction helper store requires helper_execute()")
        if not callable(storage_factory):
            raise TypeError("artifact storage factory must be callable")
        normalized_packfile_max_bytes = validate_positive_signed_int64(
            packfile_max_bytes,
            label="packfile_max_bytes",
        )
        if not isinstance(multipart_boundary, str) or not multipart_boundary:
            raise ValueError("multipart_boundary must be non-empty text")
        self._apex_domain_id = validate_positive_signed_int32(
            apex_domain_id,
            label="apex_domain_id",
        )
        self._transaction = transaction
        self._storage_factory = storage_factory
        self._packfile_max_bytes = normalized_packfile_max_bytes
        self._multipart_boundary = multipart_boundary
        self._storage: AllocatedArtifactStorage | None = None
        self._apex_cache = _BoundedCache[str, tuple[int, bool, bool]](
            max_entries=_IDENTITY_CACHE_MAX_ENTRIES
        )
        self._full_domain_cache = _BoundedCache[tuple[int, str | None], int](
            max_entries=_IDENTITY_CACHE_MAX_ENTRIES
        )
        self._content_type_cache = _BoundedCache[str, int](
            max_entries=_IDENTITY_CACHE_MAX_ENTRIES
        )
        self._get_url_cache = _BoundedCache[tuple[int, bool, bytes], tuple[int, str]](
            max_entries=_IDENTITY_CACHE_MAX_ENTRIES
        )
        self._post_url_cache = _BoundedCache[
            tuple[int, bool, bytes, int], tuple[int, str]
        ](max_entries=_IDENTITY_CACHE_MAX_ENTRIES)

    def submit_url(self, url: str) -> int:
        return self._ensure_get_url(url, discovered=True)

    def ensure_crawl_plan(self, entrypoint: str, interval_seconds: int) -> int:
        """Create one host-bound periodic plan without mutating an existing row."""

        logical_name = normalize_entrypoint(entrypoint)
        interval = validate_positive_signed_int32(
            interval_seconds,
            label="interval_seconds",
        )
        parameters = {
            "apex_domain_id": self._apex_domain_id,
            "entrypoint": logical_name,
            "interval_seconds": interval,
            "status": CrawlPlanStatus.ACTIVE.code,
        }
        columns = ("id", "apex_domain_id", "entrypoint", "interval_seconds")
        row = self._optional_one(
            """
            INSERT INTO public.crawl_plans (
                apex_domain_id,
                entrypoint,
                interval_seconds,
                status,
                next_run_at,
                last_run_at,
                consecutive_failures,
                last_error
            )
            VALUES (
                %(apex_domain_id)s,
                %(entrypoint)s,
                %(interval_seconds)s,
                %(status)s,
                statement_timestamp(),
                NULL,
                0,
                NULL
            )
            ON CONFLICT ON CONSTRAINT uq_crawl_plans_entry
            DO NOTHING
            RETURNING id, apex_domain_id, entrypoint, interval_seconds
            """,
            parameters,
            columns,
        )
        if row is None:
            row = self._one(
                """
                SELECT id, apex_domain_id, entrypoint, interval_seconds
                FROM ONLY public.crawl_plans
                WHERE apex_domain_id = %(apex_domain_id)s
                  AND entrypoint = %(entrypoint)s
                """,
                {
                    "apex_domain_id": self._apex_domain_id,
                    "entrypoint": logical_name,
                },
                columns,
            )
        plan_id, stored_apex_id, stored_entrypoint, stored_interval = row
        plan_id = _positive_id(plan_id, "crawl plan")
        if stored_apex_id != self._apex_domain_id:
            raise RuntimeError("crawl plan apex identity is invalid")
        if stored_entrypoint != logical_name:
            raise RuntimeError("crawl plan entrypoint identity is invalid")
        validate_positive_signed_int32(
            stored_interval,
            label="stored crawl plan interval_seconds",
        )
        return plan_id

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
        response_identity = normalize_http_body_identity(
            str(response.content_type or "").strip() or _DEFAULT_RESPONSE_CONTENT_TYPE,
            body,
            fixed_boundary=self._multipart_boundary,
        )
        body = response_identity.body
        content_type = response_identity.content_type
        requested_url = canonical_wire_url(request.url)
        final_url = canonical_wire_url(response.final_url or requested_url)
        final_url_override = final_url if final_url != requested_url else None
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
            response_artifact_id = self._store_artifact(body)
            response_content_type_id = self._content_type_id(content_type)
            capture_id, persisted_finished_at = self._one(
                """
                INSERT INTO public.post_captures (
                    url_id,
                    request_artifact_id,
                    response_artifact_id,
                    proxy_endpoint_id,
                    http_status,
                    content_type_code,
                    final_url_override,
                    started_at,
                    finished_at,
                    is_deleted
                )
                VALUES (
                    %(url_id)s,
                    %(request_artifact_id)s,
                    %(artifact_id)s,
                    NULL,
                    %(http_status)s,
                    %(content_type_id)s,
                    %(final_url_override)s,
                    %(started_at)s,
                    %(finished_at)s,
                    false
                )
                RETURNING id, finished_at
                """,
                {
                    "url_id": url_id,
                    "request_artifact_id": request_artifact_id,
                    "artifact_id": response_artifact_id,
                    "http_status": status,
                    "content_type_id": response_content_type_id,
                    "final_url_override": final_url_override,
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
                "request_artifact_id": request_artifact_id,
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
                http_status,
                content_type_code,
                final_url_override,
                started_at,
                finished_at,
                is_deleted
            )
            VALUES (
                %(url_id)s,
                %(artifact_id)s,
                NULL,
                %(http_status)s,
                %(content_type_id)s,
                %(final_url_override)s,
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
                "final_url_override": final_url_override,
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
        _ = discovered  # Discovery timestamps are not part of the compact URL row.
        apex_id = self._apex_id(apex, scheme=scheme)
        domain_id = self._full_domain_id(apex_id, subdomain=subdomain)
        is_https = scheme == "https"
        path_digest = _path_digest(path)
        cache_key = (domain_id, is_https, path_digest)
        cached = self._get_url_cache.get(cache_key)
        if cached is not None:
            url_id, cached_path = cached
            _require_matching_path(cached_path, path)
            return url_id

        parameters = {
            "domain_id": domain_id,
            "is_https": is_https,
            "path_digest": path_digest,
            "path": path,
            "url": canonical,
        }
        row = self._optional_one(
            """
            SELECT id, path, is_deleted
            FROM public.get_urls
            WHERE full_domain_id = %(domain_id)s
              AND is_https = %(is_https)s
              AND path_digest = %(path_digest)s
            """,
            parameters,
            ("id", "path", "is_deleted"),
        )
        if row is None:
            row = self._optional_one(
                """
                INSERT INTO public.get_urls (
                    full_domain_id,
                    is_https,
                    path_digest,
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
                    %(is_https)s,
                    %(path_digest)s,
                    %(path)s,
                    %(url)s,
                    0,
                    0,
                    100,
                    0,
                    false
                )
                ON CONFLICT ON CONSTRAINT uq_get_urls_identity
                DO NOTHING
                RETURNING id, path, is_deleted
                """,
                parameters,
                ("id", "path", "is_deleted"),
            )
        if row is None:
            row = self._one(
                """
                SELECT id, path, is_deleted
                FROM public.get_urls
                WHERE full_domain_id = %(domain_id)s
                  AND is_https = %(is_https)s
                  AND path_digest = %(path_digest)s
                """,
                parameters,
                ("id", "path", "is_deleted"),
            )
        url_id = _positive_id(row[0], "GET URL")
        stored_path = _required_text(row[1], "GET URL path")
        _require_matching_path(stored_path, path)
        self._revive("get_urls", url_id, row[2], label="GET URL")
        self._get_url_cache[cache_key] = (url_id, stored_path)
        return url_id

    def _ensure_post_url(
        self,
        url: str,
        *,
        request_content_type_id: int,
    ) -> int:
        canonical, scheme, apex, subdomain, path = _url_identity(url)
        apex_id = self._apex_id(apex, scheme=scheme)
        domain_id = self._full_domain_id(apex_id, subdomain=subdomain)
        is_https = scheme == "https"
        path_digest = _path_digest(path)
        cache_key = (
            domain_id,
            is_https,
            path_digest,
            request_content_type_id,
        )
        cached = self._post_url_cache.get(cache_key)
        if cached is not None:
            url_id, cached_path = cached
            _require_matching_path(cached_path, path)
            return url_id

        parameters = {
            "domain_id": domain_id,
            "is_https": is_https,
            "path_digest": path_digest,
            "path": path,
            "content_type_id": request_content_type_id,
            "url": canonical,
        }
        row = self._optional_one(
            """
            SELECT id, path, is_deleted
            FROM public.post_urls
            WHERE full_domain_id = %(domain_id)s
              AND is_https = %(is_https)s
              AND path_digest = %(path_digest)s
              AND request_content_type_code = %(content_type_id)s
            """,
            parameters,
            ("id", "path", "is_deleted"),
        )
        if row is None:
            row = self._optional_one(
                """
                INSERT INTO public.post_urls (
                    full_domain_id,
                    is_https,
                    path_digest,
                    path,
                    request_content_type_code,
                    original_url,
                    is_deleted
                )
                VALUES (
                    %(domain_id)s,
                    %(is_https)s,
                    %(path_digest)s,
                    %(path)s,
                    %(content_type_id)s,
                    %(url)s,
                    false
                )
                ON CONFLICT ON CONSTRAINT uq_post_urls_identity
                DO NOTHING
                RETURNING id, path, is_deleted
                """,
                parameters,
                ("id", "path", "is_deleted"),
            )
        if row is None:
            row = self._one(
                """
                SELECT id, path, is_deleted
                FROM public.post_urls
                WHERE full_domain_id = %(domain_id)s
                  AND is_https = %(is_https)s
                  AND path_digest = %(path_digest)s
                  AND request_content_type_code = %(content_type_id)s
                """,
                parameters,
                ("id", "path", "is_deleted"),
            )
        url_id = _positive_id(row[0], "POST URL")
        stored_path = _required_text(row[1], "POST URL path")
        _require_matching_path(stored_path, path)
        self._revive("post_urls", url_id, row[2], label="POST URL")
        self._post_url_cache[cache_key] = (url_id, stored_path)
        return url_id

    def _apex_id(self, apex: str, *, scheme: str) -> int:
        want_http = scheme == "http"
        want_https = scheme == "https"
        cached = self._apex_cache.get(apex)
        if cached is not None:
            apex_id, seen_http, seen_https = cached
            if (not want_http or seen_http) and (not want_https or seen_https):
                return apex_id
            row = self._one(
                """
                UPDATE public.apex_domains
                SET seen_http = seen_http OR %(seen_http)s,
                    seen_https = seen_https OR %(seen_https)s,
                    is_deleted = false,
                    updated_at = statement_timestamp()
                WHERE id = %(id)s
                RETURNING id, seen_http, seen_https, is_deleted
                """,
                {
                    "id": apex_id,
                    "seen_http": want_http,
                    "seen_https": want_https,
                },
                ("id", "seen_http", "seen_https", "is_deleted"),
            )
            return self._cache_apex_row(apex, row)

        parameters = {
            "apex": apex,
            "seen_http": want_http,
            "seen_https": want_https,
            "status": ApexDomainStatus.ACTIVE.code,
        }
        row = self._optional_one(
            """
            SELECT id, seen_http, seen_https, is_deleted
            FROM public.apex_domains
            WHERE apex_hostname = %(apex)s
            """,
            parameters,
            ("id", "seen_http", "seen_https", "is_deleted"),
        )
        if row is None:
            row = self._optional_one(
                """
                INSERT INTO public.apex_domains (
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
                    %(status)s,
                    %(seen_http)s,
                    %(seen_https)s,
                    0,
                    0,
                    0,
                    0,
                    false,
                    false
                )
                ON CONFLICT (apex_hostname)
                DO NOTHING
                RETURNING id, seen_http, seen_https, is_deleted
                """,
                parameters,
                ("id", "seen_http", "seen_https", "is_deleted"),
            )
        if row is None:
            row = self._one(
                """
                SELECT id, seen_http, seen_https, is_deleted
                FROM public.apex_domains
                WHERE apex_hostname = %(apex)s
                """,
                parameters,
                ("id", "seen_http", "seen_https", "is_deleted"),
            )
        apex_id, seen_http, seen_https, is_deleted = self._validated_apex_row(row)
        if (
            is_deleted
            or (want_http and not seen_http)
            or (want_https and not seen_https)
        ):
            row = self._one(
                """
                UPDATE public.apex_domains
                SET seen_http = seen_http OR %(seen_http)s,
                    seen_https = seen_https OR %(seen_https)s,
                    is_deleted = false,
                    updated_at = statement_timestamp()
                WHERE id = %(id)s
                RETURNING id, seen_http, seen_https, is_deleted
                """,
                {
                    "id": apex_id,
                    "seen_http": want_http,
                    "seen_https": want_https,
                },
                ("id", "seen_http", "seen_https", "is_deleted"),
            )
        return self._cache_apex_row(apex, row)

    def _full_domain_id(self, apex_id: int, *, subdomain: str | None) -> int:
        cache_key = (apex_id, subdomain)
        cached = self._full_domain_cache.get(cache_key)
        if cached is not None:
            return cached
        parameters = {"apex_id": apex_id, "subdomain": subdomain}
        row = self._optional_one(
            """
            SELECT id, is_deleted
            FROM public.full_domains
            WHERE apex_domain_id = %(apex_id)s
              AND subdomain IS NOT DISTINCT FROM %(subdomain)s
            """,
            parameters,
            ("id", "is_deleted"),
        )
        insert = """
            INSERT INTO public.full_domains (
                apex_domain_id,
                subdomain,
                is_deleted
            )
            VALUES (%(apex_id)s, %(subdomain)s, false)
            ON CONFLICT ON CONSTRAINT uq_full_domains_apex_subdomain
            DO NOTHING
            RETURNING id, is_deleted
            """
        if row is None:
            row = self._optional_one(
                insert,
                parameters,
                ("id", "is_deleted"),
            )
        if row is None:
            row = self._one(
                """
                SELECT id, is_deleted
                FROM public.full_domains
                WHERE apex_domain_id = %(apex_id)s
                  AND subdomain IS NOT DISTINCT FROM %(subdomain)s
                """,
                parameters,
                ("id", "is_deleted"),
            )
        domain_id = _positive_id(row[0], "full domain")
        self._revive("full_domains", domain_id, row[1], label="full domain")
        self._full_domain_cache[cache_key] = domain_id
        return domain_id

    def _content_type_id(self, content_type: str) -> int:
        normalized_content_type = normalize_persisted_content_type_identity(
            content_type
        )
        if normalized_content_type is None:
            raise ValueError("persisted Content-Type identity must not be empty")
        content_type = normalized_content_type
        cached = self._content_type_cache.get(content_type)
        if cached is not None:
            return cached
        parameters = {"name": content_type}
        row = self._optional_one(
            "SELECT id FROM public.content_type_codes WHERE name = %(name)s",
            parameters,
            ("id",),
        )
        if row is None:
            row = self._optional_one(
                """
                INSERT INTO public.content_type_codes (name)
                VALUES (%(name)s)
                ON CONFLICT (name)
                DO NOTHING
                RETURNING id
                """,
                parameters,
                ("id",),
            )
        if row is None:
            row = self._one(
                "SELECT id FROM public.content_type_codes WHERE name = %(name)s",
                parameters,
                ("id",),
            )
        content_type_id = _positive_id(row[0], "content type code")
        self._content_type_cache[content_type] = content_type_id
        return content_type_id

    @staticmethod
    def _validated_apex_row(
        row: tuple[object, ...],
    ) -> tuple[int, bool, bool, bool]:
        apex_id = _positive_id(row[0], "apex domain")
        if not all(isinstance(value, bool) for value in row[1:]):
            raise RuntimeError("apex domain flags are invalid")
        return apex_id, row[1], row[2], row[3]  # type: ignore[return-value]

    def _cache_apex_row(self, apex: str, row: tuple[object, ...]) -> int:
        apex_id, seen_http, seen_https, is_deleted = self._validated_apex_row(row)
        if is_deleted:
            raise RuntimeError("apex domain revival did not settle")
        self._apex_cache[apex] = (apex_id, seen_http, seen_https)
        return apex_id

    def _revive(
        self,
        table: str,
        row_id: int,
        is_deleted: object,
        *,
        label: str,
    ) -> None:
        if is_deleted is False:
            return
        if is_deleted is not True:
            raise RuntimeError(f"{label} deletion state is invalid")
        revived = self._one(
            f"UPDATE public.{table} SET is_deleted = false "
            "WHERE id = %(id)s RETURNING id",
            {"id": row_id},
            ("id",),
        )[0]
        if _positive_id(revived, label) != row_id:
            raise RuntimeError(f"{label} identity changed while reviving")

    def _store_artifact(self, data: bytes) -> int:
        content_key = artifact_content_key(data)
        content_key_text = str(content_key)
        size_bytes = len(data)
        lock_key = artifact_advisory_lock_key(content_key)
        self._one(
            "SELECT pg_advisory_xact_lock(%(key)s) AS locked",
            {"key": lock_key},
            ("locked",),
        )

        existing = self._optional_one(
            """
            SELECT
                artifact.id,
                artifact.is_deleted
            FROM public.artifacts AS artifact
            WHERE
                artifact.content_key = CAST(%(content_key)s AS uuid)
            FOR UPDATE OF artifact
            """,
            {"content_key": content_key_text},
            (
                "id",
                "is_deleted",
            ),
        )
        if existing is not None:
            artifact_id, is_deleted = existing
            artifact_id = _positive_id(artifact_id, "artifact")
            if is_deleted is True:
                revived = self._one(
                    """
                    UPDATE public.artifacts
                    SET is_deleted = false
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
                ORDER BY id DESC
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """,
                None,
                ("id", "written_bytes"),
            )
            if allocation is not None:
                candidate_offset = _nonnegative_int(
                    allocation[1],
                    "artifact offset",
                )
                if candidate_offset > self._packfile_max_bytes - size_bytes:
                    allocation = None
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
        new_end = checked_nonnegative_signed_int64_sum(
            offset,
            size_bytes,
            label="artifact byte range end",
        )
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
                content_key,
                is_deleted
            )
            SELECT
                id,
                %(offset)s,
                CAST(%(content_key)s AS uuid),
                false
            FROM claimed
            RETURNING id
            """,
            {
                "new_end": new_end,
                "file_id": file_id,
                "offset": offset,
                "content_key": content_key_text,
            },
            ("id",),
        )[0]
        return _positive_id(artifact_id, "artifact")

    def _artifact_storage(self) -> AllocatedArtifactStorage:
        if self._storage is None:
            storage = self._storage_factory()
            if not callable(getattr(storage, "write_allocated_bytes", None)):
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
    apex_domain_id: int,
) -> PostgresTransactionHelperStore:
    """Default local-packfile store factory used by production composition."""

    _ = limits
    settings = get_settings()
    return PostgresTransactionHelperStore(
        transaction,
        apex_domain_id=apex_domain_id,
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


def _path_digest(path: str) -> bytes:
    return hashlib.sha256(path.encode("utf-8")).digest()


def _required_text(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise RuntimeError(f"{label} is invalid")
    return value


def _require_matching_path(stored: str, requested: str) -> None:
    if stored != requested:
        raise UrlIdentityCollisionError(
            "URL path SHA-256 collision does not match persisted path text"
        )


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
    "PostgresTransactionHelperStore",
    "UrlIdentityCollisionError",
    "build_transaction_helper_store",
]
