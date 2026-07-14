from __future__ import annotations

import inspect
from dataclasses import replace
from typing import Iterable

from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.binding import ScriptRuntime, bind_runtime
from webarchiver.script_runtime.contracts import SubmitUrlResult, UrlDecision, UrlState


class RoutedUrlGateway:
    def __init__(self, runtime: ScriptRuntime) -> None:
        self.runtime = runtime

    def submit(
        self,
        url: str,
        *,
        source_url: str | None = None,
        relation: str | None = None,
        score: int | None = None,
        topic_score: int | None = None,
        uncertainty: int | None = None,
        require_id: bool = False,
    ) -> SubmitUrlResult:
        route_script_id = 0
        try:
            routed = self.runtime.route_resolver.resolve(self.runtime.db, url)
            route_script_id = routed.route_script_id
            child = self.runtime.child(
                script_id=routed.script_id,
                script_path=str(routed.script_path),
                action="receive",
                url=url,
            )
            receive = getattr(routed.module, "receive_url", None)
            if not callable(receive):
                raise RuntimeError("routed script must define receive_url")
            with bind_runtime(child):
                raw_decision = _call_with_supported_kwargs(
                    receive,
                    url,
                    apex=extract_apex_domain(url),
                    source_url=source_url,
                    relation=relation,
                )
            decision = UrlDecision.coerce(raw_decision, url=url)
            if not decision.accepted:
                return SubmitUrlResult(
                    decision=decision,
                    route_script_id=routed.route_script_id,
                    routed_script_path=str(routed.script_path),
                )
            if extract_apex_domain(decision.canonical_url) != extract_apex_domain(url):
                raise ValueError("receive_url cannot canonicalize across apex domains")
            url_id = self.runtime.url_pool.submit(
                self.runtime.db,
                decision.canonical_url,
                score=score,
                topic_score=topic_score,
                uncertainty=uncertainty,
            )
            if require_id and url_id is None:
                key = _identity(decision.canonical_url)
                url_id = self.runtime.url_pool.flush(self.runtime.db).get(key)
            return SubmitUrlResult(
                decision=decision,
                route_script_id=routed.route_script_id,
                routed_script_path=str(routed.script_path),
                url_id=url_id,
            )
        except Exception as exc:
            return SubmitUrlResult(
                decision=UrlDecision.reject(url, reason="route_error"),
                route_script_id=route_script_id,
                error=f"{type(exc).__name__}: {exc}",
            )

    def submit_many(self, urls: Iterable[str], **kwargs: object) -> list[SubmitUrlResult]:
        results = [self.submit(url, **kwargs) for url in urls]
        ids = self.runtime.url_pool.flush(self.runtime.db)
        return [
            replace(result, url_id=ids.get(_identity(result.decision.canonical_url)))
            if result.accepted and result.url_id is None
            else result
            for result in results
        ]

    def lookup(self, url: str) -> UrlState | None:
        return self.runtime.url_pool.lookup(self.runtime.db, url)

    def flush(self) -> dict[tuple[str, str, str], int]:
        return self.runtime.url_pool.flush(self.runtime.db)

    def dispatch_capture(self, url: str, **kwargs: object) -> object:
        routed = self.runtime.route_resolver.resolve(self.runtime.db, url)
        child = self.runtime.child(
            script_id=routed.script_id,
            script_path=str(routed.script_path),
            action="capture",
            url=url,
        )
        capture = getattr(routed.module, "capture_url", None)
        if not callable(capture):
            raise RuntimeError("routed script must define capture_url")
        with bind_runtime(child):
            return capture(script_id=routed.script_id, url=url, **kwargs)

    def dispatch_render(self, url: str, **kwargs: object):
        routed = self.runtime.route_resolver.resolve(self.runtime.db, url)
        child = self.runtime.child(
            script_id=routed.script_id,
            script_path=str(routed.script_path),
            action="render",
            url=url,
        )
        render = getattr(routed.module, "render_url", None)
        if not callable(render):
            raise RuntimeError("routed script must define render_url")
        with bind_runtime(child):
            return _call_with_supported_kwargs(render, url, db=self.runtime.db, **kwargs)


def _call_with_supported_kwargs(fn, *args, **kwargs):
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    accepted = {key: value for key, value in kwargs.items() if key in parameters}
    return fn(*args, **accepted)


def _identity(url: str) -> tuple[str, str, str]:
    from webarchiver.storage.shared import persisted_url_identity

    return persisted_url_identity(url)


__all__ = ["RoutedUrlGateway"]
