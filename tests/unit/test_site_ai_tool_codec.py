from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import tool_codec
from webarchiver.site_ai.path_safety import PathSafetyError
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.markup_audit import (
    markup_profile,
    shared_markup_candidate,
)
from webarchiver.site_ai.template_tree.model import Hole, Template


def _codec() -> str:
    return to_codec_html(
        Template(
            parts=[
                "<main><h1>",
                Hole(field="title"),
                "</h1><span>",
                Hole(field="slug"),
                "</span></main>",
            ]
        )
    )


def _duplicate_attr_codec() -> str:
    return to_codec_html(
        Template(
            parts=[
                '<main><a title="',
                Hole(field="a_title"),
                '"><img title="',
                Hole(field="a_title"),
                '" alt="',
                Hole(field="a_title"),
                '"></a></main>',
            ]
        )
    )


def _many_duplicate_attr_codec(count: int = 27) -> str:
    parts: list[str | Hole] = ["<main>"]
    for index in range(count):
        field = f"attr_{index}"
        parts.extend(
            [
                f'<span data-index="{index}" title="',
                Hole(field=field),
                '"><img title="',
                Hole(field=field),
                '"></span>',
            ]
        )
    parts.append("</main>")
    return to_codec_html(Template(parts=parts))


def _samples() -> dict[int, dict[str, object]]:
    return {
        11: {
            "capture_id": 11,
            "url": "https://example.com/items/11",
            "html": "<main><h1>Alpha</h1><span>alpha</span></main>",
        },
        12: {
            "capture_id": 12,
            "url": "https://example.com/items/12?view=full#record",
            "html": "<main><h1>Beta</h1><span>beta</span></main>",
        },
    }


def _install_samples(
    monkeypatch: pytest.MonkeyPatch, pages: dict[int, dict[str, object]] | None = None
) -> None:
    available = pages or _samples()

    def load(_context, limit: int, *, capture_ids: list[int] | None = None):
        selected = capture_ids or sorted(available)
        return [
            available[capture_id] for capture_id in selected if capture_id in available
        ][:limit]

    monkeypatch.setattr(tool_codec, "_apex_html_samples", load)


def test_induce_page_codec_defaults_to_compact_digest(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_samples(monkeypatch)
    long_sample = "x" * 400
    monkeypatch.setattr(
        tool_codec,
        "induce_page_codec",
        lambda _samples: {
            "status": "ok",
            "codec_html": _codec(),
            "unified": True,
            "form_count": 2,
            "form_names": ["article", "product"],
            "samples_used": 2,
            "region_digest": [
                {
                    "address": "main:1/section:1#var:region_1",
                    "address_parts": [{"tag": "main"}, {"tag": "h1"}],
                    "field": "region_1",
                    "field_path": "region_1",
                    "kind": "var",
                    "content_kind": "rich_html",
                    "role": "rich_text",
                    "presence": 1.0,
                    "samples": [long_sample],
                },
                {
                    "address": "main:1#opt:details",
                    "field": "details",
                    "field_path": "details",
                    "kind": "opt",
                    "role": "optional_region",
                    "presence": 0.5,
                    "body_fields": [
                        {
                            "field": "title",
                            "field_path": "details.title",
                            "kind": "var",
                            "content_kind": "atomic",
                            "role": "title",
                            "presence": 0.5,
                            "samples": [long_sample],
                        }
                    ],
                },
            ],
            "structural_decisions": [
                {
                    "field": "region_1",
                    "decision": "review",
                    "fallback": "var",
                    "reason": "insufficient_repeated_dom_evidence",
                    "prompt": long_sample,
                    "variants": [{"samples": 1, "digest": "abc", "dom": long_sample}],
                }
            ],
        },
    )

    result = tool_codec._induce_page_codec(
        SimpleNamespace(
            phase="build", package_path=str(tmp_path), storage=object()
        ),
        {
            "capture_ids": [12, 11],
            "output_path": "0.codec.html",
        },
    )
    full = tool_codec._induce_page_codec(
        SimpleNamespace(storage=object()),
        {"capture_ids": [12, 11], "detail": "full"},
    )

    assert result["detail"] == "compact"
    assert result["capture_ids_used"] == [12, 11]
    assert result["codec_path"] == "0.codec.html"
    assert result["codec_chars"] == len(_codec())
    assert len(result["codec_sha256"]) == 64
    assert "codec_html" not in result
    assert "region_digest" not in result
    assert "structural_decisions" not in result
    assert result["form_summary"] == {
        "count": 2,
        "names": ["article", "product"],
        "names_omitted": 0,
    }
    assert result["hole_summary"]["total"] == 3
    assert result["hole_summary"]["kind_counts"] == {"opt": 1, "var": 2}
    generic = result["hole_summary"]["generic_rich_review"]
    assert generic["count"] == 1
    assert generic["candidates"][0]["cursor"] == "region_1"
    assert "samples" not in generic["candidates"][0]
    optional = result["hole_summary"]["optional_review"]
    assert optional["count"] == 1
    assert optional["candidates"][0]["cursor"] == "details"
    decision = result["structural_summary"]["candidates"][0]
    assert decision["cursor"] == "region_1"
    assert len(decision["prompt"]) <= 160
    assert len(decision["variants"][0]["dom"]) <= 128
    assert "address_parts" in full["region_digest"][0]
    assert full["region_digest"][0]["samples"] == [long_sample]
    assert full["structural_decisions"][0]["prompt"] == long_sample
    assert len(json.dumps(result)) < len(json.dumps(full))


def test_compact_induction_requires_written_codec_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_samples(monkeypatch)

    with pytest.raises(ValueError, match="requires output_path"):
        tool_codec._induce_page_codec(
            SimpleNamespace(storage=object()),
            {"capture_ids": [11, 12], "detail": "compact"},
        )


def test_autonomous_induction_never_inlines_complete_codec(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_samples(monkeypatch)
    invoked = False

    def forbidden(_samples):
        nonlocal invoked
        invoked = True
        raise AssertionError("induction must not run before output_path is validated")

    monkeypatch.setattr(tool_codec, "induce_page_codec", forbidden)

    with pytest.raises(ValueError, match="output_path is required"):
        tool_codec._induce_page_codec(
            SimpleNamespace(
                phase="build",
                package_path=str(tmp_path),
                storage=object(),
            ),
            {"capture_ids": [11, 12]},
        )

    assert invoked is False


def test_induce_page_codec_rejects_capture_ids_from_mixed_structure_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = {
        21: {
            "capture_id": 21,
            "url": "https://example.com/tags/topic/novels",
            "html": "<main><h1>Novels</h1></main>",
        },
        22: {
            "capture_id": 22,
            "url": "https://example.com/tags/topic/manga",
            "html": "<main><h1>Manga</h1></main>",
        },
    }
    _install_samples(monkeypatch, pages)
    monkeypatch.setattr(
        tool_codec,
        "induce_page_codec",
        lambda _samples: pytest.fail("mixed groups must be rejected before induction"),
    )

    result = tool_codec._induce_page_codec(
        SimpleNamespace(storage=object()),
        {"capture_ids": [21, 22], "detail": "full"},
    )

    assert result["status"] == "error"
    assert result["error"] == "mixed_structure_groups"
    assert result["capture_ids_requested"] == [21, 22]
    assert result["capture_ids_used"] == [21, 22]
    assert [group["capture_ids"] for group in result["induction_groups"]] == [
        [22],
        [21],
    ]
    assert all(group["group_id"] for group in result["induction_groups"])
    assert "at least two different capture IDs" in result["next_action"]
    encoded = json.dumps(result)
    assert "Novels" not in encoded and "Manga" not in encoded
    assert "html" not in encoded


def test_induce_page_codec_atomically_writes_draft_relative_output_without_inlining(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_samples(monkeypatch)
    codec = _codec()
    artifact = {
        "status": "ok",
        "unified": True,
        "form_count": 0,
        "form_names": [],
        "codec_html": codec,
        "region_digest": [{"field": "title", "kind": "var", "presence": 1.0}],
        "structural_decisions": [],
        "samples_used": 2,
    }
    monkeypatch.setattr(
        tool_codec, "induce_page_codec", lambda _samples: dict(artifact)
    )
    context = SimpleNamespace(
        phase="build", package_path=str(tmp_path), storage=object()
    )

    compact = tool_codec._induce_page_codec(
        context,
        {"capture_ids": [11, 12], "output_path": "0.codec.html"},
    )
    full = tool_codec._induce_page_codec(
        context,
        {
            "capture_ids": [11, 12],
            "output_path": "1.codec.html",
            "detail": "full",
        },
    )

    expected_hash = hashlib.sha256(codec.encode("utf-8")).hexdigest()
    for result, relative in ((compact, "0.codec.html"), (full, "1.codec.html")):
        assert "codec_html" not in result
        assert result["codec_source"] == "written"
        assert result["codec_path"] == relative
        assert result["codec_sha256"] == expected_hash
        assert result["codec_chars"] == len(codec)
        assert (tmp_path / relative).read_text(encoding="utf-8") == codec
    assert compact["hole_summary"]["total"] == 1
    assert full["region_digest"]
    assert compact["detail"] == "compact"
    assert full["detail"] == "full"
    assert not list(tmp_path.glob(".*.codec.html.*"))


def test_compact_induction_has_exact_candidate_rows_and_byte_bound(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_samples(monkeypatch)
    codec = _codec()
    generic = [
        {
            "address": f"main:1/section:{index}#var:region_{index}",
            "address_parts": [{"tag": "main"}, {"tag": "section"}],
            "field": f"region_{index}",
            "field_path": f"region_{index}",
            "kind": "var",
            "content_kind": "rich_html",
            "role": "rich_text",
            "presence": 1.0,
            "samples": [f"sample-{index}-" + "x" * 2000],
        }
        for index in range(40)
    ]
    optional = [
        {
            "address": f"main:1#opt:optional_{index}",
            "field": f"optional_{index}",
            "field_path": f"optional_{index}",
            "kind": "opt",
            "role": "optional_region",
            "presence": 0.5,
            "body_fields": [],
        }
        for index in range(40)
    ]
    decisions = [
        {
            "field": f"region_{index}",
            "decision": "review",
            "fallback": "var",
            "reason": "r" * 1000,
            "prompt": "p" * 1000,
            "variants": [
                {
                    "samples": variant + 1,
                    "digest": "d" * 100,
                    "dom": "m" * 2000,
                }
                for variant in range(10)
            ],
        }
        for index in range(9)
    ]
    artifact = {
        "status": "ok",
        "unified": True,
        "form_count": 20,
        "form_names": [f"form_{index}" for index in range(20)],
        "codec_html": codec,
        "region_digest": [*generic, *optional],
        "structural_decisions": decisions,
        "samples_used": 2,
    }
    monkeypatch.setattr(tool_codec, "induce_page_codec", lambda _samples: artifact)
    context = SimpleNamespace(
        phase="build", package_path=str(tmp_path), storage=object()
    )

    compact = tool_codec._induce_page_codec(
        context,
        {"capture_ids": [11, 12], "output_path": "0.codec.html"},
    )
    full = tool_codec._induce_page_codec(
        context,
        {
            "capture_ids": [11, 12],
            "output_path": "1.codec.html",
            "detail": "full",
        },
    )

    assert compact["codec_path"] == "0.codec.html"
    assert compact["codec_chars"] == len(codec)
    assert compact["codec_sha256"] == hashlib.sha256(codec.encode()).hexdigest()
    assert compact["form_summary"] == {
        "count": 20,
        "names": [f"form_{index}" for index in range(12)],
        "names_omitted": 8,
    }
    assert compact["hole_summary"]["total"] == 80
    assert compact["hole_summary"]["kind_counts"] == {"opt": 40, "var": 40}
    assert compact["hole_summary"]["content_kind_counts"] == {
        "none": 40,
        "rich_html": 40,
    }
    assert compact["hole_summary"]["role_counts"] == {
        "optional_region": 40,
        "rich_text": 40,
    }
    for key in ("generic_rich_review", "optional_review"):
        review = compact["hole_summary"][key]
        assert review["count"] == 40
        assert len(review["candidates"]) == 8
        assert review["candidates_omitted"] == 32
        assert all(row["cursor"] for row in review["candidates"])
    structural = compact["structural_summary"]
    assert structural["decision_count"] == 9
    assert len(structural["candidates"]) == 4
    assert structural["candidates_omitted"] == 5
    assert all(len(row["variants"]) == 3 for row in structural["candidates"])
    assert all(row["variants_omitted"] == 7 for row in structural["candidates"])
    payload = json.dumps(
        compact, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    assert len(payload) <= 8_192
    assert b"sample-" not in payload
    assert "region_digest" not in compact
    assert "structural_decisions" not in compact
    assert full["region_digest"] is artifact["region_digest"]
    assert full["structural_decisions"] is artifact["structural_decisions"]
    assert full["form_names"] == artifact["form_names"]


def test_induce_page_codec_refuses_overwrite_by_default_and_replaces_atomically(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_samples(monkeypatch)
    codec = _codec()
    monkeypatch.setattr(
        tool_codec,
        "induce_page_codec",
        lambda _samples: {
            "status": "ok",
            "codec_html": codec,
            "region_digest": [],
            "structural_decisions": [],
        },
    )
    target = tmp_path / "0.codec.html"
    target.write_text("old", encoding="utf-8")
    context = SimpleNamespace(
        phase="build", package_path=str(tmp_path), storage=object()
    )

    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        tool_codec._induce_page_codec(context, {"output_path": "0.codec.html"})
    assert target.read_text(encoding="utf-8") == "old"

    result = tool_codec._induce_page_codec(
        context,
        {"output_path": "0.codec.html", "overwrite": True},
    )

    assert result["codec_path"] == "0.codec.html"
    assert target.read_text(encoding="utf-8") == codec
    assert not list(tmp_path.glob(".0.codec.html.*"))


def test_atomic_codec_write_failure_preserves_existing_target(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "0.codec.html"
    target.write_text("old", encoding="utf-8")

    def fail_replace(_source, _target, **_kwargs) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(tool_codec.os, "replace", fail_replace)
    root_fd, relative, _relative_text, overwrite = tool_codec._induction_output(
        SimpleNamespace(phase="build", package_path=str(tmp_path)),
        {"output_path": "0.codec.html", "overwrite": True},
    )
    try:
        with pytest.raises(OSError, match="replace failed"):
            tool_codec._atomic_write_codec(
                root_fd, relative, "new", overwrite=overwrite
            )
    finally:
        os.close(root_fd)
    assert target.read_text(encoding="utf-8") == "old"
    assert not list(tmp_path.glob(".0.codec.html.*"))


def test_induce_page_codec_output_requires_safe_active_build_draft(tmp_path) -> None:
    (tmp_path / "nested").mkdir()
    (tmp_path / "real").mkdir()
    (tmp_path / "linked").symlink_to(tmp_path / "real", target_is_directory=True)
    build = SimpleNamespace(phase="build", package_path=str(tmp_path))

    with pytest.raises(ValueError, match="active build draft"):
        tool_codec._induction_output(
            SimpleNamespace(phase="select", package_path=str(tmp_path)),
            {"output_path": "0.codec.html"},
        )
    with pytest.raises(ValueError, match="active build draft"):
        tool_codec._induction_output(
            SimpleNamespace(phase="build", package_path=None),
            {"output_path": "0.codec.html"},
        )
    with pytest.raises(ValueError, match="overwrite requires output_path"):
        tool_codec._induction_output(build, {"overwrite": True})
    with pytest.raises(ValueError, match="must be relative"):
        tool_codec._induction_output(
            build, {"output_path": str(tmp_path / "0.codec.html")}
        )
    with pytest.raises(ValueError, match="must not contain"):
        tool_codec._induction_output(build, {"output_path": "../0.codec.html"})
    with pytest.raises(ValueError, match=r"\.codec\.html"):
        tool_codec._induction_output(build, {"output_path": "0.html"})
    with pytest.raises(FileNotFoundError, match="parent does not exist"):
        tool_codec._induction_output(
            build, {"output_path": "missing/0.codec.html"}
        )
    with pytest.raises(PathSafetyError, match="symlink"):
        tool_codec._induction_output(
            build, {"output_path": "linked/0.codec.html"}
        )

    root_fd, path, relative, overwrite = tool_codec._induction_output(
        build, {"output_path": "nested/0.codec.html"}
    )
    try:
        assert path == Path("nested/0.codec.html")
        assert relative == "nested/0.codec.html"
        assert overwrite is False
    finally:
        os.close(root_fd)

    build_root_fd, build_path, _build_relative, _build_overwrite = (
        tool_codec._induction_output(
            SimpleNamespace(phase="build", package_path=str(tmp_path)),
            {"output_path": "nested/1.codec.html"},
        )
    )
    try:
        assert build_path == Path("nested/1.codec.html")
    finally:
        os.close(build_root_fd)


def test_atomic_codec_write_rejects_parent_replaced_by_symlink(tmp_path) -> None:
    draft = tmp_path / "draft"
    nested = draft / "nested"
    outside = tmp_path / "outside"
    nested.mkdir(parents=True)
    outside.mkdir()
    root_fd, relative, _relative_text, overwrite = tool_codec._induction_output(
        SimpleNamespace(phase="build", package_path=str(draft)),
        {"output_path": "nested/0.codec.html"},
    )
    nested.rename(draft / "held")
    nested.symlink_to(outside, target_is_directory=True)

    try:
        with pytest.raises(PathSafetyError, match="symlink"):
            tool_codec._atomic_write_codec(
                root_fd, relative, "escaped", overwrite=overwrite
            )
    finally:
        os.close(root_fd)

    assert not (outside / "0.codec.html").exists()
    assert not list(outside.glob(".0.codec.html.*"))
    assert not list((draft / "held").glob(".0.codec.html.*"))


def test_validate_codec_reads_draft_path_and_returns_compact_batch(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codec_path = tmp_path / "0.codec.html"
    codec_path.write_text(_codec(), encoding="utf-8")
    _install_samples(monkeypatch)
    context = SimpleNamespace(
        package_path=str(tmp_path), apex_hostname="example.com", storage=object()
    )

    result = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [12, 11]},
    )

    assert result["status"] == "ok"
    assert result["checks"] == {
        "parse": True,
        "text_fixed_point": True,
        "stored_addresses": True,
        "governance": True,
        "compile": True,
        "shared_markup": True,
    }
    assert result["codec_source"] == "path"
    assert result["codec_path"] == "0.codec.html"
    assert [page["capture_id"] for page in result["pages"]] == [12, 11]
    assert all(
        page["status"] == "ok" and page["round_trip"] is True
        for page in result["pages"]
    )
    assert all("assertion" not in page for page in result["pages"])
    assert all("field_keys" not in page for page in result["pages"])
    assert all(page["field_key_count"] == 2 for page in result["pages"])
    assert result["quality"]["round_trip_rate"] == 1.0
    assert result["quality"]["field_keys"] == ["slug", "title"]
    assert result["live_contract"] == {
        "record_types": ["type-0"],
        "fields": ["source_url", "slug", "title"],
        "field_count": 3,
        "offset": 0,
        "returned": 3,
        "omitted": 0,
        "next_offset": None,
        "field_namespace": "flat_record_schema",
        "extraction_paths_are_not_declaration_fields": True,
    }
    assert result["shared_markup"] == {
        "candidate_count": 0,
        "must_lift_count": 0,
        "must_lift_fields": [],
        "must_lift_fields_omitted": 0,
        "targets": [],
        "targets_omitted": 0,
        "instruction": (
            "lift shared DOM tags/literals into codec structure; "
            "a whole-page rich var is not semantic coverage"
        ),
    }

    full = tool_codec._validate_codec(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [12, 11],
            "detail": "full",
        },
    )
    assert all(page["field_keys"] == ["slug", "title"] for page in full["pages"])
    assert full["live_contract"]["fields"] == ["slug", "source_url", "title"]
    assert full["live_contract"]["returned"] == 3
    assert full["live_contract"]["omitted"] == 0


def test_canonicalize_codec_atomically_rewrites_existing_draft_codec(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    canonical = _codec()
    noncanonical = canonical.replace(
        '"codec_version": 1',
        '"codec_version":1',
        1,
    )
    assert noncanonical != canonical
    path.write_text(noncanonical, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    result = tool_codec._canonicalize_codec(
        context,
        {"codec_path": "0.codec.html"},
    )
    again = tool_codec._canonicalize_codec(
        context,
        {"codec_path": "0.codec.html"},
    )

    assert result["status"] == "ok"
    assert result["changed"] is True
    assert result["before_sha256"] != result["after_sha256"]
    assert result["text_fixed_point"] is True
    assert result["next_tool"] == "validate_codec"
    assert path.read_text(encoding="utf-8") == canonical
    assert again["changed"] is False
    assert again["before_sha256"] == again["after_sha256"]


def test_canonicalize_codec_is_confined_to_active_write_draft(tmp_path) -> None:
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match="must not contain"):
        tool_codec._canonicalize_codec(
            context,
            {"codec_path": "../escape.codec.html"},
        )
    with pytest.raises(FileNotFoundError):
        tool_codec._canonicalize_codec(
            context,
            {"codec_path": "missing.codec.html"},
        )


def test_edit_codec_contract_applies_semantic_contract_and_field_actions(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    path.write_text(_codec(), encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    result = tool_codec._edit_codec_contract(
        context,
        {
            "codec_path": "0.codec.html",
            "page_type": "article-detail",
            "field_actions": [
                {"action": "rename", "field": "title", "new_field": "headline"},
                {"action": "opaque", "field": "slug"},
            ],
            "contract": {
                "record_schema": {
                    "record_type": "article",
                    "required_fields": ["source_url", "headline"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
                "semantic_policy": {
                    "useful_data": ["headline"],
                    "noise_even_if_variable": ["slug"],
                },
                "runtime_asserts": {"body_not_empty": False},
            },
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))
    holes = {hole.field: hole for hole in edited.walk_holes()}

    assert result["status"] == "ok"
    assert result["changed"] is True
    assert result["page_type"] == "article-detail"
    assert result["next_tool"] == "validate_codec"
    assert edited.page_type == "article-detail"
    assert edited.meta["record_schema"]["required_fields"] == [
        "source_url",
        "headline",
    ]
    assert "headline" in holes
    assert holes["slug"].opaque is True


def test_edit_codec_contract_verifies_equal_relations_before_deriving(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "0.codec.html"
    path.write_text(
        to_codec_html(
            Template(
                parts=[
                    "<main><b>",
                    Hole(field="first"),
                    "</b><i>",
                    Hole(field="second"),
                    "</i></main>",
                ]
            )
        ),
        encoding="utf-8",
    )
    _install_samples(
        monkeypatch,
        {
            11: {
                "capture_id": 11,
                "url": "https://example.com/11",
                "html": "<main><b>A</b><i>A</i></main>",
            },
            12: {
                "capture_id": 12,
                "url": "https://example.com/12",
                "html": "<main><b>B</b><i>B</i></main>",
            },
        },
    )
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
        storage=object(),
    )

    result = tool_codec._edit_codec_contract(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "equal_relations": [
                {"source_field": "first", "target_field": "second"}
            ],
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))
    target = next(hole for hole in edited.walk_holes() if hole.field == "second")

    assert result["status"] == "ok"
    assert target.derive == ["identity", {"field": "first"}]
    assert result["applied"] == [
        {
            "action": "derive_identity",
            "path": "second",
            "field": "second",
            "source_field": "first",
            "verified_capture_ids": [11, 12],
        }
    ]


def test_validate_codec_rejects_unexplained_round_trip_residual(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = Template(parts=['<li class="known">', Hole(field="value"), "</li>"])
    codec = to_codec_html(
        Template(
            parts=[
                "<main><ul>",
                Hole(field="items", kind="iter", item=item, count=(0, 0, 2)),
                "</ul></main>",
            ]
        )
    )
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")
    _install_samples(
        monkeypatch,
        {
            11: {
                "capture_id": 11,
                "url": "https://example.com/11",
                "html": '<main><ul><li class="new">X</li></ul></main>',
            }
        },
    )
    result = tool_codec._validate_codec(
        SimpleNamespace(
            package_path=str(tmp_path),
            apex_hostname="example.com",
            storage=object(),
        ),
        {"codec_path": "0.codec.html", "capture_ids": [11]},
    )

    assert result["status"] == "validation_failed"
    assert result["reason"] == "unexplained_residual_must_be_declared"
    assert result["pages"][0]["passed"] is False
    assert result["pages"][0]["failure_reason"] == "unexplained_residual"


def test_validate_codec_returns_bounded_round_trip_difference_in_both_details(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codec_path = tmp_path / "0.codec.html"
    codec_path.write_text(_codec(), encoding="utf-8")
    _install_samples(monkeypatch)
    monkeypatch.setattr(tool_codec, "residual_round_trip_equal", lambda *_args: False)
    context = SimpleNamespace(
        package_path=str(tmp_path), apex_hostname="example.com", storage=object()
    )

    compact = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11]},
    )
    full = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11], "detail": "full"},
    )

    compact_evidence = compact["pages"][0]["round_trip_difference"]
    full_evidence = full["pages"][0]["round_trip_difference"]
    assert compact_evidence == full_evidence
    assert compact_evidence["reason"] == (
        "round_trip_predicate_false_without_reconstruction_difference"
    )
    assert compact_evidence["original_page"]["truncated"] is True
    assert "text" not in compact_evidence["original_page"]


def test_validate_compact_has_exact_page_rows_and_byte_bound(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    field_count = 80
    parts: list[str | Hole] = ["<main>"]
    html_parts = ["<main>"]
    for index in range(field_count):
        parts.extend(
            [f'<span data-index="{index}">', Hole(field=f"field_{index}"), "</span>"]
        )
        html_parts.extend([f'<span data-index="{index}">', f"value-{index}", "</span>"])
    parts.append("</main>")
    html_parts.append("</main>")
    codec = to_codec_html(Template(parts=parts))
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")
    pages = {
        capture_id: {
            "capture_id": capture_id,
            "url": f"https://example.com/{capture_id}",
            "html": "".join(html_parts),
        }
        for capture_id in range(1, 31)
    }
    _install_samples(monkeypatch, pages)
    context = SimpleNamespace(
        package_path=str(tmp_path), apex_hostname="example.com", storage=object()
    )

    result = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": list(range(1, 31))},
    )

    assert result["status"] == "ok"
    assert len(result["pages"]) == 30
    assert all("field_keys" not in page for page in result["pages"])
    assert all(page["field_key_count"] == field_count for page in result["pages"])
    all_fields = [
        f"field_{index}"
        for index in sorted(range(field_count), key=lambda i: f"field_{i}")
    ]
    assert result["quality"]["field_key_count"] == field_count
    assert result["quality"]["field_keys"] == all_fields[:16]
    assert result["quality"]["field_keys_omitted"] == field_count - 16
    payload = json.dumps(
        result, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    assert len(payload) <= 6_144


def test_compact_live_contract_pages_five_thousand_fields_without_loss() -> None:
    bulk_fields = [
        f"optional_{index:04d}_{'x' * 120}"
        for index in range(4_996)
    ]
    runtime_fields = ["runtime_primary", "runtime_secondary"]
    template = SimpleNamespace(
        meta={
            "record_schema": {
                "record_type": "large_record",
                "required_fields": ["required_primary", "source_url"],
                "optional_fields": [*runtime_fields, *bulk_fields],
                "key_fields": ["source_url"],
            },
            "runtime_enrichment": {"fields": runtime_fields},
        }
    )
    expected_fields = {
        "source_url",
        "required_primary",
        *runtime_fields,
        *bulk_fields,
    }

    first = tool_codec._codec_live_contract_summary(
        template,
        detail="compact",
    )

    assert first["record_types"] == ["large_record"]
    assert first["field_count"] == 5_000
    assert first["fields"][:4] == [
        "source_url",
        "required_primary",
        "runtime_primary",
        "runtime_secondary",
    ]
    assert first["returned"] < 64  # The byte budget binds before the count cap.
    assert first["omitted"] == 5_000 - first["returned"]
    assert first["next_offset"] == first["returned"]
    assert len(
        json.dumps(
            first,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ) <= 6_144

    seen: list[str] = []
    offset = 0
    while True:
        page = tool_codec._codec_live_contract_summary(
            template,
            detail="compact",
            offset=offset,
        )
        assert page["offset"] == offset
        assert page["returned"] == len(page["fields"])
        assert page["field_count"] == offset + page["returned"] + page["omitted"]
        seen.extend(page["fields"])
        next_offset = page["next_offset"]
        if next_offset is None:
            break
        assert isinstance(next_offset, int) and next_offset > offset
        offset = next_offset

    assert len(seen) == 5_000
    assert len(set(seen)) == 5_000
    assert set(seen) == expected_fields

    full = tool_codec._codec_live_contract_summary(
        template,
        detail="full",
        offset=4_999,
        limit=1,
    )
    assert full["fields"] == sorted(expected_fields)
    assert full["field_count"] == full["returned"] == 5_000
    assert full["offset"] == 0
    assert full["omitted"] == 0
    assert full["next_offset"] is None
    assert full["runtime_enrichment_fields"] == runtime_fields


def test_validate_codec_rejects_r17_style_duplicate_attr_addresses(
    tmp_path,
) -> None:
    (tmp_path / "0.codec.html").write_text(
        _duplicate_attr_codec(), encoding="utf-8"
    )
    context = SimpleNamespace(
        package_path=str(tmp_path), apex_hostname="example.com", storage=object()
    )

    result = tool_codec._validate_codec(context, {"codec_path": "0.codec.html"})

    assert result["status"] == "invalid_codec"
    assert result["checks"] == {
        "parse": True,
        "text_fixed_point": True,
        "stored_addresses": False,
        "governance": None,
        "compile": None,
        "shared_markup": None,
    }
    assert result["error"]["stage"] == "stored_addresses"
    assert "prove equal => keep first stored" in result["error"]["message"]
    assert result["duplicate_stored_addresses"] == [
        {
            "address": "$.a_title",
            "count": 3,
            "positions": ["root#0", "root#1", "root#2"],
            "positions_omitted": 0,
        }
    ]
    assert result["duplicate_stored_address_targets"] == ["$.a_title"]
    assert result["duplicate_stored_address_target_summary"] == {
        "total": 1,
        "returned": 1,
        "truncated": False,
    }


def test_validate_codec_rejects_whole_page_rich_var_with_shared_markup(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codec = to_codec_html(
        Template(
            parts=["<main>", Hole(field="content", content_kind="rich_html"), "</main>"]
        )
    )
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")
    pages = {
        11: {
            "capture_id": 11,
            "url": "https://example.com/a",
            "html": "<main><article><h1>Alpha</h1><p>Body A</p></article></main>",
        },
        12: {
            "capture_id": 12,
            "url": "https://example.com/b",
            "html": "<main><article><h1>Beta</h1><p>Body B</p></article></main>",
        },
    }
    _install_samples(monkeypatch, pages)
    context = SimpleNamespace(
        package_path=str(tmp_path), apex_hostname="example.com", storage=object()
    )

    result = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )

    # Round-trip alone can succeed while a single variable stores the entire
    # article DOM.  The shared-markup audit turns that into a repairable fail.
    assert result["status"] == "validation_failed"
    assert result["reason"] == "shared_markup_must_be_lifted"
    assert result["checks"]["shared_markup"] is False
    assert all(page["passed"] is True for page in result["pages"])
    assert result["live_contract"]["fields"] == ["source_url", "content"]
    assert result["shared_markup"] == {
        "candidate_count": 1,
        "must_lift_count": 1,
        "must_lift_fields": ["content"],
        "must_lift_fields_omitted": 0,
        "targets": [
            {
                "field": "content",
                "present_on": 2,
                "markup_values": 2,
                "common_tags": ["article", "h1", "p"],
                "common_shape_total": 6,
                "common_shape_truncated": False,
            }
        ],
        "targets_omitted": 0,
        "instruction": (
            "lift shared DOM tags/literals into codec structure; "
            "a whole-page rich var is not semantic coverage"
        ),
    }


def test_compact_shared_markup_field_echo_is_bounded_but_full_is_complete() -> None:
    targets = [
        {
            "field": f"field_{index:04d}",
            "present_on": 2,
            "markup_values": 2,
        }
        for index in range(5_000)
    ]
    audit = {
        "candidate_count": len(targets),
        "must_lift_count": len(targets),
        "must_lift_shared_markup": targets,
    }

    compact = tool_codec._compact_shared_markup_audit(audit, detail="compact")
    full = tool_codec._compact_shared_markup_audit(audit, detail="full")

    assert compact["must_lift_fields"] == [
        f"field_{index:04d}" for index in range(12)
    ]
    assert compact["must_lift_fields_omitted"] == 4_988
    assert len(compact["targets"]) == 12
    assert compact["targets_omitted"] == 4_988
    assert len(
        json.dumps(compact, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ) <= 4_096
    assert full["must_lift_fields"] == [
        f"field_{index:04d}" for index in range(5_000)
    ]
    assert full["must_lift_fields_omitted"] == 0


def test_validate_codec_returns_all_r17_scale_collision_targets() -> None:
    result = tool_codec._validate_codec(
        SimpleNamespace(apex_hostname="example.com"),
        {"codec_html": _many_duplicate_attr_codec()},
    )

    assert result["status"] == "invalid_codec"
    assert result["error"]["stage"] == "stored_addresses"
    assert len(result["error"]["message"]) <= 300
    assert result["duplicate_stored_address_target_summary"] == {
        "total": 27,
        "returned": 27,
        "truncated": False,
    }
    assert result["duplicate_stored_address_targets"] == [
        f"$.attr_{index}" for index in sorted(range(27), key=lambda value: f"attr_{value}")
    ]


def test_validate_codec_reports_missing_and_compact_drift(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "0.codec.html").write_text(_codec(), encoding="utf-8")
    pages = _samples()
    pages[11] = {
        "capture_id": 11,
        "url": "https://example.com/a",
        "html": "<main><p>changed</p></main>",
    }
    _install_samples(monkeypatch, pages)
    context = SimpleNamespace(
        package_path=str(tmp_path), apex_hostname="example.com", storage=object()
    )

    result = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 99]},
    )

    assert result["status"] == "validation_failed"
    assert result["pages"][0]["status"] == "route_mismatch"
    assert 0 < len(result["pages"][0]["drift_hint"]) <= 300
    assert result["pages"][1]["status"] == "not_found"
    assert result["quality"]["passed_count"] == 0


def test_codec_path_is_confined_to_active_draft(tmp_path) -> None:
    context = SimpleNamespace(package_path=str(tmp_path), apex_hostname="example.com")

    with pytest.raises(PathSafetyError, match="escapes root"):
        tool_codec._validate_codec(context, {"codec_path": "../escape.codec.html"})
    with pytest.raises(ValueError, match="must be relative"):
        tool_codec._validate_codec(
            context, {"codec_path": str(tmp_path / "0.codec.html")}
        )
    with pytest.raises(ValueError, match="exactly one"):
        tool_codec._validate_codec(
            context,
            {"codec_path": "0.codec.html", "codec_html": _codec()},
        )


def test_profile_and_relation_scan_accept_codec_path_and_default_compact(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "0.codec.html").write_text(_codec(), encoding="utf-8")
    pages = _samples()
    pages[11] = {
        **pages[11],
        "html": f"<main><h1>{'A' * 400}</h1><span>{'A' * 400}</span></main>",
    }
    pages[12] = {
        **pages[12],
        "html": f"<main><h1>{'B' * 400}</h1><span>{'B' * 400}</span></main>",
    }
    _install_samples(monkeypatch, pages)
    context = SimpleNamespace(package_path=str(tmp_path), storage=object())

    profile = tool_codec._profile_codec_holes(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )
    relations = tool_codec._scan_codec_relations(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )
    full_relations = tool_codec._scan_codec_relations(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12], "detail": "full"},
    )

    assert profile["detail"] == "compact"
    assert profile["holes"] == []
    assert profile["hole_summary"]["hole_count"] == 2
    assert profile["hole_summary"]["presence_counts"] == {"2": 2}
    assert relations["detail"] == "compact"
    assert relations["equal_pairs"]
    assert "vocabulary" not in relations
    assert "vocabulary" in full_relations


def test_compact_relation_scan_pages_and_focuses_without_losing_candidates(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "0.codec.html").write_text(_codec(), encoding="utf-8")
    _install_samples(monkeypatch)
    equal_pairs = [
        {
            "assert": "equal",
            "fields": [f"field_{index}", f"copy_{index}"],
            "verified_on": 2,
        }
        for index in range(18)
    ]
    derive_candidates = [
        {
            "field": f"derived_{index}",
            "fn": ["urljoin"],
            "fields": [f"base_{index}", f"path_{index}"],
            "verified_on": 2,
        }
        for index in range(7)
    ]
    monkeypatch.setattr(
        tool_codec,
        "scan_codec_relations",
        lambda _codec, _samples: {
            "status": "ok",
            "sample_count": 2,
            "equal_pairs": equal_pairs,
            "derive_candidates": derive_candidates,
            "vocabulary": {"urljoin": [2, 2]},
        },
    )
    context = SimpleNamespace(package_path=str(tmp_path), storage=object())

    first = tool_codec._scan_codec_relations(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )
    second = tool_codec._scan_codec_relations(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "relation_offset": first["relation_summary"]["next_relation_offset"],
        },
    )
    third = tool_codec._scan_codec_relations(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "relation_offset": second["relation_summary"]["next_relation_offset"],
        },
    )
    focused = tool_codec._scan_codec_relations(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "fields": ["copy_4"],
        },
    )

    assert first["relation_summary"] == {
        "equal_pair_count": 18,
        "derive_candidate_count": 7,
        "relation_count": 25,
        "offset": 0,
        "returned": 12,
        "omitted_before": 0,
        "omitted_after": 13,
        "next_relation_offset": 12,
    }
    returned = sum(
        len(page["equal_pairs"]) + len(page["derive_candidates"])
        for page in (first, second, third)
    )
    assert returned == 25
    assert "next_relation_offset" not in third["relation_summary"]
    assert focused["requested_fields"] == ["copy_4"]
    assert focused["equal_pairs"] == [equal_pairs[4]]
    assert focused["derive_candidates"] == []


def test_profile_fields_focuses_mixed_markup_with_literal_context(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codec = to_codec_html(
        Template(
            parts=[
                "<table><tr><th>Brand</th><td>",
                Hole(field="region_1", content_kind="rich_html"),
                "</td></tr><tr><th>SKU</th><td>",
                Hole(field="region_2"),
                "</td></tr></table>",
            ]
        )
    )
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")
    pages = {
        11: {
            "capture_id": 11,
            "html": (
                "<table><tr><th>Brand</th><td>Acme</td></tr>"
                "<tr><th>Line</th><td>Pro</td></tr>"
                "<tr><th>SKU</th><td>A-1</td></tr></table>"
            ),
        },
        12: {
            "capture_id": 12,
            "html": (
                "<table><tr><th>Brand</th><td>Beta</td></tr>"
                "<tr><th>Line</th><td>Max</td></tr>"
                "<tr><th>SKU</th><td>B-2</td></tr></table>"
            ),
        },
    }
    _install_samples(monkeypatch, pages)
    context = SimpleNamespace(package_path=str(tmp_path), storage=object())

    compact = tool_codec._profile_codec_holes(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )
    mixed = next(row for row in compact["holes"] if row["field"] == "region_1")
    assert mixed["markup_values"] == 2
    assert "markup" not in mixed and "literal_context" not in mixed

    focused = tool_codec._profile_codec_holes(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "fields": ["region_1", "missing"],
        },
    )

    assert focused["requested_fields"] == ["region_1", "missing"]
    assert focused["missing_fields"] == ["missing"]
    assert [row["field"] for row in focused["holes"]] == ["region_1"]
    row = focused["holes"][0]
    assert row["literal_context"] == {"before": "Brand", "after": "SKU"}
    markup = row["markup"]
    assert markup["profiled_values"] == 2
    assert markup["tagged_values"] == 2
    assert markup["shape_count"] == 1
    assert markup["common_tags"] == ["td", "th", "tr"]
    assert markup["must_lift_shared_markup"] is True
    assert markup["common_shape"] == [
        {"kind": "close", "tag": "td"},
        {"kind": "close", "tag": "tr"},
        {"kind": "open", "tag": "tr"},
        {"kind": "open", "tag": "th"},
        {"kind": "close", "tag": "th"},
        {"kind": "open", "tag": "td"},
    ]
    assert all("<th>Line</th>" in value for value in row["values"])


def test_focused_profile_centers_long_nested_script_evidence_on_mid_value_markup(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codec = to_codec_html(
        Template(
            parts=[
                "<main>",
                Hole(
                    field="region_49",
                    kind="opt",
                    body=Template(
                        parts=[
                            "<script>prefix;",
                            Hole(field="script", content_kind="rich_html"),
                            ";suffix</script>",
                        ]
                    ),
                ),
                "</main>",
            ]
        )
    )
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")
    values = {
        capture_id: (
            "x" * 1_200
            + f'var card="<img src=\"/{capture_id}.jpg\" /><span>Camera {capture_id}</span>";'
            + "y" * 1_200
        )
        for capture_id in (11, 12)
    }
    _install_samples(
        monkeypatch,
        {
            capture_id: {
                "capture_id": capture_id,
                "html": f"<main><script>prefix;{value};suffix</script></main>",
            }
            for capture_id, value in values.items()
        },
    )

    focused = tool_codec._profile_codec_holes(
        SimpleNamespace(package_path=str(tmp_path), storage=object()),
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "fields": ["region_49.script"],
        },
    )

    row = focused["holes"][0]
    assert row["field"] == "region_49.script"
    assert row["value_origin"] == {"kind": "raw_text", "element": "script"}
    assert all("<img" not in excerpt for excerpt in row["values"])
    assert row["markup"]["common_tags"] == ["img", "span"]
    assert row["markup"]["must_lift_shared_markup"] is False
    assert row["markup"]["excluded_reason"] == "raw_text_value"
    samples = row["markup_samples"]
    assert len(samples) == 2
    for capture_id, sample in zip((11, 12), samples, strict=True):
        assert sample["chars"] == len(values[capture_id])
        assert sample["sha256"] == hashlib.sha256(values[capture_id].encode()).hexdigest()
        assert sample["truncated"] is True
        assert sample["range"][0] > 0
        assert sample["anchor_tags"] == ["img", "span"]
        assert "<img" in sample["excerpt"]
        assert "<span>Camera" in sample["excerpt"]


def test_unclosed_title_does_not_poison_later_dom_markup_origins(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codec = to_codec_html(
        Template(
            parts=[
                "<html><head><TITLE>",
                Hole(field="page_title"),
                "<script>head();</script></head><body><p>",
                Hole(field="region_6", content_kind="rich_html"),
                "</p><div>",
                Hole(field="region_18", content_kind="rich_html"),
                "</div>",
                Hole(
                    field="region_49",
                    kind="opt",
                    body=Template(
                        parts=[
                            "<script>prefix;",
                            Hole(field="script", content_kind="rich_html"),
                            ";suffix</script>",
                        ]
                    ),
                ),
                "</body></html>",
            ]
        )
    )
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")
    pages = {
        11: {
            "capture_id": 11,
            "html": (
                "<html><head><TITLE>Alpha<script>head();</script></head><body>"
                "<p><span>A</span><a>A</a></p>"
                "<div><input><a><img></a></div>"
                '<script>prefix;var card="<img><span>A</span>";suffix</script>'
                "</body></html>"
            ),
        },
        12: {
            "capture_id": 12,
            "html": (
                "<html><head><TITLE>Beta<script>head();</script></head><body>"
                "<p><span>B</span><div>X</div><a>B</a></p>"
                "<div><input><div></div><a><img></a></div>"
                '<script>prefix;var card="<img><span>B</span>";suffix</script>'
                "</body></html>"
            ),
        },
    }
    _install_samples(monkeypatch, pages)

    result = tool_codec._profile_codec_holes(
        SimpleNamespace(package_path=str(tmp_path), storage=object()),
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "fields": ["page_title", "region_6", "region_18", "region_49.script"],
        },
    )

    rows = {row["field"]: row for row in result["holes"]}
    assert rows["page_title"]["value_origin"] == {
        "kind": "raw_text",
        "element": "title",
    }
    for field in ("region_6", "region_18"):
        assert "value_origin" not in rows[field]
        assert "excluded_reason" not in rows[field]["markup"]
        assert rows[field]["markup"]["shape_count"] == 2
        assert rows[field]["markup"]["common_shape"]
        assert rows[field]["markup"]["must_lift_shared_markup"] is True
    script = rows["region_49.script"]
    assert script["value_origin"] == {"kind": "raw_text", "element": "script"}
    assert script["markup"]["excluded_reason"] == "raw_text_value"
    assert script["markup"]["must_lift_shared_markup"] is False


def test_profile_excludes_attribute_and_comment_values_from_dom_shared_markup(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codec = to_codec_html(
        Template(
            parts=[
                '<main><a title="',
                Hole(field="label"),
                '"><!--',
                Hole(field="note"),
                "--></a></main>",
            ]
        )
    )
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")
    _install_samples(
        monkeypatch,
        {
            capture_id: {
                "capture_id": capture_id,
                "html": (
                    f'<main><a title="<span>Label {capture_id}</span>">'
                    f'<!--<img src="/{capture_id}.jpg">--></a></main>'
                ),
            }
            for capture_id in (11, 12)
        },
    )

    result = tool_codec._profile_codec_holes(
        SimpleNamespace(package_path=str(tmp_path), storage=object()),
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "fields": ["label", "note"],
        },
    )

    rows = {row["field"]: row for row in result["holes"]}
    assert rows["label"]["value_origin"] == {
        "kind": "attribute",
        "element": "a",
        "attribute": "title",
    }
    assert rows["label"]["markup"]["excluded_reason"] == "attribute_value"
    assert rows["label"]["markup"]["must_lift_shared_markup"] is False
    assert rows["note"]["value_origin"] == {"kind": "comment"}
    assert rows["note"]["markup"]["excluded_reason"] == "comment_value"
    assert rows["note"]["markup"]["must_lift_shared_markup"] is False


def test_common_shape_reports_total_when_ordered_evidence_is_truncated() -> None:
    value = "<i></i>" * 21

    candidate = shared_markup_candidate(
        {
            "field": "region",
            "present_on": 2,
            "occurrences": 2,
            "distinct": 1,
            "values": [value, value],
        }
    )

    assert candidate is not None
    assert len(candidate["common_shape"]) == 40
    assert candidate["common_shape_total"] == 42
    assert candidate["common_shape_truncated"] is True


def test_common_shape_is_balanced_deterministic_across_different_shapes() -> None:
    values = [
        "<div><span>A</span><i></i></div>",
        "<div><span>B</span><b></b><em></em></div>",
        "<div><span>C</span><strong></strong></div>",
    ]

    forward = markup_profile(values)
    reverse = markup_profile(list(reversed(values)))

    assert forward == reverse
    assert forward["shape_count"] == 3
    assert forward["common_tags"] == ["span"]
    assert forward["common_shape"] == [
        {"kind": "open", "tag": "span"},
        {"kind": "close", "tag": "span"},
    ]
    assert forward["must_lift_shared_markup"] is True


def test_common_shape_preserves_aligned_ababa_repetition() -> None:
    repeated = "<img><br><img><br><img>"
    profile = markup_profile([repeated, repeated + "<hr>"])

    assert [item["tag"] for item in profile["common_shape"]] == [
        "img",
        "br",
        "img",
        "br",
        "img",
    ]
    assert profile["common_shape_total"] == 5
    assert profile["must_lift_shared_markup"] is True


def test_shifted_ababa_does_not_create_false_mandatory_shape() -> None:
    profile = markup_profile(
        [
            "<img><br><img><br><img>",
            "<br><img><br><img><br>",
        ]
    )

    assert profile["shape_count"] == 2
    assert profile["common_shape"] == []
    assert profile["common_tags"] == []
    assert profile["must_lift_shared_markup"] is False


def test_common_shape_scales_with_long_rich_shape_tokens() -> None:
    base = "<span>x</span>" * 300
    profile = markup_profile([base, base + "<em>tail</em>"])

    assert profile["common_shape_total"] == 600
    assert profile["common_shape_truncated"] is True
    assert profile["must_lift_shared_markup"] is True


def test_compact_profile_pages_markup_and_keeps_small_plain_semantic_digest(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain_count = 7
    markup_count = 15
    parts: list[str | Hole] = ["<main>"]
    first_html = ["<main>"]
    second_html = ["<main>"]
    for index in range(plain_count):
        prefix = f'<p data-plain="{index}"><b>Label {index}</b>'
        parts.extend([prefix, Hole(field=f"region_{index + 1}"), "</p>"])
        first_html.extend([prefix, f"Alpha {index}", "</p>"])
        second_html.extend([prefix, f"Beta {index}", "</p>"])
    for index in range(markup_count):
        prefix = f'<section data-rich="{index}">'
        parts.extend(
            [
                prefix,
                Hole(field=f"region_{100 + index}", content_kind="rich_html"),
                "</section>",
            ]
        )
        first_html.extend([prefix, f"<em>Alpha {index}</em>", "</section>"])
        second_html.extend([prefix, f"<em>Beta {index}</em>", "</section>"])
    parts.append("</main>")
    first_html.append("</main>")
    second_html.append("</main>")
    codec = to_codec_html(Template(parts=parts))
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")
    _install_samples(
        monkeypatch,
        {
            11: {"capture_id": 11, "html": "".join(first_html)},
            12: {"capture_id": 12, "html": "".join(second_html)},
        },
    )
    context = SimpleNamespace(package_path=str(tmp_path), storage=object())

    first = tool_codec._profile_codec_holes(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )
    second = tool_codec._profile_codec_holes(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "markup_offset": 6,
        },
    )
    third = tool_codec._profile_codec_holes(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "markup_offset": 12,
        },
    )

    summary = first["hole_summary"]
    assert summary["hole_count"] == plain_count + markup_count
    assert summary["plain_candidate_count"] == plain_count
    assert summary["plain_candidates_omitted"] == 1
    assert [row["field"] for row in summary["plain_candidates"]] == [
        f"region_{index}" for index in range(1, 7)
    ]
    assert all(row.get("literal_context") for row in summary["plain_candidates"])
    assert summary["markup_candidate_count"] == markup_count
    assert summary["markup_returned"] == 6
    assert summary["next_markup_offset"] == 6
    assert len(first["holes"]) == 6
    assert len(second["holes"]) == 6
    assert second["hole_summary"]["next_markup_offset"] == 12
    assert len(third["holes"]) == 3
    assert "next_markup_offset" not in third["hole_summary"]
    assert {
        row["field"]
        for row in [*first["holes"], *second["holes"], *third["holes"]]
    } == {f"region_{100 + index}" for index in range(markup_count)}
    assert all(
        "values" not in row and "profile" not in row
        for row in [*first["holes"], *second["holes"], *third["holes"]]
    )
    assert len(json.dumps(first, ensure_ascii=False)) < 4500

    focused = tool_codec._profile_codec_holes(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [11, 12],
            "fields": ["region_1", "region_100"],
        },
    )
    by_field = {row["field"]: row for row in focused["holes"]}
    assert by_field["region_1"]["literal_context"]["before"] == "Label 0"
    assert by_field["region_1"]["values"] == ["Alpha 0", "Beta 0"]
    assert by_field["region_100"]["markup"]["tagged_values"] == 2
    assert by_field["region_100"]["values"] == [
        "<em>Alpha 0</em>",
        "<em>Beta 0</em>",
    ]


def test_profile_fields_rejects_invalid_or_duplicate_paths(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "0.codec.html").write_text(_codec(), encoding="utf-8")
    _install_samples(monkeypatch)
    context = SimpleNamespace(package_path=str(tmp_path), storage=object())

    with pytest.raises(ValueError, match="1..12"):
        tool_codec._profile_codec_holes(context, {"codec_path": "0.codec.html", "fields": []})
    with pytest.raises(ValueError, match="unique"):
        tool_codec._profile_codec_holes(
            context,
            {"codec_path": "0.codec.html", "fields": ["title", "title"]},
        )
    with pytest.raises(ValueError, match="cannot be combined"):
        tool_codec._profile_codec_holes(
            context,
            {
                "codec_path": "0.codec.html",
                "fields": ["title"],
                "markup_offset": 1,
            },
        )


def test_edit_codec_contract_assert_scope_and_unopaque(tmp_path) -> None:
    body = Template(parts=["<nav>menu</nav>"])
    path = tmp_path / "0.codec.html"
    path.write_text(
        to_codec_html(
            Template(
                parts=[
                    "<main><h1>",
                    Hole(field="title"),
                    "</h1>",
                    Hole(field="scope", kind="scope", body=body, assert_depth="none"),
                    "<span>",
                    Hole(field="slug", opaque=True),
                    "</span></main>",
                ]
            )
        ),
        encoding="utf-8",
    )
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    result = tool_codec._edit_codec_contract(
        context,
        {
            "codec_path": "0.codec.html",
            "field_actions": [
                {
                    "action": "assert_scope",
                    "field": "scope",
                    "assert_depth": "structure",
                },
                {"action": "unopaque", "field": "slug"},
            ],
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))
    holes = {hole.field: hole for hole in edited.walk_holes()}

    assert result["status"] == "ok"
    assert result["changed"] is True
    assert holes["scope"].assert_depth == "structure"
    assert holes["scope"].extract is True
    assert holes["slug"].opaque is False
    assert result["applied"][0]["old_assert_depth"] == "none"


def test_edit_codec_contract_assert_scope_rejects_non_scope_and_bad_depth(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    path.write_text(_codec(), encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match="not a scope"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "field_actions": [
                    {
                        "action": "assert_scope",
                        "field": "title",
                        "assert_depth": "structure",
                    }
                ],
            },
        )
    with pytest.raises(ValueError, match="assert_depth"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "field_actions": [
                    {"action": "assert_scope", "field": "title"}
                ],
            },
        )
