from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.tools.codec import (
    induce_page_codec,
    merge_page_codecs,
    profile_page_codec,
    render_page_codec_preview,
    scan_page_codec_relations,
    validate_page_codec,
)
from aichiver.site_ai.authoring.tools.live_response import _CachedLiveResponse


def _context(tmp_path):
    first = "live:" + "1" * 24
    second = "live:" + "2" * 24
    cache = {
        first: _CachedLiveResponse(
            {"final_url": "https://example.test/items/1"},
            "<html><body><article><h1>Alpha</h1><p>First body</p></article></body></html>",
        ),
        second: _CachedLiveResponse(
            {"final_url": "https://example.test/items/2"},
            "<html><body><article><h1>Beta</h1><p>Second body</p></article></body></html>",
        ),
    }
    return SimpleNamespace(
        package_path=str(tmp_path),
        live_response_cache=cache,
        phase="build",
    ), [first, second]


def test_codec_induction_writes_cas_artifact_without_returning_full_html(tmp_path) -> None:
    context, handles = _context(tmp_path)
    result = induce_page_codec(
        context,
        {
            "response_handles": handles,
            "output_path": "parsers/item.codec.html",
        },
    )

    assert result["status"] == "ok"
    artifact = result["artifact"]
    assert artifact["path"] == "parsers/item.codec.html"
    assert artifact["action"] == "created"
    assert len(artifact["sha256"]) == 64
    encoded = repr(result)
    assert "<html>" not in encoded
    assert "<article>" not in encoded
    assert (tmp_path / "parsers" / "item.codec.html").is_file()

    with pytest.raises(Exception, match="changed|exist"):
        induce_page_codec(
            context,
            {
                "response_handles": handles,
                "output_path": "parsers/item.codec.html",
            },
        )


def test_codec_validation_and_profile_use_exact_draft_and_live_handles(tmp_path) -> None:
    context, handles = _context(tmp_path)
    induced = induce_page_codec(
        context,
        {
            "response_handles": handles,
            "output_path": "item.codec.html",
        },
    )
    digest = induced["artifact"]["sha256"]

    validated = validate_page_codec(
        context,
        {
            "codec_path": "item.codec.html",
            "codec_sha256": digest,
            "response_handles": handles,
        },
    )
    assert validated["status"] == "ok"
    assert validated["sample_count"] == 2
    assert all(
        row["roundtrip_extract_status"] == "ok"
        and row["record_roundtrip_equal"] is True
        and row["render_roundtrip_equal"] is True
        for row in validated["samples"]
    )
    assert all("html" not in row for row in validated["samples"])

    profiled = profile_page_codec(
        context,
        {
            "codec_path": "item.codec.html",
            "codec_sha256": digest,
            "response_handles": handles,
            "limit": 1,
        },
    )
    assert profiled["status"] == "ok"
    assert len(profiled["holes"]) == 1
    assert profiled["hole_count"] >= 1


@pytest.mark.parametrize(
    (
        "roundtrip_status",
        "roundtrip_record",
        "second_render",
        "record_equal",
        "render_equal",
    ),
    [
        ("ok", {"title": "Changed"}, "<h1>Alpha</h1>", False, True),
        ("ok", {"title": "Alpha"}, "<h1>Changed</h1>", True, False),
        ("drift", {"title": "Alpha"}, "<h1>Alpha</h1>", True, True),
    ],
)
def test_codec_validation_requires_record_and_render_roundtrip_equality(
    monkeypatch,
    tmp_path,
    roundtrip_status,
    roundtrip_record,
    second_render,
    record_equal,
    render_equal,
) -> None:
    context, handles = _context(tmp_path)
    codec_path = tmp_path / "item.codec.html"
    codec_path.write_text("test-codec", encoding="utf-8")
    digest = hashlib.sha256(codec_path.read_bytes()).hexdigest()
    assert_calls = 0
    render_calls = 0

    def fake_assert(_codec, _html):
        nonlocal assert_calls
        assert_calls += 1
        extracted = {"title": "Alpha"} if assert_calls == 1 else roundtrip_record
        return {
            "status": "ok" if assert_calls == 1 else roundtrip_status,
            "extracted": extracted,
            "drift": [],
            "quality": {},
            "residual_breakdown": {},
        }

    def fake_render(_codec, record):
        nonlocal render_calls
        render_calls += 1
        return {
            "status": "ok",
            "html": "<h1>Alpha</h1>" if render_calls == 1 else second_render,
            "record": dict(record),
        }

    monkeypatch.setattr("aichiver.site_ai.authoring.tools.codec.assert_codec", fake_assert)
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.tools.codec.render_codec_preview",
        fake_render,
    )

    result = validate_page_codec(
        context,
        {
            "codec_path": "item.codec.html",
            "codec_sha256": digest,
            "response_handles": [handles[0]],
        },
    )

    assert result["status"] == "validation_failed"
    assert result["samples"][0]["roundtrip_extract_status"] == roundtrip_status
    assert result["samples"][0]["record_roundtrip_equal"] is record_equal
    assert result["samples"][0]["render_roundtrip_equal"] is render_equal


def test_codec_validation_preserves_an_extracted_empty_record(
    monkeypatch,
    tmp_path,
) -> None:
    context, handles = _context(tmp_path)
    codec_path = tmp_path / "item.codec.html"
    codec_path.write_text("test-codec", encoding="utf-8")
    digest = hashlib.sha256(codec_path.read_bytes()).hexdigest()

    monkeypatch.setattr(
        "aichiver.site_ai.authoring.tools.codec.assert_codec",
        lambda _codec, _html: {
            "status": "ok",
            "extracted": {},
            "drift": [],
            "quality": {},
            "residual_breakdown": {},
        },
    )

    def render_empty(_codec, record):
        assert record == {}
        assert bool(record) is True
        return {"status": "ok", "html": "<main></main>", "record": dict(record)}

    monkeypatch.setattr(
        "aichiver.site_ai.authoring.tools.codec.render_codec_preview",
        render_empty,
    )

    result = validate_page_codec(
        context,
        {
            "codec_path": "item.codec.html",
            "codec_sha256": digest,
            "response_handles": [handles[0]],
        },
    )

    assert result["status"] == "ok"
    assert result["samples"][0]["record_roundtrip_equal"] is True
    assert result["samples"][0]["render_roundtrip_equal"] is True


def test_codec_preview_preserves_an_explicit_empty_record(tmp_path) -> None:
    context, handles = _context(tmp_path)
    induced = induce_page_codec(
        context,
        {
            "response_handles": handles,
            "output_path": "item.codec.html",
        },
    )["artifact"]
    reference = {
        "codec_path": induced["path"],
        "codec_sha256": induced["sha256"],
    }

    default_preview = render_page_codec_preview(context, reference)
    empty_preview = render_page_codec_preview(
        context,
        {**reference, "record": {}},
    )

    assert default_preview["record"]
    assert empty_preview["record"] == {}
    assert empty_preview["html_head"] != default_preview["html_head"]
    assert "html_sha256" not in empty_preview
    assert "html_sha256" not in default_preview


@pytest.mark.parametrize("status", ["no_template", "multiple_templates"])
def test_codec_induction_failure_statuses_write_nothing(
    monkeypatch,
    tmp_path,
    status,
) -> None:
    context, handles = _context(tmp_path)
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.tools.codec._induce_page_codec",
        lambda _samples: {"status": status, "reason": "not_unified"},
    )

    result = induce_page_codec(
        context,
        {
            "response_handles": handles,
            "output_path": "item.codec.html",
        },
    )

    assert result["status"] == status
    assert "artifact" not in result
    assert not (tmp_path / "item.codec.html").exists()


def test_codec_tools_reject_expired_handles_and_stale_digests(tmp_path) -> None:
    context, handles = _context(tmp_path)
    with pytest.raises(ValueError, match="unknown or expired"):
        induce_page_codec(
            context,
            {
                "response_handles": ["live:" + "f" * 24],
                "output_path": "item.codec.html",
            },
        )

    induced = induce_page_codec(
        context,
        {
            "response_handles": handles,
            "output_path": "item.codec.html",
        },
    )
    with pytest.raises(Exception, match="changed"):
        validate_page_codec(
            context,
            {
                "codec_path": "item.codec.html",
                "codec_sha256": "0" * 64,
                "response_handles": handles,
            },
        )
    assert induced["artifact"]["sha256"] != "0" * 64


def test_codec_merge_is_optional_and_requires_revalidation(tmp_path) -> None:
    context, handles = _context(tmp_path)
    first = induce_page_codec(
        context,
        {
            "response_handles": [handles[0]],
            "output_path": "one.codec.html",
        },
    )["artifact"]
    second = induce_page_codec(
        context,
        {
            "response_handles": [handles[1]],
            "output_path": "two.codec.html",
        },
    )["artifact"]

    merged = merge_page_codecs(
        context,
        {
            "inputs": [
                {"path": first["path"], "sha256": first["sha256"]},
                {"path": second["path"], "sha256": second["sha256"]},
            ],
            "form_names": ["one", "two"],
            "output_path": "merged.codec.html",
        },
    )
    assert merged["status"] == "ok"
    assert merged["required_revalidation"] is True
    assert merged["form_names"] == ["one", "two"]


def test_codec_relation_and_merge_names_are_exact_and_unique(tmp_path) -> None:
    context, handles = _context(tmp_path)
    first = induce_page_codec(
        context,
        {"response_handles": [handles[0]], "output_path": "one.codec.html"},
    )["artifact"]
    second = induce_page_codec(
        context,
        {"response_handles": [handles[1]], "output_path": "two.codec.html"},
    )["artifact"]

    with pytest.raises(ValueError, match="trimmed strings"):
        scan_page_codec_relations(
            context,
            {
                "codec_path": first["path"],
                "codec_sha256": first["sha256"],
                "response_handles": handles,
                "fields": [" field "],
            },
        )
    with pytest.raises(ValueError, match="distinct paths"):
        merge_page_codecs(
            context,
            {
                "inputs": [
                    {"path": first["path"], "sha256": first["sha256"]},
                    {"path": first["path"], "sha256": first["sha256"]},
                ],
                "form_names": ["one", "two"],
                "output_path": "merged.codec.html",
            },
        )
    with pytest.raises(ValueError, match="form_names must be distinct"):
        merge_page_codecs(
            context,
            {
                "inputs": [
                    {"path": first["path"], "sha256": first["sha256"]},
                    {"path": second["path"], "sha256": second["sha256"]},
                ],
                "form_names": ["same", "same"],
                "output_path": "merged.codec.html",
            },
        )
