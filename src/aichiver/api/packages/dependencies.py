from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException, Request, Response

from aichiver.api.deps import app_resources
from aichiver.authoring.state import WorkflowConflict, WorkflowInvariantError, WorkflowNotFound
from aichiver.packages.console.service import SiteAiConsoleService
from aichiver.packages.source.contracts import PackageReleaseError
from aichiver.packages.source.repository import PackageRepositoryError


def disable_http_caching(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def console_service(request: Request) -> SiteAiConsoleService:
    return app_resources(request).console


@contextmanager
def console_errors() -> Iterator[None]:
    """Translate console and workflow failures at the HTTP boundary."""
    try:
        yield
    except (WorkflowNotFound, LookupError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (WorkflowConflict, WorkflowInvariantError, PackageReleaseError, PackageRepositoryError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


__all__ = ["console_errors", "console_service", "disable_http_caching"]
