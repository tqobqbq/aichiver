from pathlib import Path
import json


def test_requests_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "requests_baseline.py").exists()


def test_playwright_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "playwright_baseline.py").exists()


def test_post_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "post_baseline.py").exists()


def test_baseline_capture_constructors_use_current_capture_schema() -> None:
    root = Path(__file__).resolve().parents[2]

    assert "GetCapture(\n                url_id=url_row.id" in (
        root / "scripts" / "system" / "baseline_script_base.py"
    ).read_text()
    assert "PostCapture(\n                url_id=request_url_row.id" in (
        root / "scripts" / "system" / "post_script_base.py"
    ).read_text()


def test_generated_style_script_artifact_payload_keeps_useful_text_not_template_html() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.capture.base import CaptureResult

    class GeneratedStyleScript(BaselineCrawlerScript):
        save_useful_information_only = True
        extraction_schema = {"record_type": "article", "fields": [], "key_fields": []}
        generated_spec_save_policy = {"useful_information": ["article body"], "template_noise": ["nav"]}

    html = "<html><body><nav>Home Menu</nav><main><h1>Title</h1><p>Useful body text here.</p></main></body></html>"
    payload_bytes, content_type, processor_script_id = GeneratedStyleScript().artifact_payload(
        script_id=17,
        url="https://example.com/a",
        capture_result=CaptureResult(
            request_url="https://example.com/a",
            final_url="https://example.com/a",
            status_code=200,
            content_type="text/html",
            raw_bytes=html.encode("utf-8"),
            html=html,
        ),
    )

    payload = json.loads(payload_bytes.decode("utf-8"))
    assert content_type.startswith("application/json")
    assert processor_script_id == 17
    assert "Useful body text here." in payload["useful_text"]
    assert "Home Menu" not in payload["useful_text"]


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


def test_baseline_discovered_url_ingest_skips_non_http_urls() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript

    class FakeContext:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def ingest_discovered_url(self, url: str, method_name: str = "get"):
            self.urls.append(url)
            from types import SimpleNamespace

            return SimpleNamespace(id=len(self.urls))

    ctx = FakeContext()
    html = """
    <a href="/ok">ok</a>
    <a href="#section">anchor</a>
    <a href="mailto:test@example.com">mail</a>
    <a href="tel:123">phone</a>
    <script src="javascript:alert(1)"></script>
    """

    discovered = BaselineCrawlerScript()._record_discovered_urls(
        ctx,
        capture_id=1,
        source_url="https://example.com/page",
        html=html,
    )

    assert ctx.urls == ["https://example.com/ok"]
    assert [item["url"] for item in discovered] == ["https://example.com/ok"]


def test_baseline_ingests_playwright_network_urls_as_routed_crawl_candidates() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.capture.base import CaptureResult

    class FakeContext:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def ingest_discovered_url(self, url: str, method_name: str = "get"):
            self.urls.append(url)
            from types import SimpleNamespace

            return SimpleNamespace(id=len(self.urls))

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
    ctx = FakeContext()

    discovered = BaselineCrawlerScript()._record_network_discovered_urls(ctx, capture_result)

    assert ctx.urls == ["https://cdn.example.com/page"]
    assert [item["url"] for item in discovered] == ["https://cdn.example.com/page"]
    assert discovered[0]["source_attr"] == "network"
    assert discovered[0]["source_selector"] == "playwright"
    assert discovered[0]["decision"] == "accepted"


def test_baseline_discovered_url_preview_includes_link_context_and_topic_evidence() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.scoring.topic_profile import TopicProfile, TopicSeedUrl

    class FakeContext:
        db = None

        def __init__(self) -> None:
            self.urls: list[str] = []

        def ingest_discovered_url(self, url: str, method_name: str = "get"):
            self.urls.append(url)
            from types import SimpleNamespace

            return SimpleNamespace(id=len(self.urls))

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

    discovered = ScriptWithProfile()._record_discovered_urls(
        FakeContext(),
        capture_id=1,
        source_url="https://example.com/page",
        html=html,
    )

    assert [item["url"] for item in discovered] == ["https://example.com/topic/maria"]
    assert discovered[0]["decision"] == "accepted"
    assert discovered[0]["topic_evidence"]["hit_score"] == 75
    assert discovered[0]["topic_evidence"]["uncertainty_score"] == 25
    assert discovered[0]["topic_evidence"]["breakdown"]["discovery_score"] == 33
    assert discovered[0]["topic_evidence"]["feature_log"]["matched_signals"] == [
        "anchor_match",
        "surrounding_text_match",
        "main_region_bonus",
    ]


def test_baseline_records_playwright_network_urls_without_persisting_response_bodies() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.capture.base import CaptureResult

    class FakeUrlRow:
        id = 42

    class FakeContext:
        def __init__(self) -> None:
            self.ingested: list[str] = []

        def ingest_discovered_url(self, url: str, method_name: str = "get"):
            assert method_name == "get"
            assert url == "https://cdn.example.com/page"
            self.ingested.append(url)
            return FakeUrlRow()

    capture_result = CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        metadata={
            "route_discovered_urls": ["https://cdn.example.com/page"],
        },
    )
    ctx = FakeContext()

    BaselineCrawlerScript()._record_network_discovered_urls(ctx, capture_result, source_capture_id=7)

    assert ctx.ingested == ["https://cdn.example.com/page"]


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

    class Script(BaselineCrawlerScript):
        def capture_transport(self, url: str):
            return SimpleNamespace(
                raw_bytes=b"console.log('refetched')",
                html=None,
                text_content=None,
                content_type="application/javascript",
                status_code=200,
                final_url=url,
                metadata={},
            )

    session_factory = FakeSessionFactory()
    monkeypatch.setattr("scripts.system.baseline_script_base.SessionLocal", session_factory)
    monkeypatch.setattr("scripts.system.baseline_script_base.ScriptContext", FakeContext)
    result = Script().capture_url(9, "https://cdn.example.com/app.js")

    assert result["capture_kind"] == "get"
    assert result["artifact_id"] == 34
    assert FakeContext.artifact_bytes == b"console.log('refetched')"
    assert session_factory.db.committed is True
