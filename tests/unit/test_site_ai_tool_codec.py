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
            "url": "https://example.com/a",
            "html": "<main><h1>Alpha</h1><span>alpha</span></main>",
        },
        12: {
            "capture_id": 12,
            "url": "https://example.com/b",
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
            phase="write", package_path=str(tmp_path), storage=object()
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
        phase="write", package_path=str(tmp_path), storage=object()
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
        phase="write", package_path=str(tmp_path), storage=object()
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
        phase="write", package_path=str(tmp_path), storage=object()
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
        SimpleNamespace(phase="write", package_path=str(tmp_path)),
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


def test_induce_page_codec_output_requires_safe_active_write_draft(tmp_path) -> None:
    (tmp_path / "nested").mkdir()
    (tmp_path / "real").mkdir()
    (tmp_path / "linked").symlink_to(tmp_path / "real", target_is_directory=True)
    write = SimpleNamespace(phase="write", package_path=str(tmp_path))

    with pytest.raises(ValueError, match="active write draft"):
        tool_codec._induction_output(
            SimpleNamespace(phase="select", package_path=str(tmp_path)),
            {"output_path": "0.codec.html"},
        )
    with pytest.raises(ValueError, match="active write draft"):
        tool_codec._induction_output(
            SimpleNamespace(phase="write", package_path=None),
            {"output_path": "0.codec.html"},
        )
    with pytest.raises(ValueError, match="overwrite requires output_path"):
        tool_codec._induction_output(write, {"overwrite": True})
    with pytest.raises(ValueError, match="must be relative"):
        tool_codec._induction_output(
            write, {"output_path": str(tmp_path / "0.codec.html")}
        )
    with pytest.raises(ValueError, match="must not contain"):
        tool_codec._induction_output(write, {"output_path": "../0.codec.html"})
    with pytest.raises(ValueError, match=r"\.codec\.html"):
        tool_codec._induction_output(write, {"output_path": "0.html"})
    with pytest.raises(FileNotFoundError, match="parent does not exist"):
        tool_codec._induction_output(
            write, {"output_path": "missing/0.codec.html"}
        )
    with pytest.raises(PathSafetyError, match="symlink"):
        tool_codec._induction_output(
            write, {"output_path": "linked/0.codec.html"}
        )

    root_fd, path, relative, overwrite = tool_codec._induction_output(
        write, {"output_path": "nested/0.codec.html"}
    )
    try:
        assert path == Path("nested/0.codec.html")
        assert relative == "nested/0.codec.html"
        assert overwrite is False
    finally:
        os.close(root_fd)


def test_atomic_codec_write_rejects_parent_replaced_by_symlink(tmp_path) -> None:
    draft = tmp_path / "draft"
    nested = draft / "nested"
    outside = tmp_path / "outside"
    nested.mkdir(parents=True)
    outside.mkdir()
    root_fd, relative, _relative_text, overwrite = tool_codec._induction_output(
        SimpleNamespace(phase="write", package_path=str(draft)),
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

    full = tool_codec._validate_codec(
        context,
        {
            "codec_path": "0.codec.html",
            "capture_ids": [12, 11],
            "detail": "full",
        },
    )
    assert all(page["field_keys"] == ["slug", "title"] for page in full["pages"])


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
    assert result["quality"]["field_keys"] == [
        f"field_{index}"
        for index in sorted(range(field_count), key=lambda i: f"field_{i}")
    ]
    payload = json.dumps(
        result, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    assert len(payload) <= 12_288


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
    assert row["markup"] == {
        "profiled_values": 2,
        "tagged_values": 2,
        "shape_count": 1,
        "common_tags": ["td", "th", "tr"],
        "must_lift_shared_markup": True,
    }
    assert all("<th>Line</th>" in value for value in row["values"])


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
            "markup_offset": 12,
        },
    )

    summary = first["hole_summary"]
    assert summary["hole_count"] == plain_count + markup_count
    assert summary["plain_candidate_count"] == plain_count
    assert summary["plain_candidates_omitted"] == 0
    assert [row["field"] for row in summary["plain_candidates"]] == [
        f"region_{index}" for index in range(1, plain_count + 1)
    ]
    assert all(row.get("literal_context") for row in summary["plain_candidates"])
    assert summary["markup_candidate_count"] == markup_count
    assert summary["markup_returned"] == 12
    assert summary["next_markup_offset"] == 12
    assert len(first["holes"]) == 12
    assert len(second["holes"]) == 3
    assert "next_markup_offset" not in second["hole_summary"]
    assert {
        row["field"] for row in [*first["holes"], *second["holes"]]
    } == {f"region_{100 + index}" for index in range(markup_count)}
    assert all(
        "values" not in row and "profile" not in row
        for row in [*first["holes"], *second["holes"]]
    )
    assert len(json.dumps(first, ensure_ascii=False)) < 7000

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
