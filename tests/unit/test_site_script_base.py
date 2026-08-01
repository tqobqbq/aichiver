from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from scripts.system.site_script_base import ScriptRequestSpec, SiteScript
from webarchiver.capture.base import CaptureResult


def _capture(html: str = "ok") -> CaptureResult:
    return CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        status_code=200,
        content_type="text/html",
        html=html,
        text_content=html,
        raw_bytes=html.encode("utf-8"),
        metadata={"headers": {"content-type": "text/html"}},
    )


def _runtime(db, *, rate_limiter=None):
    from webarchiver.script_runtime.binding import ScriptRuntime

    kwargs = {"rate_limiter": rate_limiter} if rate_limiter is not None else {}
    return ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/site.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(),
        **kwargs,
    )


def test_fetch_without_explicit_db_uses_bound_runtime_session() -> None:
    from webarchiver.script_runtime.binding import bind_runtime

    db = object()
    observed = {}
    script = SiteScript()

    def capture(request_spec, *, db=None):
        observed["request_spec"] = request_spec
        observed["db"] = db
        return _capture()

    script._capture_with_providers = capture
    with bind_runtime(_runtime(db)):
        result = script.fetch("https://example.com/")

    assert result.status_code == 200
    assert observed["db"] is db


def test_script_rate_limit_windows_cannot_loosen_platform_default() -> None:
    from webarchiver.capture.politeness import ApexThrottle
    from webarchiver.script_runtime.binding import bind_runtime

    class Script(SiteScript):
        rate_limit_windows = ((60.0, 99), (3600.0, 2))

    limiter = ApexThrottle(windows=((60.0, 1),))
    with bind_runtime(_runtime(object(), rate_limiter=limiter)):
        first = Script().reserve_rate_limit(7)
        second = Script().reserve_rate_limit(7)
        third = Script().reserve_rate_limit(7)

    assert first.allowed is True
    assert [(window.duration_seconds, window.capacity) for window in first.windows] == [
        (60.0, 1),
        (3600.0, 2),
    ]
    assert second.allowed is False
    assert third.allowed is False


def test_script_empty_rate_limit_windows_keeps_platform_default() -> None:
    from webarchiver.capture.politeness import ApexThrottle
    from webarchiver.script_runtime.binding import bind_runtime

    class Script(SiteScript):
        rate_limit_windows = ()

    limiter = ApexThrottle(windows=((60.0, 1),))
    with bind_runtime(_runtime(object(), rate_limiter=limiter)):
        decisions = [Script().reserve_rate_limit(7) for _ in range(3)]

    assert [decision.allowed for decision in decisions] == [True, False, False]
    assert all(len(decision.windows) == 1 for decision in decisions)
    assert limiter.status()["tracked_apex_count"] == 1


def test_site_script_request_spec_distinguishes_get_and_post_identity_inputs() -> None:
    script = SiteScript()

    get_spec = script.request_spec("https://example.com/a")
    post_spec = script.request_spec(
        "https://example.com/a",
        request_method="post",
        request_body="a=1",
        request_content_type="application/x-www-form-urlencoded",
    )
    implied_post_spec = script.request_spec(
        "https://example.com/a",
        request_body=b"a=1",
    )

    assert get_spec.method == "get"
    assert get_spec.request_body == b""
    assert get_spec.request_content_type is None
    assert post_spec.method == "post"
    assert post_spec.request_body == b"a=1"
    assert post_spec.request_content_type == "application/x-www-form-urlencoded"
    # A request body alone implies POST; the content type defaults into the identity.
    assert implied_post_spec.method == "post"
    assert implied_post_spec.request_content_type == "application/x-www-form-urlencoded"
    # POST is fire-once: the spec carries no retry/idempotency machinery.
    assert not hasattr(post_spec, "retry_safe")
    assert not hasattr(post_spec, "idempotency_key")


def test_discovery_policy_stays_out_of_http_request_spec() -> None:
    script = SiteScript()

    spec = script.request_spec("https://example.com/articles/7", discover=False)

    assert spec.extra == {}


def test_capture_url_forwards_explicit_discovery_policy_to_orchestrator() -> None:
    observed: dict[str, object] = {}
    script = SiteScript()

    def standard_capture(url, *, script_id, request_spec=None, discover=None):
        observed.update(
            url=url,
            script_id=script_id,
            request_spec=request_spec,
            discover=discover,
        )
        return "captured"

    script.standard_capture = standard_capture

    result = script.capture_url(7, "https://example.com/articles/7", discover=False)

    assert result == "captured"
    assert observed["discover"] is False
    assert observed["request_spec"].extra == {}


def test_request_spec_classifies_send_intent_before_response() -> None:
    script = SiteScript()

    assert script.request_spec("https://example.com/articles/7").request_kind == "document"
    assert script.request_spec("https://example.com/data.unknown").request_kind == "document"
    assert script.request_spec("https://example.com/site.css").request_kind == "other"
    assert script.request_spec("https://example.com/logo.png").request_kind == "other"
    assert script.request_spec("https://example.com/photo.jpg").request_kind == "other"

    forced_document = script.request_spec(
        "https://example.com/data.json",
        request_kind="document",
    )
    unknown_kind = script.request_spec(
        "https://example.com/data.json",
        request_kind="unknown",
    )
    explicit_cost = script.request_spec(
        "https://example.com/articles/7",
        request_cost=7,
    )
    assert forced_document.request_kind == "document"
    assert unknown_kind.request_kind == "document"
    assert explicit_cost.request_cost == 7


def test_request_spec_rejects_invalid_request_kind_and_cost() -> None:
    import pytest

    with pytest.raises(ValueError, match="request_kind"):
        SiteScript().request_spec("https://example.com/", request_kind="mystery")
    with pytest.raises(ValueError, match="request cost"):
        SiteScript().request_spec("https://example.com/", request_cost=0)


def test_request_spec_rejects_url_userinfo_before_capture() -> None:
    import pytest

    with pytest.raises(ValueError, match="URL userinfo is not supported"):
        ScriptRequestSpec(
            method="get",
            url="https://user:secret@example.com/private",
        )


def test_request_spec_rejects_removed_method_field() -> None:
    import pytest

    with pytest.raises(ValueError, match="use request_method"):
        SiteScript().request_spec(
            "https://example.com/api",
            method="post",
        )


def test_get_request_spec_rejects_body_and_content_type() -> None:
    import pytest

    with pytest.raises(ValueError, match="GET request cannot include a request body"):
        SiteScript().request_spec(
            "https://example.com/api",
            request_method="get",
            request_body=b"payload",
        )
    with pytest.raises(ValueError, match="GET request cannot include a request content type"):
        SiteScript().request_spec(
            "https://example.com/api",
            request_method="get",
            request_content_type="application/json",
        )
    with pytest.raises(ValueError, match="GET request cannot include a request content type"):
        SiteScript().request_spec(
            "https://example.com/api",
            request_method="get",
            headers={"Content-TYPE": "application/json"},
        )


def test_post_request_spec_uses_header_content_type_for_identity() -> None:
    spec = SiteScript().request_spec(
        "https://example.com/upload",
        request_method="post",
        request_body=b"--AbC123--",
        headers={"content-TYPE": 'Multipart/Form-Data; Boundary="AbC123"'},
    )

    assert spec.request_content_type == 'multipart/form-data; boundary="AbC123"'
    assert spec.extra["headers"] == {
        "content-TYPE": 'Multipart/Form-Data; Boundary="AbC123"'
    }


def test_post_request_spec_rejects_conflicting_content_types() -> None:
    import pytest

    with pytest.raises(ValueError, match="conflicts with Content-Type header"):
        SiteScript().request_spec(
            "https://example.com/api",
            request_method="post",
            request_body=b"{}",
            request_content_type="application/json",
            headers={"Content-Type": "text/plain"},
        )


def test_post_request_spec_rejects_unpersistable_content_type_before_provider() -> None:
    import pytest

    for content_type in (
        "textplain",
        "   ",
        "text/plain\r\nx-injected: yes",
        "application/" + ("x" * 244),
    ):
        with pytest.raises(ValueError, match="Content-Type"):
            SiteScript().request_spec(
                "https://example.com/upload",
                request_method="post",
                request_body=b"payload",
                request_content_type=content_type,
            )
        with pytest.raises(ValueError, match="Content-Type"):
            ScriptRequestSpec(
                method="post",
                url="https://example.com/upload",
                request_body=b"payload",
                request_content_type=content_type,
            )


def test_post_request_spec_accepts_equivalent_content_types_after_normalization() -> None:
    spec = SiteScript().request_spec(
        "https://example.com/upload",
        request_method="post",
        request_body=b"--AbC123--",
        request_content_type='MULTIPART/FORM-DATA; BOUNDARY="AbC123"',
        headers={"Content-Type": 'multipart/form-data; boundary="AbC123"'},
    )

    assert spec.request_content_type == 'multipart/form-data; boundary="AbC123"'


def test_site_script_fetch_uses_same_provider_pipeline_for_post_and_preserves_extra_kwargs() -> None:
    events: list[str] = []

    class Provider:
        def capture(self, request_spec, *, requests_transport, db=None):
            events.append(f"capture:{request_spec.method}:{request_spec.url}:{db}")
            assert request_spec.request_body == b"a=1"
            assert request_spec.request_content_type == "application/x-www-form-urlencoded"
            assert request_spec.extra == {"headers": {"X-Test": "yes"}, "trace_id": "trace-1"}
            return requests_transport(request_spec)

    class Postprocessor:
        def postprocess(self, *, request_spec, capture_result, db=None):
            events.append(f"postprocess:{request_spec.method}:{db}")
            capture_result.html = f"{capture_result.html}:postprocessed"
            return capture_result

    class Script(SiteScript):
        def request_transport(self, request_spec):
            events.append(f"transport:{request_spec.method}")
            return _capture("transport")

        def capture_providers(self):
            return (Provider(),)

        def capture_postprocessors(self):
            return (Postprocessor(),)

    result = Script().fetch(
        "https://example.com/a",
        db="db",
        request_method="post",
        request_body="a=1",
        request_content_type="application/x-www-form-urlencoded",
        headers={"X-Test": "yes"},
        trace_id="trace-1",
    )

    assert result.html == "transport:postprocessed"
    assert events == [
        "capture:post:https://example.com/a:db",
        "transport:post",
        "postprocess:post:db",
    ]


def test_site_script_defaults_to_codec_record_extraction() -> None:
    assert SiteScript.codec_records is True


def test_site_script_renders_flat_persisted_root_oneof_record() -> None:
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.codec import to_codec_html
    from webarchiver.site_ai.template_tree.model import Hole, Template
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    template = prepare_codec_template(
        Template(
            parts=[
                Hole(
                    field="page",
                    kind="oneof",
                    arms=[
                        ("card", Template(parts=["<h1>", Hole(field="title"), "</h1>"])),
                        ("feature", Template(parts=["<h2>", Hole(field="title"), "</h2>"])),
                    ],
                )
            ],
            meta={
                "record_schema": {
                    "record_type": "article",
                    "required_fields": ["source_url", "title"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
                "runtime_asserts": {"body_not_empty": False},
            },
        ),
        apex_hostname="example.com",
    )
    plan = compile_codec_html(to_codec_html(template), cache=False)
    script = SiteScript()
    script._manifest = lambda: SimpleNamespace(package_version="draft")
    script._routed_codec_plan = lambda: plan

    rendered = script._render_rows(
        [
            SimpleNamespace(
                record_type="article",
                record_json={
                    "source_url": "https://example.com/a",
                    "record_key": "a",
                    "form": "card",
                    "title": "Alpha",
                },
            )
        ]
    )

    assert rendered["html"] == "<h1>Alpha</h1>"
    assert rendered["record_keys"] == ["a"]


def test_site_script_rejects_legacy_url_only_transport_at_class_definition() -> None:
    import pytest

    with pytest.raises(TypeError, match="override typed request_transport"):
        class LegacyTransportScript(SiteScript):
            def capture_transport(self, url: str):
                return url


def test_site_script_record_lookup_uses_canonical_get_identity_without_crossing_ports() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from webarchiver.db.models import (
        ApexDomain,
        CrawlerScript,
        FullDomain,
        SiteAiPackage,
        SiteAiRecordView,
    )
    from webarchiver.db.session import Base
    from webarchiver.storage.shared import get_or_create_url

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(CrawlerScript(id=11, script_path="scripts/site_packages/example/0.py"))
        implicit = get_or_create_url(db, "https://example.com/implicit")
        explicit_default = get_or_create_url(
            db,
            "https://example.com:443/explicit",
        )
        get_or_create_url(db, "https://example.com:8443/implicit")
        full_domain = db.get(FullDomain, implicit.full_domain_id)
        apex_id = db.get(ApexDomain, full_domain.apex_domain_id).id
        package = SiteAiPackage(
            apex_domain_id=apex_id,
            script_id=11,
            apex_hostname="example.com",
            package_path="scripts/site_packages/example",
            package_version="v1",
            status="approved",
        )
        db.add(package)
        db.flush()
        db.add_all(
            [
                SiteAiRecordView(
                    apex_domain_id=apex_id,
                    site_package_id=package.id,
                    script_id=11,
                    source_url=implicit.original_url,
                    record_key="implicit",
                    record_type="article",
                    stage="production",
                    staging_run_id="",
                    record_json={"source_url": implicit.original_url, "title": "Implicit"},
                ),
                SiteAiRecordView(
                    apex_domain_id=apex_id,
                    site_package_id=package.id,
                    script_id=11,
                    source_url=explicit_default.original_url,
                    record_key="explicit",
                    record_type="article",
                    stage="production",
                    staging_run_id="",
                    record_json={
                        "source_url": explicit_default.original_url,
                        "title": "Explicit",
                    },
                ),
            ]
        )
        db.commit()

        class Script(SiteScript):
            def _apex_domain_id(self):
                return apex_id

        script = Script()
        implicit_records = script.get_record_by_url(
            "https://EXAMPLE.com:443/implicit",
            db=db,
        )
        explicit_records = script.get_record_by_url(
            "https://example.com/explicit",
            db=db,
        )

        assert [record["title"] for record in implicit_records] == ["Implicit"]
        assert [record["title"] for record in explicit_records] == ["Explicit"]
        assert (
            script.get_record_by_url(
                "https://example.com:8443/implicit",
                db=db,
            )
            == []
        )

    engine.dispose()


def test_site_script_record_lookup_rejects_userinfo() -> None:
    import pytest
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from webarchiver.db.session import Base

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        with pytest.raises(ValueError, match="userinfo"):
            SiteScript().get_record_by_url(
                "https://user:secret@example.com/private",
                db=db,
            )

    engine.dispose()


def test_post_baseline_capture_does_not_require_a_site_ai_codec(monkeypatch) -> None:
    from types import SimpleNamespace

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import scripts.system.baseline_script_base as baseline_module
    import webarchiver.db.session as db_session_module
    import webarchiver.storage.shared as shared_storage
    from scripts.domain.post_baseline import PostBaselineScript
    from webarchiver.db.models import ArtifactFile, PostCapture, RequestBody
    from webarchiver.db.session import Base

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as setup:
        setup.add(ArtifactFile(id=1, written_bytes=0))
        setup.commit()

    class PackStorage:
        offset = 0

        def put_bytes(self, data: bytes, *, db, content_hash: str, content_type: str | None):
            _ = db, content_hash, content_type
            type(self).offset += max(1, len(data))
            return SimpleNamespace(file_id=1, offset=type(self).offset)

    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: PackStorage())
    monkeypatch.setattr(baseline_module, "SessionLocal", Session)
    monkeypatch.setattr(db_session_module, "SessionLocal", Session)

    response = _capture('{"saved": true}')
    response.content_type = "application/json"
    response.html = None

    class Provider:
        def capture(self, request_spec, *, requests_transport, db=None):
            _ = requests_transport, db
            assert request_spec.method == "post"
            return response

    class Script(PostBaselineScript):
        def capture_providers(self):
            return (Provider(),)

    result = Script().capture_url(
        9,
        "https://example.com/form",
        request_method="post",
        request_body=b"a=1",
        request_content_type="application/x-www-form-urlencoded",
    )

    with Session() as db:
        assert db.query(PostCapture).count() == 1
        assert db.query(RequestBody).count() == 1
    assert result.kind == "post"
    assert "record_view" not in result.result
    engine.dispose()


def test_post_capture_uses_canonical_request_body_and_shared_save_semantics(monkeypatch) -> None:
    from types import SimpleNamespace

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import scripts.system.baseline_script_base as baseline_module
    import webarchiver.db.session as db_session_module
    import webarchiver.storage.factory as storage_factory
    import webarchiver.storage.shared as shared_storage
    from webarchiver.db.models import Artifact, ArtifactFile, PostCapture, PostUrl, RequestBody
    from webarchiver.db.session import Base

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as setup:
        setup.add(ArtifactFile(id=1, written_bytes=0))
        setup.commit()

    class PackStorage:
        def __init__(self) -> None:
            self.offset = 0
            self.payloads: dict[str, bytes] = {}

        def put_bytes(self, data: bytes, *, db, content_hash: str, content_type: str | None):
            _ = content_hash, content_type
            self.offset += max(1, len(data))
            key = f"artifact-pack://1/{self.offset}/{len(data)}"
            self.payloads[key] = data
            file_row = db.get(ArtifactFile, 1)
            file_row.written_bytes = max(
                int(file_row.written_bytes or 0),
                self.offset + len(data),
            )
            return SimpleNamespace(file_id=1, offset=self.offset)

        def matches_bytes(self, key: str, expected: bytes) -> bool:
            return self.payloads.get(key) == expected

        def get_bytes(self, key: str) -> bytes:
            return self.payloads[key]

    storage = PackStorage()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(storage_factory, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(baseline_module, "SessionLocal", Session)
    monkeypatch.setattr(db_session_module, "SessionLocal", Session)

    response = _capture('{"title": "Saved"}')
    response.content_type = "application/json"
    response.html = None
    response.text_content = '{"title": "Saved"}'

    class Provider:
        def capture(self, request_spec, *, requests_transport, db=None):
            _ = requests_transport, db
            assert request_spec.method == "post"
            assert request_spec.request_body == b""
            assert request_spec.extra == {"params": {"source": "test"}}
            return response

    class Script(SiteScript):
        saved_request_spec = None

        def capture_providers(self):
            return (Provider(),)

        def site_ai_record_view(self, *, script_id, url, capture_result, artifact_id):
            return {
                "source_url": url,
                "title": "Saved",
                "artifact_refs": {
                    "useful_payload": {
                        "artifact_id": artifact_id,
                        "script_id": script_id,
                        "kind": "site_ai_useful_artifact",
                    }
                },
            }

        def store_capture(self, ctx, url, capture_result, *, request_spec=None):
            self.saved_request_spec = request_spec
            return super().store_capture(
                ctx,
                url,
                capture_result,
                request_spec=request_spec,
            )

    script = Script()
    from webarchiver.application.script_execution import ScriptExecutionService
    from webarchiver.script_runtime.binding import CaptureRecordWriteReceipt

    def write_record(request):
        assert request.record_view["title"] == "Saved"
        return CaptureRecordWriteReceipt(
            evidence=dict(request.evidence),
            record_count=1,
            saved_record_count=0,
            record_identities=(),
        )

    service = ScriptExecutionService(
        load_script_module_fn=lambda _path: SimpleNamespace(
            __file__="/tmp/site-script-post.py",
            capture_url=script.capture_url,
        )
    )
    with Session() as execution_db:
        result = service.execute_with_script(
            execution_db,
            url="https://example.com/api",
            script_id=99,
            script_path="/tmp/site-script-post.py",
            capture_record_writer=write_record,
            request_method="post",
            request_body=b"",
            request_content_type="application/x-www-form-urlencoded",
            params={"source": "test"},
        )

    with Session() as db:
        capture = db.query(PostCapture).one()
        request_body = db.query(RequestBody).one()
        url_row = db.query(PostUrl).filter(PostUrl.id == capture.url_id).one()

        assert capture.request_body_id == request_body.id
        # POST endpoint identity carries the request content type, not the body.
        assert url_row.request_content_type_code == request_body.request_content_type_code
        assert capture.response_artifact_id == result.result["response_artifact_id"]
        assert capture.artifact_processor_script_id == 0
        assert db.get(Artifact, request_body.artifact_id).size_bytes == 0
        # POST is fire-once: no retry/idempotency machinery on the persisted rows.
        assert not hasattr(capture, "retry_safe")
        assert not hasattr(capture, "idempotency_key")

    assert script.saved_request_spec.method == "post"
    assert not hasattr(script.saved_request_spec, "retry_safe")
    assert result.capture_kind == "post"
    assert result.result["request_body_id"] == request_body.id
    assert result.result["artifact_id"] == result.result["response_artifact_id"]
    assert "record_view" not in result.result
    assert result.saved_record_count == 0
    assert result.result["request_artifact_id"] == request_body.artifact_id
    assert (
        result.result["request_content_type_code"]
        == request_body.request_content_type_code
    )
    engine.dispose()


def test_site_ai_repeated_url_fetches_fresh_inside_capture_ttl(monkeypatch) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import scripts.system.baseline_script_base as baseline_module
    import webarchiver.db.session as db_session_module
    import webarchiver.storage.factory as storage_factory
    import webarchiver.storage.shared as shared_storage
    from webarchiver.application.script_execution import ScriptExecutionService
    from webarchiver.db.models import ArtifactFile, GetCapture
    from webarchiver.db.session import Base
    from webarchiver.script_runtime.binding import CaptureRecordWriteReceipt

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as setup:
        setup.add(ArtifactFile(id=1, written_bytes=0))
        setup.commit()

    class PackStorage:
        def __init__(self) -> None:
            self.offset = 0
            self.payloads: dict[str, bytes] = {}

        def put_bytes(
            self,
            data: bytes,
            *,
            db,
            content_hash: str,
            content_type: str | None,
        ):
            _ = content_hash, content_type
            self.offset += max(1, len(data))
            key = f"artifact-pack://1/{self.offset}/{len(data)}"
            self.payloads[key] = data
            file_row = db.get(ArtifactFile, 1)
            file_row.written_bytes = max(
                int(file_row.written_bytes or 0),
                self.offset + len(data),
            )
            return SimpleNamespace(file_id=1, offset=self.offset)

        def matches_bytes(self, key: str, expected: bytes) -> bool:
            return self.payloads.get(key) == expected

        def get_bytes(self, key: str) -> bytes:
            return self.payloads[key]

    storage = PackStorage()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(storage_factory, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(baseline_module, "SessionLocal", Session)
    monkeypatch.setattr(db_session_module, "SessionLocal", Session)

    fetch_count = 0
    record_views: list[dict[str, object]] = []

    class Provider:
        def capture(self, request_spec, *, requests_transport, db=None):
            nonlocal fetch_count
            _ = requests_transport, db
            fetch_count += 1
            return CaptureResult(
                request_url=request_spec.url,
                final_url=request_spec.url,
                status_code=200,
                content_type="text/html",
                html="<main>healthy</main>",
                raw_bytes=b"<main>healthy</main>",
            )

    class Script(SiteScript):
        codec_records = False

        def capture_providers(self):
            return (Provider(),)

        def site_ai_record_view(
            self,
            *,
            script_id,
            url,
            capture_result,
            artifact_id,
        ):
            _ = script_id, capture_result, artifact_id
            return {"source_url": url, "body": "healthy"}

    script = Script()

    def write_record(request):
        if request.record_view is None:
            raise RuntimeError("record_assert_fail: missing fresh record_view")
        record_views.append(request.record_view)
        return CaptureRecordWriteReceipt(
            evidence=dict(request.evidence),
            record_count=1,
            saved_record_count=0,
            record_identities=(),
        )

    service = ScriptExecutionService(
        load_script_module_fn=lambda _path: SimpleNamespace(
            __file__="/tmp/site-ai-get.py",
            capture_url=script.capture_url,
        )
    )
    with Session() as execution_db:
        for _ in range(2):
            service.execute_with_script(
                execution_db,
                url="https://example.com/article",
                script_id=99,
                script_path="/tmp/site-ai-get.py",
                capture_record_writer=write_record,
            )

    with Session() as db:
        assert db.query(GetCapture).count() == 2
    assert fetch_count == 2
    assert [view["body"] for view in record_views] == ["healthy", "healthy"]
    engine.dispose()


def test_capture_url_rolls_back_and_closes_session_when_provider_raises(monkeypatch) -> None:
    import pytest

    import scripts.system.baseline_script_base as baseline_module

    class FakeDb:
        def __init__(self) -> None:
            self.rolled_back = False
            self.closed = False

        def rollback(self) -> None:
            self.rolled_back = True

        def close(self) -> None:
            self.closed = True

    db = FakeDb()
    monkeypatch.setattr(baseline_module, "SessionLocal", lambda: db)

    class Provider:
        def capture(self, request_spec, *, requests_transport, db=None):
            _ = request_spec, requests_transport, db
            raise RuntimeError("capture failed")

    class Script(SiteScript):
        def capture_providers(self):
            return (Provider(),)

    with pytest.raises(RuntimeError, match="capture failed"):
        Script().capture_url(5, "https://example.com/fail", params={"keep": "me"})

    assert db.rolled_back is True
    assert db.closed is True


def test_store_capture_persists_proxy_endpoint_id_from_capture_metadata(monkeypatch) -> None:
    from types import SimpleNamespace

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import scripts.system.baseline_script_base as baseline_module
    import webarchiver.db.session as db_session_module
    import webarchiver.storage.shared as shared_storage
    from webarchiver.db.models import ArtifactFile, GetCapture
    from webarchiver.db.session import Base

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as setup:
        setup.add(ArtifactFile(id=1, written_bytes=0))
        setup.commit()

    class PackStorage:
        def __init__(self) -> None:
            self.offset = 0
            self.payloads: dict[str, bytes] = {}

        def put_bytes(self, data: bytes, *, db, content_hash: str, content_type: str | None):
            _ = db, content_hash, content_type
            self.offset += max(1, len(data))
            key = f"artifact-pack://1/{self.offset}/{len(data)}"
            self.payloads[key] = data
            return SimpleNamespace(file_id=1, offset=self.offset)

        def matches_bytes(self, key: str, expected: bytes) -> bool:
            return self.payloads.get(key) == expected

    storage = PackStorage()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(baseline_module, "SessionLocal", Session)
    monkeypatch.setattr(db_session_module, "SessionLocal", Session)

    proxied = _capture()
    proxied.metadata["proxy_endpoint_id"] = 7
    plain = _capture()

    responses = [proxied, plain]

    class Provider:
        def capture(self, request_spec, *, requests_transport, db=None):
            _ = request_spec, requests_transport, db
            return responses.pop(0)

    class Script(SiteScript):
        codec_records = False

        def capture_providers(self):
            return (Provider(),)

    Script().capture_url(9, "https://example.com/with-proxy")
    Script().capture_url(9, "https://example.com/without-proxy")

    with Session() as db:
        captures = db.query(GetCapture).order_by(GetCapture.id).all()
        assert [c.proxy_endpoint_id for c in captures] == [7, None]
    engine.dispose()
