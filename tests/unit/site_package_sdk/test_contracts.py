from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from site_package_sdk import (
    ArchiveReadResult,
    CaptureRef,
    DefaultSiteScript,
    FetchRequest,
    FetchedResponse,
    HookChain,
    HookContractError,
    ProcessUrlRequest,
    ProcessUrlResult,
    RenderResult,
    UrlCandidate,
    UrlSubmissionResult,
    UrlProcessState,
)
from aichiver_site_package_sdk.defaults.discovery import (
    decode_or_parse_hook,
    discover_links_hook,
)
from aichiver_site_package_sdk.defaults.fetch import fetch_url_hook


def _request() -> ProcessUrlRequest:
    return ProcessUrlRequest(
        url="https://example.com/path",
        url_id=7,
        apex_domain_id=3,
        apex_hostname="example.com",
    )


def test_process_request_uses_full_signed_database_id_domain() -> None:
    request = ProcessUrlRequest(
        url="https://example.com/",
        url_id=-(2**31),
        apex_domain_id=0,
        apex_hostname="example.com",
    )
    assert request.url_id == -(2**31)
    with pytest.raises(TypeError):
        replace(request, url_id=True)
    with pytest.raises(ValueError):
        replace(request, apex_domain_id=2**31)
    with pytest.raises(ValueError, match="canonical"):
        replace(request, url="HTTPS://EXAMPLE.COM")


def _response(*, body: bytes = b"body", content_type: str | None = "text/plain"):
    return FetchedResponse(
        requested_url="https://example.com/path",
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=body,
        status_code=200,
        content_type=content_type,
        final_url="https://example.com/final",
    )


def test_process_result_enforces_all_field_combinations() -> None:
    assert ProcessUrlResult.completed().outcome == "completed"
    assert ProcessUrlResult.skipped("not-target").outcome == "skipped"
    assert (
        ProcessUrlResult.deferred("rate-limit", retry_after_seconds=30).outcome
        == "deferred"
    )
    with pytest.raises(ValueError):
        ProcessUrlResult("completed", reason_code="wrong")
    with pytest.raises(ValueError):
        ProcessUrlResult("skipped", reason_code="valid", retry_after_seconds=1)
    with pytest.raises(TypeError):
        ProcessUrlResult.deferred("wait", retry_after_seconds=True)
    with pytest.raises(ValueError):
        ProcessUrlResult.deferred("wait", retry_after_seconds=86_401)


def test_capture_ref_public_codec_is_lossless_and_namespace_explicit() -> None:
    value = CaptureRef("post", 9_007_199_254_740_993)
    encoded = value.to_public_json()
    assert encoded == {"kind": "post", "id": "9007199254740993"}
    assert CaptureRef.from_public_json(encoded) == value
    for invalid in (1, "01", "+1", " 1", "1.0", "1e1"):
        with pytest.raises((TypeError, ValueError)):
            CaptureRef.from_public_json({"kind": "get", "id": invalid})


def test_fetched_response_with_content_preserves_content_type_for_none() -> None:
    original = _response(content_type="Text/HTML; Charset=utf-8")
    preserved = original.with_content(body=b"fixed")
    replaced = original.with_content(
        body=b"binary",
        content_type="application/octet-stream",
    )
    assert preserved.body == b"fixed"
    assert preserved.content_type == 'text/html; charset="utf-8"'
    assert replaced.content_type == "application/octet-stream"


@pytest.mark.parametrize(
    ("fetch_request", "expected_observations"),
    (
        (FetchRequest("https://example.com/path"), 1),
        (FetchRequest("https://other.example/resource"), 0),
        (
            FetchRequest(
                "https://example.com/path",
                method="POST",
                body=b"query",
                content_type="application/octet-stream",
            ),
            0,
        ),
    ),
)
def test_default_fetch_stages_only_the_selected_frontier_get(
    fetch_request: FetchRequest,
    expected_observations: int,
) -> None:
    class Http:
        @staticmethod
        def get(url: str, **_kwargs: object) -> FetchedResponse:
            return FetchedResponse(
                requested_url=url,
                request_method="GET",
                request_body=None,
                request_content_type=None,
                body=b"get",
                status_code=200,
                content_type="text/plain",
                final_url=url,
            )

        @staticmethod
        def post(url: str, **kwargs: object) -> FetchedResponse:
            return FetchedResponse(
                requested_url=url,
                request_method="POST",
                request_body=kwargs["body"],
                request_content_type=kwargs.get("content_type"),
                body=b"post",
                status_code=200,
                content_type="text/plain",
                final_url=url,
            )

    observations: list[FetchedResponse] = []
    context = SimpleNamespace(
        http=Http(),
        stage_fetch_observation=observations.append,
    )
    state = UrlProcessState(_request(), fetch_request=fetch_request)

    returned = fetch_url_hook(object(), context, state)

    assert returned is state
    assert state.response is not None
    assert len(observations) == expected_observations


def test_default_discovery_extracts_href_and_src_in_document_order_with_base() -> None:
    class Urls:
        def __init__(self) -> None:
            self.submitted: list[UrlCandidate] = []

        def submit_many(
            self, candidates: list[UrlCandidate]
        ) -> list[UrlSubmissionResult]:
            self.submitted = candidates
            return [
                UrlSubmissionResult("existing", candidate.url, url_id=index)
                for index, candidate in enumerate(candidates, start=1)
            ]

    urls = Urls()
    context = SimpleNamespace(urls=urls)
    response = FetchedResponse(
        requested_url="https://example.com/path",
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=(
            b'<html><head><base href="../assets/">'
            b'<link href="styles/site.css"></head><body>'
            b'<a href="article">Article</a>'
            b'<img src="images/hero.png">'
            b'<script src="/app.js"></script>'
            b'<iframe src="//embed.example/frame"></iframe>'
            b'<source src="media/video.mp4">'
            b'<video src="media/direct-video.mp4"></video>'
            b'<audio src="media/audio.mp3"></audio>'
            b'<track src="media/captions.vtt">'
            b'<embed src="documents/guide.pdf">'
            b'<area href="map/overview">'
            b'<a href="mailto:ignored@example.com">ignored</a>'
            b'<img src="data:image/gif;base64,ignored">'
            b"</body></html>"
        ),
        status_code=200,
        content_type="text/html; charset=utf-8",
        final_url="https://example.com/redirect/page.html",
    )
    state = UrlProcessState(_request(), response=response)

    decode_or_parse_hook(object(), context, state)
    returned = discover_links_hook(object(), context, state)

    assert returned is state
    assert [candidate.url for candidate in urls.submitted] == [
        "https://example.com/assets/styles/site.css",
        "https://example.com/assets/article",
        "https://example.com/assets/images/hero.png",
        "https://example.com/app.js",
        "https://embed.example/frame",
        "https://example.com/assets/media/video.mp4",
        "https://example.com/assets/media/direct-video.mp4",
        "https://example.com/assets/media/audio.mp3",
        "https://example.com/assets/media/captions.vtt",
        "https://example.com/assets/documents/guide.pdf",
        "https://example.com/assets/map/overview",
    ]
    assert state.submission_results == [
        UrlSubmissionResult("existing", candidate.url, url_id=index)
        for index, candidate in enumerate(urls.submitted, start=1)
    ]


def test_default_discovery_deduplicates_canonical_urls_before_batch_limit() -> None:
    class Urls:
        submitted: list[UrlCandidate] = []

        def submit_many(
            self, candidates: list[UrlCandidate]
        ) -> list[UrlSubmissionResult]:
            self.submitted = candidates
            return [
                UrlSubmissionResult("inserted", candidate.url, url_id=index)
                for index, candidate in enumerate(candidates, start=1)
            ]

    urls = Urls()
    repeated = b"".join(
        b'<a href="https://EXAMPLE.com:443/path#fragment">same</a>'
        for _index in range(1_025)
    )
    response = FetchedResponse(
        requested_url="https://example.com/path",
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=b"<html><body>" + repeated + b"</body></html>",
        status_code=200,
        content_type="text/html; charset=utf-8",
        final_url="https://example.com/path",
    )
    state = UrlProcessState(_request(), response=response)

    decode_or_parse_hook(object(), SimpleNamespace(urls=urls), state)
    discover_links_hook(object(), SimpleNamespace(urls=urls), state)

    assert urls.submitted == [UrlCandidate("https://example.com/path")]
    assert state.submission_results == [
        UrlSubmissionResult("inserted", "https://example.com/path", url_id=1)
    ]


def test_render_result_has_explicit_http_semantics() -> None:
    result = RenderResult.html("<h1>x</h1>")
    assert result.body == b"<h1>x</h1>"
    assert result.media_type == 'text/html; charset="utf-8"'
    with pytest.raises(ValueError):
        RenderResult(b"redirect", "text/plain", 302)
    with pytest.raises(ValueError):
        RenderResult(b"not empty", "text/plain", 204)
    assert RenderResult.empty(status_code=404).status_code == 404


def test_each_default_handler_gets_an_independent_chain() -> None:
    first = DefaultSiteScript()
    second = DefaultSiteScript()
    first.process_hooks.remove("learning-metrics")
    assert "learning-metrics" not in first.process_hooks.ids
    assert "learning-metrics" in second.process_hooks.ids


def test_hook_chain_freezes_on_first_execution() -> None:
    def done(script, ctx, state):
        del script, ctx
        return state

    chain = HookChain([("done", done)])
    script = DefaultSiteScript()
    script.process_hooks = chain

    class Context:
        pass

    assert script.process_url(Context(), _request()) == ProcessUrlResult.completed()
    assert chain.frozen is True
    with pytest.raises(HookContractError):
        chain.remove("done")


def test_hook_state_replacement_cannot_change_operation_identity() -> None:
    def corrupt(script, ctx, state):
        del script, ctx
        changed = replace(state.request, url_id=8)
        return UrlProcessState(changed)

    script = DefaultSiteScript()
    script.process_hooks = HookChain([("corrupt", corrupt)])
    with pytest.raises(HookContractError, match="identity"):
        script.process_url(object(), _request())


def test_hook_none_and_completed_short_circuit_are_contract_errors() -> None:
    for returned in (None, ProcessUrlResult.completed()):
        script = DefaultSiteScript()
        script.process_hooks = HookChain(
            [("invalid", lambda script, ctx, state, value=returned: value)]
        )
        with pytest.raises(HookContractError):
            script.process_url(object(), _request())


def test_default_render_always_returns_saved_representation_as_200() -> None:
    class Archive:
        def read(self, *, url, capture):
            assert url == "https://example.com/path"
            assert capture == CaptureRef("get", 11)
            return ArchiveReadResult(
                body=b"saved",
                content_type="application/octet-stream",
                status_code=204,
                final_url="https://example.com/final",
            )

    class Context:
        archive = Archive()

    result = DefaultSiteScript().render(
        Context(),
        "https://example.com/path",
        CaptureRef("get", 11),
    )
    assert result == RenderResult(b"saved", "application/octet-stream", 200)
