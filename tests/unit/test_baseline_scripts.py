from pathlib import Path


def test_requests_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "requests_baseline.py").exists()


def test_playwright_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "playwright_baseline.py").exists()


def test_post_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "post_baseline.py").exists()


def test_baseline_capture_constructors_do_not_use_removed_workspace_id_column() -> None:
    root = Path(__file__).resolve().parents[2]

    assert "GetCapture(\n                workspace_id=workspace_id" not in (
        root / "scripts" / "system" / "baseline_script_base.py"
    ).read_text()
    assert "PostCapture(\n                workspace_id=workspace_id" not in (
        root / "scripts" / "system" / "post_script_base.py"
    ).read_text()


def test_baseline_discovered_url_ingest_skips_non_http_urls() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript

    class FakeContext:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def ingest_discovered_url(self, url: str, method_name: str = "get") -> None:
            self.urls.append(url)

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

        def ingest_discovered_url(self, url: str, method_name: str = "get") -> None:
            self.urls.append(url)

    capture_result = CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        metadata={
            "route_discovered_urls": [
                "https://cdn.example.com/app.js",
                "data:image/png;base64,abc",
                "https://cdn.example.com/app.js",
            ]
        },
    )
    ctx = FakeContext()

    discovered = BaselineCrawlerScript()._record_network_discovered_urls(ctx, capture_result)

    assert ctx.urls == ["https://cdn.example.com/app.js"]
    assert discovered == [
        {
            "url": "https://cdn.example.com/app.js",
            "source_attr": "network",
            "source_selector": "playwright",
            "suggested_priority": 35,
            "reason": "network_route_as_crawl",
        }
    ]


def test_baseline_discovered_url_preview_includes_link_context_and_topic_evidence() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.topic_profile import TopicProfile

    class FakeContext:
        db = None

        def __init__(self) -> None:
            self.urls: list[str] = []

        def ingest_discovered_url(self, url: str, method_name: str = "get") -> None:
            self.urls.append(url)

    class ScriptWithProfile(BaselineCrawlerScript):
        def _load_topic_profile_or_none(self, db=None):
            return TopicProfile(
                canonical_name="Maria-sama ga Miteru",
                aliases=("マリみて",),
                transliterations=(),
                negative_terms=(),
                seed_urls=("https://example.com/topic",),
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

    assert discovered == [
        {
            "url": "https://example.com/topic/maria",
            "source_attr": "href",
            "source_selector": "a[href]",
            "suggested_priority": 50,
            "reason": "discovered_href",
            "link_context": {
                "anchor_text": "マリみて archive",
                "surrounding_text": "Article context about マリみて. マリみて archive",
                "dom_region": "main",
                "rel": None,
            },
            "topic_evidence": {
                "scorer_version": "topic-link-rule-v1",
                "hit_score": 75,
                "uncertainty_score": 25,
                "breakdown": {
                    "anchor_match": 40,
                    "surrounding_text_match": 25,
                    "url_token_match": 0,
                    "approved_term_match": 0,
                    "main_region_bonus": 10,
                    "footer_penalty": 0,
                    "boilerplate_region_penalty": 0,
                    "negative_term_penalty": 0,
                    "source_page_bonus": 0,
                    "trap_penalty": 0,
                },
                "feature_log": {
                    "same_domain": True,
                    "likely_content_path": True,
                    "looks_like_trap": False,
                    "dom_region": "main",
                    "source_page_score": 0,
                    "matched_signals": [
                        "anchor_match",
                        "surrounding_text_match",
                        "main_region_bonus",
                    ],
                },
            },
        }
    ]


def test_baseline_stores_playwright_network_response_body_as_pending_candidate() -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript
    from webarchiver.capture.base import CaptureResult

    class FakeUrlRow:
        id = 42

    class FakeContext:
        def __init__(self) -> None:
            self.pending: list[dict[str, object]] = []

        def ingest_discovered_url(self, url: str, method_name: str = "get"):
            assert method_name == "get"
            assert url == "https://cdn.example.com/app.js"
            return FakeUrlRow()

        def store_pending_network_response(self, **kwargs) -> None:
            self.pending.append(kwargs)

    capture_result = CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        metadata={
            "route_discovered_urls": ["https://cdn.example.com/app.js"],
            "route_response_bodies": [
                {
                    "url": "https://cdn.example.com/app.js",
                    "status_code": 200,
                    "content_type": "application/javascript",
                    "headers": {"content-type": "application/javascript"},
                    "body": b"console.log('ok')",
                }
            ],
        },
    )
    ctx = FakeContext()

    BaselineCrawlerScript()._record_network_discovered_urls(ctx, capture_result, source_capture_id=7)

    assert ctx.pending == [
        {
            "url_id": 42,
            "url": "https://cdn.example.com/app.js",
            "method_name": "get",
            "body": b"console.log('ok')",
            "content_type": "application/javascript",
            "status_code": 200,
            "headers": {"content-type": "application/javascript"},
            "source_capture_kind": "get",
            "source_capture_id": 7,
        }
    ]


def test_baseline_capture_consumes_pending_network_response_before_transport(monkeypatch) -> None:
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

        def __init__(self, db, workspace_id: int, script_id: int) -> None:
            self.db = db
            self.workspace_id = workspace_id
            self.script_id = script_id

        def consume_pending_network_response(self, url: str, method_name: str = "get"):
            assert url == "https://cdn.example.com/app.js"
            assert method_name == "get"
            return SimpleNamespace(
                body_bytes=b"console.log('cached')",
                content_type="application/javascript",
                status_code=200,
                headers_json={"content-type": "application/javascript"},
            )

        def get_or_create_url(self, url: str, method_name: str = "get"):
            return SimpleNamespace(id=12)

        def store_get_artifact(self, data: bytes, content_type: str | None):
            FakeContext.artifact_bytes = data
            return SimpleNamespace(id=34, content_type_code=56)

        def record_trial(self, **kwargs) -> None:
            self.trial = kwargs

        def get_or_create_full_domain(self, url: str):
            return SimpleNamespace(id=1)

        def get_or_create_apex_domain(self, url: str):
            return SimpleNamespace(id=2)

    class Script(BaselineCrawlerScript):
        def capture_transport(self, url: str):
            raise AssertionError("pending network response should avoid a second transport fetch")

    session_factory = FakeSessionFactory()
    monkeypatch.setattr("scripts.system.baseline_script_base.SessionLocal", session_factory)
    monkeypatch.setattr("scripts.system.baseline_script_base.ScriptContext", FakeContext)
    monkeypatch.setattr("scripts.system.baseline_script_base.record_domain_success", lambda apex: None)

    result = Script().capture_url(0, 9, "https://cdn.example.com/app.js")

    assert result["capture_kind"] == "get"
    assert result["artifact_id"] == 34
    assert FakeContext.artifact_bytes == b"console.log('cached')"
    assert session_factory.db.committed is True
