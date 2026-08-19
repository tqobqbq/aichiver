"""Build operation-specific contexts from explicit runtime dependencies."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from aichiver.site_ai.runtime.context.base import (
    DatabaseSession,
    DirectContextDependencies,
    DirectFrontendActionContext,
    DirectLifecyclePrepareContext,
    DirectLifecycleTrialContext,
    DirectPeriodicContext,
    DirectProcessUrlContext,
    DirectRenderContext,
    DirectRouteContext,
    RouteIdentity,
)


class DirectContextFactory:
    def __init__(self, dependencies: DirectContextDependencies) -> None:
        if not isinstance(dependencies, DirectContextDependencies):
            raise TypeError("dependencies must be DirectContextDependencies")
        self.dependencies = dependencies
        self._db = DatabaseSession(dependencies.session)

    def route(self, identity: RouteIdentity) -> DirectRouteContext:
        return DirectRouteContext(
            package_id=identity.package_id,
            apex_domain_id=identity.apex_domain_id,
            apex_hostname=identity.apex_hostname,
            db=self._db,
            url_blacklist=self.dependencies.url_blacklist,
        )

    def process(self, identity: RouteIdentity) -> DirectProcessUrlContext:
        return DirectProcessUrlContext(**self._process_values(identity))

    def periodic(self, identity: RouteIdentity) -> DirectPeriodicContext:
        return DirectPeriodicContext(
            **self._process_values(identity),
            _for_apex=self._periodic_for_apex(identity.package_id),
        )

    def frontend_action(
        self,
        identity: RouteIdentity,
    ) -> DirectFrontendActionContext:
        return DirectFrontendActionContext(
            **self._process_values(identity),
            _for_apex=self._periodic_for_apex(identity.package_id),
        )

    def lifecycle_trial(
        self,
        identity: RouteIdentity,
    ) -> DirectLifecycleTrialContext:
        return DirectLifecycleTrialContext(
            **self._process_values(identity),
            _for_apex=self._periodic_for_apex(identity.package_id),
        )

    def lifecycle_prepare(
        self,
        identity: RouteIdentity,
    ) -> DirectLifecyclePrepareContext:
        return DirectLifecyclePrepareContext(
            **self._process_values(identity),
            _for_apex=self._periodic_for_apex(identity.package_id),
            frontend=self._frontend(identity),
        )

    def render(self, identity: RouteIdentity) -> DirectRenderContext:
        route = self.route(identity)
        return DirectRenderContext(
            package_id=route.package_id,
            apex_domain_id=route.apex_domain_id,
            apex_hostname=route.apex_hostname,
            db=route.db,
            url_blacklist=route.url_blacklist,
            archive=self.dependencies.archive,
        )

    def _process_values(self, identity: RouteIdentity) -> dict[str, Any]:
        return {
            "package_id": identity.package_id,
            "apex_domain_id": identity.apex_domain_id,
            "apex_hostname": identity.apex_hostname,
            "db": self._db,
            "url_blacklist": self.dependencies.url_blacklist,
            "http": self.dependencies.http,
            "browser": self.dependencies.browser,
            "archive": self.dependencies.archive,
            "urls": self.dependencies.urls,
            "periodic": self._periodic(identity),
            "packages": self.dependencies.packages,
            "store_artifact": self.dependencies.store_artifact,
            "scratch": self.dependencies.scratch,
            "_stage_fetch_observation": self.dependencies.stage_fetch_observation,
        }

    def _periodic(self, identity: RouteIdentity) -> object:
        factory = self.dependencies.periodic_factory
        return self.dependencies.periodic if factory is None else factory(identity)

    def _frontend(self, identity: RouteIdentity) -> object:
        factory = self.dependencies.frontend_factory
        return self.dependencies.frontend if factory is None else factory(identity)

    def _periodic_for_apex(
        self,
        package_id: int,
    ) -> Callable[[int], DirectPeriodicContext]:
        def resolve(apex_id: int) -> DirectPeriodicContext:
            observed = self.dependencies.apex_resolver(apex_id)
            identity = RouteIdentity(
                package_id=package_id,
                apex_domain_id=observed.apex_domain_id,
                apex_hostname=observed.apex_hostname,
            )
            return self.periodic(identity)

        return resolve


__all__ = ["DirectContextFactory"]
