"""Build per-call host environments from the application's one resource owner."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from aichiver.archive.artifacts.factory import build_artifact_storage
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.capture.request_cost import request_cost_for_url
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient, request_delay_seconds
from aichiver.infra.proxy_pool import parse_proxy_pool
from aichiver.packages.environment import ProductionRunEnvironment
from aichiver.packages.layout import PackageLayout
from aichiver.url_identity import extract_apex_domain


@dataclass(slots=True)
class HostResources:
    session_factory: Callable
    layout: PackageLayout
    http: DirectHttpClient
    browser: DirectBrowserClient
    storage: LocalArtifactStorage

    def close(self) -> None:
        try:
            self.browser.close()
        finally:
            self.http.close()


def build_host_resources(*, session_factory, layout, settings) -> HostResources:
    timeout = settings.default_request_timeout_seconds
    proxy_routes = parse_proxy_pool(settings.site_ai_authoring_proxy_pool_json.get_secret_value())
    return HostResources(
        session_factory, layout,
        DirectHttpClient(
            timeout_seconds=timeout,
            proxy_routes=proxy_routes,
            request_delay=request_delay_seconds,
        ),
        DirectBrowserClient(timeout_seconds=timeout, proxy_routes=proxy_routes),
        build_artifact_storage(settings),
    )


def build_apex_throttle(engine, settings) -> PostgresApexThrottle:
    return PostgresApexThrottle(
        engine=engine, windows=settings.crawl_apex_rate_limit_windows,
        lock_timeout_seconds=settings.crawl_apex_rate_limit_lock_timeout_seconds,
    )


def production_environment_factory(resources: HostResources, *, learning=None, throttle=None):
    """Return the Runtime's factory of one production environment per call."""

    reserve_http = None if throttle is None else apex_quota_reservation(throttle)

    def build(snapshot, runtime):
        return ProductionRunEnvironment(
            snapshot, runtime=runtime, session_factory=resources.session_factory,
            layout=resources.layout, http=resources.http, browser=resources.browser,
            storage=resources.storage,
            learning=learning, reserve_http=reserve_http,
            rate_limit_windows=None if throttle is None else throttle.windows,
        )

    return build


def apex_quota_reservation(throttle) -> Callable[[str, float | None], float | None]:
    """Reserve one request against its apex quota; return a retry delay when denied."""

    def reserve(url: str, deadline: float | None) -> float | None:
        return throttle.reserve(
            extract_apex_domain(url), cost=request_cost_for_url(url), deadline_monotonic=deadline,
        )

    return reserve


__all__ = [
    "HostResources", "apex_quota_reservation", "build_apex_throttle", "build_host_resources",
    "production_environment_factory",
]
