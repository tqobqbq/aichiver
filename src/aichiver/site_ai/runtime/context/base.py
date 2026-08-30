"""Operation-local context values bound to one root database session."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from site_package_sdk import FetchedResponse

from aichiver.integer_limits import validate_signed_int32


class DatabaseSession:
    """Small convenience facade bound to the operation's root transaction."""

    __slots__ = ("_session",)

    def __init__(self, session: Session) -> None:
        if not isinstance(session, Session):
            raise TypeError("session must be a SQLAlchemy Session")
        self._session = session

    def execute(self, statement: object, parameters: object = None) -> object:
        executable = text(statement) if isinstance(statement, str) else statement
        return self._session.execute(executable, parameters)  # type: ignore[arg-type]

    def scalar(self, statement: object, parameters: object = None) -> object:
        executable = text(statement) if isinstance(statement, str) else statement
        return self._session.scalar(executable, parameters)  # type: ignore[arg-type]

    def scalars(self, statement: object, parameters: object = None) -> object:
        executable = text(statement) if isinstance(statement, str) else statement
        return self._session.scalars(executable, parameters)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class RouteIdentity:
    package_id: int
    apex_domain_id: int | None
    apex_hostname: str | None

    def __post_init__(self) -> None:
        validate_signed_int32(self.package_id, label="package_id")
        if self.apex_domain_id is None:
            if self.apex_hostname is not None and (
                not isinstance(self.apex_hostname, str) or not self.apex_hostname
            ):
                raise ValueError("unknown apex identity requires a hostname")
            return
        validate_signed_int32(self.apex_domain_id, label="apex_domain_id")
        if not isinstance(self.apex_hostname, str) or not self.apex_hostname:
            raise ValueError("apex identity requires a hostname")


@dataclass(slots=True)
class DirectRouteContext:
    package_id: int
    apex_domain_id: int | None
    apex_hostname: str | None
    db: DatabaseSession
    url_blacklist: object
    resources: Path


@dataclass(slots=True)
class DirectProcessUrlContext(DirectRouteContext):
    http: object
    browser: object
    archive: object
    learning: object
    urls: object
    periodic: object
    packages: object
    store_artifact: Callable[..., object]
    scratch: Path
    _stage_fetch_observation: Callable[[FetchedResponse], None] | None = field(
        repr=False,
    )
    _stage_fetch_failure: Callable[[str, BaseException], None] | None = field(
        repr=False,
    )

    def stage_fetch_observation(self, response: FetchedResponse) -> None:
        if type(response) is not FetchedResponse:
            raise TypeError("fetch observation must be FetchedResponse")
        if self._stage_fetch_observation is not None:
            self._stage_fetch_observation(response)

    def stage_fetch_failure(
        self,
        requested_url: str,
        failure: BaseException,
    ) -> None:
        if not isinstance(requested_url, str) or not requested_url:
            raise ValueError("fetch failure requested_url must be non-empty text")
        if not isinstance(failure, BaseException):
            raise TypeError("fetch failure must be an exception")
        if self._stage_fetch_failure is not None:
            self._stage_fetch_failure(requested_url, failure)


@dataclass(slots=True)
class DirectPeriodicContext(DirectProcessUrlContext):
    _for_apex: Callable[[int], DirectPeriodicContext] = field(repr=False)

    def for_apex(self, apex_id: int) -> DirectPeriodicContext:
        validate_signed_int32(apex_id, label="apex_id")
        return self._for_apex(apex_id)


@dataclass(slots=True)
class DirectFrontendActionContext(DirectProcessUrlContext):
    _for_apex: Callable[[int], DirectPeriodicContext] = field(repr=False)

    def for_apex(self, apex_id: int) -> DirectPeriodicContext:
        validate_signed_int32(apex_id, label="apex_id")
        return self._for_apex(apex_id)


@dataclass(slots=True)
class DirectLifecycleTrialContext(DirectFrontendActionContext):
    pass


@dataclass(slots=True)
class DirectLifecyclePrepareContext(DirectLifecycleTrialContext):
    pass


@dataclass(slots=True)
class DirectRenderContext(DirectRouteContext):
    archive: object


@dataclass(frozen=True, slots=True)
class DirectContextDependencies:
    session: Session
    http: object
    browser: object
    archive: object
    learning: object
    urls: object
    periodic: object
    url_blacklist: object
    packages: object
    store_artifact: Callable[..., object]
    scratch: Path
    resources_factory: Callable[[int], Path]
    apex_resolver: Callable[[int], RouteIdentity]
    stage_fetch_observation: Callable[[FetchedResponse], None] | None = None
    stage_fetch_failure: Callable[[str, BaseException], None] | None = None
    periodic_factory: Callable[[RouteIdentity], object] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.session, Session):
            raise TypeError("direct context requires a SQLAlchemy Session")
        if (
            not callable(self.store_artifact)
            or not callable(self.resources_factory)
            or not callable(self.apex_resolver)
        ):
            raise TypeError("direct context dependencies are incomplete")
        for name in ("predict_page", "predict_links_batch", "status_lineage"):
            if not callable(getattr(self.learning, name, None)):
                raise TypeError(f"direct context learning must define {name}()")
        for name in (
            "reserve",
            "cancel",
            "reserve_fast_feedback",
            "cancel_fast_feedback",
            "commit_fast_feedback",
        ):
            if hasattr(self.learning, name):
                raise TypeError(
                    f"package-facing learning must not expose host-private {name}"
                )
        for label, factory in (
            ("stage_fetch_observation", self.stage_fetch_observation),
            ("stage_fetch_failure", self.stage_fetch_failure),
            ("periodic_factory", self.periodic_factory),
        ):
            if factory is not None and not callable(factory):
                raise TypeError(f"{label} must be callable or None")
        scratch = Path(self.scratch).resolve()
        if not scratch.is_dir():
            raise ValueError("direct context scratch must be an existing directory")
        object.__setattr__(self, "scratch", scratch)


__all__ = [
    "DatabaseSession",
    "DirectContextDependencies",
    "DirectFrontendActionContext",
    "DirectLifecyclePrepareContext",
    "DirectLifecycleTrialContext",
    "DirectPeriodicContext",
    "DirectProcessUrlContext",
    "DirectRenderContext",
    "DirectRouteContext",
    "RouteIdentity",
]
