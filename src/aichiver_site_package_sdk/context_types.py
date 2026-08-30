from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Protocol

from .learning import LearningLineageSnapshot
from .results import ArchiveReadResult, ArchiveStoreResult, CaptureRef
from .state import (
    DiscoverySubmissionResult,
    FetchedResponse,
    FeatureVector,
    HtmlLinkReference,
    LearningPrediction,
    UrlCandidate,
    UrlScoreState,
    UrlSubmissionResult,
)


class DatabaseQuery(Protocol):
    def execute(self, statement: object, parameters: object = None) -> object: ...
    def scalar(self, statement: object, parameters: object = None) -> object: ...
    def scalars(self, statement: object, parameters: object = None) -> object: ...


class UrlBlacklistMatcher(Protocol):
    def matches(self, url: str) -> bool: ...


class PackageContext(Protocol):
    package_id: int
    url_blacklist: UrlBlacklistMatcher
    db: DatabaseQuery
    resources: Path


class RouteContext(PackageContext, Protocol):
    apex_domain_id: int | None
    apex_hostname: str | None


class Urls(Protocol):
    def submit(self, candidate: UrlCandidate) -> UrlSubmissionResult: ...
    def submit_many(
        self, candidates: Iterable[UrlCandidate]
    ) -> list[UrlSubmissionResult]: ...
    def submit_discovered_html(
        self,
        links: Iterable[HtmlLinkReference],
        *,
        source_page_score: int | None = None,
    ) -> DiscoverySubmissionResult: ...
    def get_states(self, url_ids: Iterable[int]) -> list[UrlScoreState]: ...
    def update_scores(
        self,
        url_id: int,
        *,
        expected_score_version: int,
        score: int,
        topic_score: int,
        one_hop_score: int | None,
        uncertainty: int,
    ) -> UrlScoreState: ...
    def suppress(self, url_id: int, reason: str) -> None: ...
    def unsuppress(self, url_id: int) -> None: ...


class Archive(Protocol):
    def store_response(self, response: FetchedResponse) -> CaptureRef: ...
    def store_response_if_changed(
        self,
        response: FetchedResponse,
    ) -> ArchiveStoreResult: ...
    def capture(self, url: str, **kwargs: object) -> CaptureRef: ...
    def read(self, *, url: str, capture: CaptureRef) -> ArchiveReadResult: ...


class HttpClient(Protocol):
    def get(self, url: str, **kwargs: object) -> FetchedResponse: ...
    def post(self, url: str, **kwargs: object) -> FetchedResponse: ...


class BrowserClient(Protocol):
    def fetch(self, url: str, **kwargs: object) -> FetchedResponse: ...


class Learning(Protocol):
    """Read-only prediction surface; mutable model controls stay host-private."""

    def predict_page(self, features: FeatureVector) -> LearningPrediction: ...
    def predict_links_batch(
        self,
        features: Iterable[FeatureVector],
    ) -> list[tuple[LearningPrediction, LearningPrediction]]: ...
    def status_lineage(self) -> LearningLineageSnapshot: ...


class PeriodicControl(Protocol):
    def register(
        self,
        name: str,
        interval_seconds: int,
        *,
        apex_id: int | None = None,
    ) -> object: ...
    def unregister(self, name: str, *, apex_id: int | None = None) -> None: ...
    def enable(
        self,
        name: str,
        *,
        apex_id: int | None = None,
        run_now: bool = True,
    ) -> object: ...
    def disable(self, name: str, *, apex_id: int | None = None) -> object: ...


class RouterModule(Protocol):
    def route(self, ctx: RouteContext, url: str) -> object: ...


class RoutedPackage(Protocol):
    canonical_url: str
    context: RouteContext
    router: RouterModule


class PackageRegistry(Protocol):
    def route_for_url(self, url: str) -> RoutedPackage: ...


class ApexContextFactory(Protocol):
    def for_apex(self, apex_id: int) -> object: ...


class ArtifactStore(Protocol):
    def __call__(self, *args: object, **kwargs: object) -> object: ...


class RenderContext(RouteContext, Protocol):
    archive: Archive


class PackageOperationContext(PackageContext, Protocol):
    apex_domain_id: int | None
    apex_hostname: str | None
    archive: Archive
    browser: BrowserClient
    http: HttpClient
    learning: Learning
    packages: PackageRegistry
    periodic: PeriodicControl
    urls: Urls
    scratch: object
    store_artifact: ArtifactStore


class ProcessUrlContext(PackageOperationContext, RouteContext, Protocol):
    apex_domain_id: int
    apex_hostname: str


class PeriodicContext(PackageOperationContext, ApexContextFactory, Protocol):
    apex_domain_id: int | None
    apex_hostname: str | None


class FrontendActionContext(PackageOperationContext, ApexContextFactory, Protocol):
    apex_domain_id: None
    apex_hostname: None


class LifecycleTrialContext(PackageOperationContext, ApexContextFactory, Protocol):
    pass


class LifecyclePrepareContext(LifecycleTrialContext, Protocol):
    pass


__all__ = [
    "Archive",
    "ApexContextFactory",
    "ArtifactStore",
    "BrowserClient",
    "DatabaseQuery",
    "FrontendActionContext",
    "HttpClient",
    "LifecyclePrepareContext",
    "LifecycleTrialContext",
    "Learning",
    "PackageContext",
    "PackageOperationContext",
    "PackageRegistry",
    "PeriodicContext",
    "PeriodicControl",
    "ProcessUrlContext",
    "RenderContext",
    "RouteContext",
    "RoutedPackage",
    "RouterModule",
    "UrlBlacklistMatcher",
    "Urls",
]
