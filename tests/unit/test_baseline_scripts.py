from pathlib import Path


def test_requests_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "requests_baseline.py").exists()


def test_playwright_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "playwright_baseline.py").exists()


def test_playwright_baseline_transport_accepts_only_typed_plain_get(monkeypatch) -> None:
    from types import SimpleNamespace

    import pytest

    import scripts.domain.playwright_baseline as playwright_baseline
    from scripts.system.script_base import ScriptRequestSpec

    urls: list[str] = []
    monkeypatch.setattr(
        playwright_baseline,
        "execute_browser_get",
        lambda url: urls.append(url) or SimpleNamespace(
            request_url=url,
            final_url="https://example.com/final",
        ),
    )
    script = playwright_baseline.PlaywrightBaselineScript()

    result = script.request_transport(
        ScriptRequestSpec(method="get", url="https://example.com/")
    )

    assert result.final_url == "https://example.com/final"
    assert urls == ["https://example.com/"]

    with pytest.raises(ValueError, match="GET only"):
        script.fetch(
            "https://example.com/",
            request_method="post",
            request_body=b"payload",
            request_content_type="application/octet-stream",
        )
    with pytest.raises(ValueError, match="request options"):
        script.request_transport(
            ScriptRequestSpec(
                method="get",
                url="https://example.com/",
                extra={"headers": {"X-Test": "yes"}},
            )
        )


def test_platform_browser_transport_validates_initial_and_final_urls(monkeypatch) -> None:
    from types import SimpleNamespace

    from webarchiver.capture import network_policy, playwright_capture
    from webarchiver.script_runtime.request_transport import execute_browser_get

    validated: list[str] = []
    monkeypatch.setattr(network_policy, "require_public_http_url", validated.append)
    monkeypatch.setattr(
        playwright_capture,
        "capture_with_playwright",
        lambda url, **kwargs: SimpleNamespace(
            request_url=url,
            final_url="https://example.com/final",
            kwargs=kwargs,
        ),
    )

    result = execute_browser_get("https://example.com/")

    assert validated == ["https://example.com/", "https://example.com/final"]
    assert result.kwargs == {"url_validator": network_policy.require_public_http_url}


def test_post_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "post_baseline.py").exists()


def test_post_baseline_uses_the_single_site_script_contract_without_codec_storage() -> None:
    from scripts.system.post_script_base import PostBaselineCrawlerScript
    from scripts.system.site_script_base import SiteScript

    assert issubclass(PostBaselineCrawlerScript, SiteScript)
    assert PostBaselineCrawlerScript.codec_records is False


def test_all_route_modules_expose_kind_aware_render_capture() -> None:
    root = Path(__file__).resolve().parents[2]
    modules = [
        root / "scripts" / "site_packages" / "0" / "0.py",
        root / "scripts" / "system" / "post_script_base.py",
        root / "scripts" / "domain" / "requests_baseline.py",
        root / "scripts" / "domain" / "playwright_baseline.py",
        root / "scripts" / "domain" / "post_baseline.py",
        root / "scripts" / "domain" / "example_com.py",
    ]

    for module in modules:
        assert "render_capture = _SCRIPT.render_capture" in module.read_text(), module


def test_generated_style_script_record_keeps_content_without_implicit_artifact_ref() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.capture.base import CaptureResult

    class GeneratedStyleScript(BaselineCrawlerScript):
        codec_records = True
        extraction_schema = {"record_type": "article", "fields": [], "key_fields": []}
        generated_spec_save_policy = {"useful_information": ["article body"], "template_noise": ["nav"]}

    html = "<html><body><nav>Home Menu</nav><main><h1>Title</h1><p>Useful body text here.</p></main></body></html>"
    record = GeneratedStyleScript().site_ai_record_view(
        script_id=7,
        url="https://example.com/a",
        artifact_id=11,
        capture_result=CaptureResult(
            request_url="https://example.com/a",
            final_url="https://example.com/a",
            status_code=200,
            content_type="text/html",
            raw_bytes=html.encode("utf-8"),
            html=html,
        ),
    )

    assert record is not None
    assert "Useful body text here." in record["body"]
    assert "Home Menu" in record["body"]
    assert "artifact_refs" not in record


def test_codec_capture_stores_only_the_source_response_by_default() -> None:
    from types import SimpleNamespace

    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.capture.base import CaptureResult

    class FakeDb:
        def __init__(self) -> None:
            self.rows: list[object] = []

        def add(self, row: object) -> None:
            self.rows.append(row)

        def flush(self) -> None:
            for index, row in enumerate(self.rows, start=1):
                if getattr(row, "id", None) is None:
                    row.id = index

    class FakeContext:
        def __init__(self) -> None:
            self.db = FakeDb()
            self.script_id = 7
            self.artifacts: list[bytes] = []

        def get_or_create_url(self, _url: str):
            return SimpleNamespace(id=13)

        def store_artifact(self, data: bytes, _content_type: str | None):
            self.artifacts.append(data)
            return SimpleNamespace(id=17)

    class Script(BaselineCrawlerScript):
        codec_records = True

        def site_ai_record_view(self, **_kwargs):
            return None

    html = "<html><body><main>complete record content</main></body></html>"
    context = FakeContext()
    Script()._persist_capture(
        context,
        "https://example.com/a",
        CaptureResult(
            request_url="https://example.com/a",
            final_url="https://example.com/a",
            status_code=200,
            content_type="text/html",
            raw_bytes=html.encode("utf-8"),
            html=html,
        ),
    )

    assert context.artifacts == [html.encode("utf-8")]


def test_baseline_render_returns_no_capture_result_for_unknown_url() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.db.session import Base

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    db = Session()
    try:
        result = BaselineCrawlerScript().render("https://example.com/missing", db=db)
        assert result.html
        assert result.record_keys == []
        assert result.warnings == ["no_capture_for_url"]
    finally:
        db.close()
        engine.dispose()


def test_baseline_render_uses_canonical_get_identity_without_crossing_ports() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.db.models import CrawlerScript, GetCapture
    from webarchiver.db.session import Base
    from webarchiver.storage.shared import get_or_create_url

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(CrawlerScript(id=7, script_path="scripts/domain/test.py"))
        implicit = get_or_create_url(
            db,
            "https://example.com/implicit?page=1",
        )
        explicit_default = get_or_create_url(
            db,
            "https://example.com:443/explicit?page=1",
        )
        default_port = get_or_create_url(db, "https://example.com/isolated")
        get_or_create_url(db, "https://example.com:8443/isolated")
        db.add_all(
            [
                GetCapture(
                    url_id=implicit.id,
                    script_id=7,
                    artifact_id=None,
                ),
                GetCapture(
                    url_id=explicit_default.id,
                    script_id=7,
                    artifact_id=None,
                ),
                GetCapture(
                    url_id=default_port.id,
                    script_id=7,
                    artifact_id=None,
                ),
            ]
        )
        db.commit()

        implicit_result = BaselineCrawlerScript().render(
            "https://EXAMPLE.com:443/implicit?page=1",
            db=db,
        )
        explicit_result = BaselineCrawlerScript().render(
            "https://example.com/explicit?page=1",
            db=db,
        )
        alternate_port_result = BaselineCrawlerScript().render(
            "https://example.com:8443/isolated",
            db=db,
        )

        assert "Artifact not found." in implicit_result.html
        assert implicit_result.warnings == []
        assert "Artifact not found." in explicit_result.html
        assert explicit_result.warnings == []
        assert alternate_port_result.warnings == ["no_capture_for_url"]

    engine.dispose()


def test_baseline_render_rejects_userinfo_during_url_lookup() -> None:
    import pytest
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.db.session import Base

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        with pytest.raises(ValueError, match="userinfo"):
            BaselineCrawlerScript().render(
                "https://user:secret@example.com/private",
                db=db,
            )

    engine.dispose()


def _ingesting_script(script=None):
    import random

    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.candidate_discovery.config import policy_from_json
    from webarchiver.candidate_discovery.pipeline import DiscoveredUrlIngestor

    class _FixedRandom(random.Random):
        def random(self) -> float:
            return 0.0

    policy = policy_from_json(
        {
            "version": "test",
            "admit_threshold": 10,
            "admit_floor": 1,
            "fast_feedback_probabilities": {
                "existing_unfetched": 0.0,
                "new": 0.0,
                "existing_fetched": 0.0,
            },
        }
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0))
    script = script or BaselineCrawlerScript()
    script._discovered_url_ingestor = lambda: ingestor
    return script


class _IngestContext:
    db = None

    def __init__(self) -> None:
        self.urls: list[str] = []

    def ingest_discovered_url(
        self,
        url: str,
        *,
        score: int,
        topic_score: int,
        uncertainty: int,
    ):
        from webarchiver.candidate_discovery.types import DiscoveredUrlStage

        _ = score, topic_score, uncertainty
        self.urls.append(url)
        return DiscoveredUrlStage(True, url, len(self.urls))

    def get_or_create_apex_domain(self, url: str):
        from types import SimpleNamespace

        return SimpleNamespace(id=1, status="active")


def test_baseline_discovered_url_ingest_skips_non_http_urls() -> None:
    ctx = _IngestContext()
    html = """
    <a href="/ok">ok</a>
    <a href="#section">anchor</a>
    <a href="mailto:test@example.com">mail</a>
    <a href="tel:123">phone</a>
    <script src="javascript:alert(1)"></script>
    """

    discovered = _ingesting_script()._record_discovered_urls(
        ctx,
        source_url="https://example.com/page",
        html=html,
    )

    assert ctx.urls == ["https://example.com/ok"]
    assert [item["url"] for item in discovered] == ["https://example.com/ok"]


def test_baseline_discovered_url_ingest_reuses_preparsed_document(monkeypatch) -> None:
    from webarchiver.parsing.html import parse_html

    html = '<main><a href="/topic">topic</a></main>'
    document = parse_html(html)

    def unexpected_parse(_html: str):
        raise AssertionError("discovery reparsed an already parsed document")

    monkeypatch.setattr("webarchiver.parsing.html.parse_html", unexpected_parse)
    discovered = _ingesting_script()._record_discovered_urls(
        _IngestContext(),
        source_url="https://example.com/page",
        html=html,
        document=document,
    )

    assert [item["url"] for item in discovered] == ["https://example.com/topic"]


def test_baseline_ingests_playwright_network_urls_as_routed_crawl_candidates() -> None:
    from webarchiver.capture.base import CaptureResult

    capture_result = CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        metadata={
            "route_discovered_urls": [
                "https://cdn.example.com/page",
                "data:image/png;base64,abc",
                "https://cdn.example.com/page",
            ]
        },
    )
    ctx = _IngestContext()

    discovered = _ingesting_script()._record_network_discovered_urls(ctx, capture_result, source_page_score=50)

    assert ctx.urls == ["https://cdn.example.com/page"]
    assert [item["url"] for item in discovered] == ["https://cdn.example.com/page"]
    assert discovered[0]["source_attr"] == "network"
    assert discovered[0]["source_selector"] == "playwright"
    assert discovered[0]["admission"] == "score-threshold"


def test_baseline_discovered_url_preview_includes_topic_scores() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.scoring.topic_profile import TopicProfile, TopicSeedUrl

    class ScriptWithProfile(BaselineCrawlerScript):
        def _load_topic_profile_or_none(self, db=None):
            return TopicProfile(
                canonical_name="Maria-sama ga Miteru",
                aliases=("マリみて",),
                transliterations=(),
                negative_terms=(),
                seed_urls=(TopicSeedUrl("https://example.com/topic"),),
                approved_terms=(),
            )

    html = """
    <main>
      <p>Article context about マリみて.</p>
      <a href="/topic/maria">マリみて archive</a>
    </main>
    """

    discovered = _ingesting_script(ScriptWithProfile())._record_discovered_urls(
        _IngestContext(),
        source_url="https://example.com/page",
        html=html,
    )

    assert [item["url"] for item in discovered] == ["https://example.com/topic/maria"]
    assert discovered[0]["admission"] == "score-threshold"
    assert discovered[0]["topic_score"] >= 70
    assert discovered[0]["ml_confidence"] == 0.0
    assert discovered[0]["uncertainty_score"] == 100
    assert discovered[0]["priority_score"] >= 70


def test_baseline_records_playwright_network_urls_without_persisting_response_bodies() -> None:
    from webarchiver.capture.base import CaptureResult

    capture_result = CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        metadata={
            "route_discovered_urls": ["https://cdn.example.com/page"],
        },
    )
    ctx = _IngestContext()

    _ingesting_script()._record_network_discovered_urls(ctx, capture_result, source_page_score=50)

    assert ctx.urls == ["https://cdn.example.com/page"]


def test_baseline_capture_fetches_network_resource_again_without_pending_cache(monkeypatch) -> None:
    from types import SimpleNamespace

    from scripts.system.baseline_script_base import BaselineCrawlerScript

    class FakeDb:
        def __init__(self) -> None:
            self.added: list[object] = []
            self.next_id = 100
            self.committed = False

        def add(self, row) -> None:
            self.added.append(row)

        def flush(self) -> None:
            for row in self.added:
                if getattr(row, "id", None) is None:
                    row.id = self.next_id
                    self.next_id += 1

        def commit(self) -> None:
            self.committed = True

        def close(self) -> None:
            pass

    class FakeSessionFactory:
        def __init__(self) -> None:
            self.db = FakeDb()

        def __call__(self):
            return self.db

    class FakeContext:
        artifact_bytes: bytes | None = None

        def __init__(self, db, script_id: int) -> None:
            self.db = db
            self.script_id = script_id

        def get_or_create_url(self, url: str, method_name: str = "get"):
            return SimpleNamespace(id=12)

        def store_artifact(self, data: bytes, content_type: str | None):
            FakeContext.artifact_bytes = data
            return SimpleNamespace(id=34)

        def record_trial(self, **kwargs) -> None:
            self.trial = kwargs

        def get_or_create_full_domain(self, url: str):
            return SimpleNamespace(id=1)

        def get_or_create_apex_domain(self, url: str):
            return SimpleNamespace(id=2, crawl_count=0, success_count=0, failure_count=0)

    session_factory = FakeSessionFactory()
    monkeypatch.setattr("scripts.system.baseline_script_base.SessionLocal", session_factory)
    monkeypatch.setattr("scripts.system.baseline_script_base.ScriptContext", FakeContext)
    monkeypatch.setattr(
        "webarchiver.capture.network_policy.require_public_http_url",
        lambda _url: None,
    )
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.request_url",
        lambda url, **_kwargs: SimpleNamespace(
            raw_bytes=b"console.log('refetched')",
            html=None,
            text_content=None,
            content_type="application/javascript",
            status_code=200,
            final_url=url,
            request_url=url,
            metadata={},
        ),
    )
    result = BaselineCrawlerScript().capture_url(9, "https://cdn.example.com/app.js")

    assert result.kind == "get"
    assert result.result["artifact_id"] == 34
    assert FakeContext.artifact_bytes == b"console.log('refetched')"
    assert session_factory.db.committed is True


def test_standard_capture_discovery_policy_controls_all_frontier_side_effects(monkeypatch) -> None:
    from types import SimpleNamespace

    import scripts.system.baseline_script_base as baseline_module
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
    from webarchiver.capture.base import CaptureResult
    from webarchiver.script_runtime.binding import RecordedCapture, ScriptRuntime, bind_runtime

    class FakeDb:
        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            pass

    class FakeUrlPool:
        def flush(self, db):
            return {}

        def invalidate(self, url: str) -> None:
            pass

    class FakeContext:
        def __init__(self, db, script_id: int) -> None:
            self.db = db
            self.script_id = script_id

        def record_trial(self, **kwargs) -> None:
            pass

        def get_or_create_full_domain(self, url: str):
            return SimpleNamespace(id=1)

        def get_or_create_apex_domain(self, url: str):
            return SimpleNamespace(
                id=2,
                crawl_count=0,
                success_count=0,
                failure_count=0,
            )

    discovered_urls: list[str] = []
    capture_results: list[CaptureResult] = []

    class Script(BaselineCrawlerScript):
        def fetch(self, url: str, *, db=None, **kwargs):
            html = '<html><body><a href="/child">child</a></body></html>'
            capture_result = CaptureResult(
                request_url=url,
                final_url=url,
                status_code=200,
                content_type="text/html",
                html=html,
                raw_bytes=html.encode(),
                metadata={},
            )
            capture_results.append(capture_result)
            return capture_result

        def store_capture(self, ctx, url, capture_result, *, request_spec=None):
            assert capture_result.raw_bytes is not None
            return RecordedCapture(
                kind="get",
                id=1,
                result={"capture_kind": "get", "capture_id": 1},
            )

        def discover_urls(
            self,
            ctx,
            url,
            capture_result,
            *,
            page_topic_score=0,
            document=None,
        ):
            assert document is not None
            child = "https://example.com/child"
            discovered_urls.append(child)
            FAST_LANE.push(321)
            return [{"url": child, "topic_score": 50}]

        def _load_topic_profile_or_none(self, db=None):
            return None

        def _record_url_capture_state(self, *args, **kwargs) -> None:
            pass

    monkeypatch.setattr(baseline_module, "ScriptContext", FakeContext)
    monkeypatch.setattr(baseline_module, "score_topic_page", lambda *_args: 50)
    FAST_LANE.clear()
    db = FakeDb()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/test.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=FakeUrlPool(),
    )

    with bind_runtime(runtime):
        enabled = Script().standard_capture("https://example.com/", script_id=7)

    assert enabled.result["discovered_count"] == 1
    assert capture_results[0].raw_bytes is None
    assert discovered_urls == ["https://example.com/child"]
    assert FAST_LANE.pop() == 321

    discovered_urls.clear()
    runtime.discovery_enabled = False
    with bind_runtime(runtime):
        disabled = Script().standard_capture("https://example.com/", script_id=7)

    assert disabled.result["discovered_count"] == 0
    assert capture_results[1].raw_bytes is None
    assert discovered_urls == []
    assert FAST_LANE.pop() is None
