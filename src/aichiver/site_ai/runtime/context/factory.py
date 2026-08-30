"""Build operation-specific contexts from explicit runtime dependencies."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import stat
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
            resources=self._resources(identity.package_id),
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
        )

    def render(self, identity: RouteIdentity) -> DirectRenderContext:
        route = self.route(identity)
        return DirectRenderContext(
            package_id=route.package_id,
            apex_domain_id=route.apex_domain_id,
            apex_hostname=route.apex_hostname,
            db=route.db,
            url_blacklist=route.url_blacklist,
            resources=route.resources,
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
            "learning": self.dependencies.learning,
            "urls": self.dependencies.urls,
            "periodic": self._periodic(identity),
            "packages": self.dependencies.packages,
            "store_artifact": self.dependencies.store_artifact,
            "scratch": self.dependencies.scratch,
            "resources": self._resources(identity.package_id),
            "_stage_fetch_observation": self.dependencies.stage_fetch_observation,
            "_stage_fetch_failure": self.dependencies.stage_fetch_failure,
        }

    def _resources(self, package_id: int) -> Path:
        # Keep the lexical package-owned state path.  Resolving it would silently
        # bless a replaced symlink and make a package write outside its own root.
        resources = Path(
            self.dependencies.resources_factory(package_id)
        ).expanduser().absolute()
        try:
            metadata = resources.lstat()
        except OSError as exc:
            raise ValueError("package resources must be an existing directory") from exc
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("package resources must be an existing directory")
        return resources

    def _periodic(self, identity: RouteIdentity) -> object:
        factory = self.dependencies.periodic_factory
        return self.dependencies.periodic if factory is None else factory(identity)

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
