from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import tool_codec
from webarchiver.site_ai.induction_state import (
    audit_induction_completion,
    evidence_sha256,
    read_induction_state,
)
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


def _large_embedded_codec_and_samples(
    field_count: int = 160,
) -> tuple[str, dict[int, dict[str, object]]]:
    dynamic_keys = [
        f"field_{index:04d}_{'repeated_projection_name_' * 2}"
        for index in range(field_count)
    ]
    constant_keys = [
        f"constant_{index:04d}_{'repeated_constant_name_' * 2}"
        for index in range(field_count)
    ]
    align = {
        "data_paths": [f"payload.{key}" for key in dynamic_keys],
        "constant": {
            f"settings.{key}": f"fixed-{index}"
            for index, key in enumerate(constant_keys)
        },
        "decode": [],
    }
    codec = to_codec_html(
        Template(
            parts=[
                "<main><script>",
                Hole(
                    field="state",
                    content_kind="rich_html",
                    embedded="generic-json",
                    embedded_align=align,
                ),
                "</script><h1>",
                Hole(field="title"),
                "</h1></main>",
            ]
        )
    )
    pages: dict[int, dict[str, object]] = {}
    for capture_id, suffix in ((11, "a"), (12, "b")):
        state = {
            "payload": {
                key: f"value-{suffix}-{index}"
                for index, key in enumerate(dynamic_keys)
            },
            "settings": {
                key: f"fixed-{index}"
                for index, key in enumerate(constant_keys)
            },
        }
        pages[capture_id] = {
            "capture_id": capture_id,
            "url": f"https://example.com/items/{capture_id}",
            "html": (
                "<main><script>window.__STATE__="
                + json.dumps(state, ensure_ascii=False, separators=(",", ":"))
                + f";</script><h1>Title {suffix}</h1></main>"
            ),
        }
    return codec, pages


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


def test_induce_page_codec_warns_when_evidence_only_reloads_one_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = {
        31: {
            "capture_id": 31,
            "url": "https://example.com/items/31",
            "html": "<main><h1>First</h1></main>",
        },
        32: {
            "capture_id": 32,
            "url": "https://example.com/items/31#reload",
            "html": "<main><h1>Later</h1></main>",
        },
    }
    _install_samples(monkeypatch, pages)
    monkeypatch.setattr(
        tool_codec,
        "induce_page_codec",
        lambda _samples: {"status": "ok", "codec_html": _codec()},
    )

    result = tool_codec._induce_page_codec(
        SimpleNamespace(storage=object()),
        {"capture_ids": [31, 32], "detail": "full"},
    )

    assert result["status"] == "ok"
    assert result["evidence_quality"] == "temporal_only"
    assert result["distinct_url_count"] == 1
    assert "frozen as literals" in result["evidence_warning"]
    assert "different URL instance" in result["next_action"]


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


def test_validate_codec_requires_unused_different_entity_holdout_after_induction(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_path = tmp_path.parent / f".{tmp_path.name}-induction-state.json"
    pages = {
        **_samples(),
        12: {
            "capture_id": 12,
            "url": "https://example.com/items/12?view=full&lang=en#record",
            "html": "<main><h1>Beta</h1><span>beta</span></main>",
        },
        13: {
            "capture_id": 13,
            "url": "https://example.com/items/13",
            "html": "<main><h1>Gamma</h1><span>gamma</span></main>",
        },
        14: {
            "capture_id": 14,
            "url": "https://example.com/items/12?lang=en&view=full#later",
            "html": "<main><h1>Later</h1><span>later</span></main>",
        },
        15: {
            "capture_id": 15,
            "url": "https://example.com/items/12?view=full&lang=en&ignored=1",
            "html": "<main><h1>Decorated</h1><span>decorated</span></main>",
        },
    }
    _install_samples(monkeypatch, pages)
    monkeypatch.setattr(
        tool_codec,
        "induce_page_codec",
        lambda _samples: {"status": "ok", "codec_html": _codec()},
    )
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
        storage=object(),
        codec_induction_evidence={},
        codec_induction_certifications={},
        induction_state_path=str(state_path),
    )

    induced = tool_codec._induce_page_codec(
        context,
        {"capture_ids": [11, 12], "output_path": "0.codec.html"},
    )
    reused = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )
    same_entity = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12, 14]},
    )
    decorated_entity = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12, 15]},
    )
    held_out = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12, 13]},
    )

    assert induced["status"] == "ok"
    for failed in (reused, same_entity, decorated_entity):
        assert failed["status"] == "validation_failed"
        assert failed["reason"] == "induction_holdout_required"
        assert failed["pages"] == []
        assert failed["induction_holdout"]["passed"] is False
        assert failed["induction_holdout"]["groups"][0][
            "eligible_holdout_capture_ids"
        ] == [13]
        assert "different URL entity" in failed["next_action"]
    assert held_out["status"] == "ok"
    assert held_out["induction_holdout"] == {
        "required_group_count": 1,
        "passed_group_count": 1,
        "passed": True,
        "groups": [
            {
                "structure_group_id": next(
                    iter(context.codec_induction_evidence["0.codec.html"])
                )["structure_group_id"],
                "induction_capture_ids": [11, 12],
                "holdout_capture_ids": [13],
                "passed": True,
            }
        ],
    }
    persisted = read_induction_state(state_path)
    groups = persisted["evidence"]["0.codec.html"]
    certification = persisted["certifications"]["0.codec.html"]
    assert certification == {
        "codec_sha256": hashlib.sha256(_codec().encode("utf-8")).hexdigest(),
        "evidence_sha256": evidence_sha256(groups),
    }
    assert audit_induction_completion(
        tmp_path,
        ["0.codec.html"],
        persisted,
    )["passed"] is True

    (tmp_path / "0.codec.html").write_text(_codec() + "\n", encoding="utf-8")
    edited = audit_induction_completion(
        tmp_path,
        ["0.codec.html"],
        read_induction_state(state_path),
    )
    assert edited["passed"] is False
    assert edited["repair_codec_names"] == ["0.codec.html"]
    assert edited["category_counts"] == {"codec_binding_mismatch": 1}


def test_validate_codec_does_not_require_holdout_for_preexisting_or_inline_codec(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_samples(monkeypatch)
    (tmp_path / "0.codec.html").write_text(_codec(), encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
        storage=object(),
        codec_induction_evidence={},
    )

    preexisting = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11]},
    )
    inline = tool_codec._validate_codec(
        context,
        {"codec_html": _codec(), "capture_ids": [11]},
    )

    assert preexisting["status"] == "ok"
    assert inline["status"] == "ok"
    assert "induction_holdout" not in preexisting
    assert "induction_holdout" not in inline


def test_holdout_entity_accepts_proven_query_progress_but_not_decoration() -> None:
    detail_training = (
        tool_codec._holdout_entity_url("https://example.com/show.php?id=11"),
        tool_codec._holdout_entity_url("https://example.com/show.php?id=12"),
    )
    listing_training = (
        tool_codec._holdout_entity_url("https://example.com/items"),
        tool_codec._holdout_entity_url("https://example.com/items?page=2"),
    )

    assert tool_codec._holdout_entity_is_distinct(
        tool_codec._holdout_entity_url("https://example.com/show.php?id=13"),
        detail_training,
    )
    assert tool_codec._holdout_entity_is_distinct(
        tool_codec._holdout_entity_url("https://example.com/items?page=3"),
        listing_training,
    )
    assert not tool_codec._holdout_entity_is_distinct(
        tool_codec._holdout_entity_url("https://example.com/items?page=1"),
        listing_training,
    )
    assert not tool_codec._holdout_entity_is_distinct(
        tool_codec._holdout_entity_url(
            "https://example.com/show.php?id=12&ignored=1"
        ),
        detail_training,
    )
    assert not tool_codec._holdout_entity_is_distinct(
        tool_codec._holdout_entity_url(
            "https://example.com/show.php?id=12&id=13"
        ),
        detail_training,
    )
    assert not tool_codec._holdout_entity_is_distinct(
        tool_codec._holdout_entity_url("https://example.com/show.php?id=012"),
        detail_training,
    )
    path_training = (
        tool_codec._holdout_entity_url("https://example.com/items/12"),
    )
    assert not tool_codec._holdout_entity_is_distinct(
        tool_codec._holdout_entity_url("https://example.com/items/%30%31%32"),
        path_training,
    )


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


def test_merge_page_codecs_writes_compact_canonical_draft_output(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    article = to_codec_html(
        Template(
            parts=[
                "<article><h1>",
                Hole(field="title"),
                "</h1></article>",
            ]
        )
    )
    gallery = to_codec_html(
        Template(
            parts=[
                '<section class="gallery"><img src="',
                Hole(field="image_url"),
                '"></section>',
            ]
        )
    )
    (tmp_path / "0.codec.html").write_text(article, encoding="utf-8")
    (tmp_path / "1.codec.html").write_text(gallery, encoding="utf-8")
    context = SimpleNamespace(phase="build", package_path=str(tmp_path))
    arguments = {
        "forms": [
            {"codec_path": "0.codec.html", "form_name": "article"},
            {"codec_path": "1.codec.html", "form_name": "gallery"},
        ],
        "output_path": "2.codec.html",
    }

    result = tool_codec._merge_page_codecs(context, arguments)
    output = (tmp_path / "2.codec.html").read_text(encoding="utf-8")
    template = tool_codec.from_codec_html(output)
    leading = tool_codec._leading_oneof(template)

    assert result["status"] == "ok"
    assert result["action"] == "created"
    assert result["form_names"] == ["article", "gallery"]
    assert result["form_count"] == 2
    assert result["codec_path"] == "2.codec.html"
    assert result["codec_sha256"] == hashlib.sha256(output.encode()).hexdigest()
    assert result["codec_bytes"] == len(output.encode())
    assert result["codec_chars"] == len(output)
    assert result["text_fixed_point"] is True
    assert result["compiled"] is True
    assert result["next_tool"] == "validate_codec"
    assert [item["codec_path"] for item in result["input_codecs"]] == [
        "0.codec.html",
        "1.codec.html",
    ]
    assert "codec_html" not in result
    assert "region_digest" not in result
    assert article not in json.dumps(result)
    assert gallery not in json.dumps(result)
    assert len(json.dumps(result).encode()) < 4_096
    assert tool_codec.to_codec_html(template) == output
    assert leading is not None and leading.field == "page"
    assert [name for name, _arm in leading.arms or ()] == [
        "article",
        "gallery",
    ]
    assert tool_codec.compile_codec_html(output)

    _install_samples(
        monkeypatch,
        {
            21: {
                "capture_id": 21,
                "url": "https://example.com/items/21",
                "html": "<article><h1>Alpha</h1></article>",
            },
            22: {
                "capture_id": 22,
                "url": "https://example.com/items/22",
                "html": '<section class="gallery"><img src="image.jpg"></section>',
            },
        },
    )
    validation = tool_codec._validate_codec(
        SimpleNamespace(
            phase="build",
            package_path=str(tmp_path),
            apex_hostname="example.com",
            storage=object(),
        ),
        {"codec_path": "2.codec.html", "capture_ids": [21, 22]},
    )
    assert validation["status"] == "ok"
    assert validation["checks"]["shared_markup"] is True
    assert [page["status"] for page in validation["pages"]] == ["ok", "ok"]

    replaced = tool_codec._merge_page_codecs(
        context,
        {**arguments, "expected_sha256": result["codec_sha256"]},
    )
    assert replaced["action"] == "replaced"
    assert replaced["codec_sha256"] == result["codec_sha256"]

    overlap = tool_codec._merge_page_codecs(
        context,
        {
            **arguments,
            "output_path": "0.codec.html",
            "expected_sha256": result["input_codecs"][0]["codec_sha256"],
        },
    )
    assert overlap["action"] == "replaced"
    assert tool_codec._leading_oneof(
        tool_codec.from_codec_html(
            (tmp_path / "0.codec.html").read_text(encoding="utf-8")
        )
    ) is not None
    assert not list(tmp_path.glob(".*.codec.html.*"))


def test_merge_page_codecs_cas_preserves_target_and_rejects_changed_source(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = to_codec_html(
        Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"])
    )
    second = to_codec_html(
        Template(parts=["<aside><p>", Hole(field="summary"), "</p></aside>"])
    )
    changed = to_codec_html(
        Template(parts=["<aside><b>", Hole(field="summary"), "</b></aside>"])
    )
    first_path = tmp_path / "0.codec.html"
    second_path = tmp_path / "1.codec.html"
    target = tmp_path / "2.codec.html"
    first_path.write_text(first, encoding="utf-8")
    second_path.write_text(second, encoding="utf-8")
    target.write_text(first, encoding="utf-8")
    context = SimpleNamespace(phase="build", package_path=str(tmp_path))
    forms = [
        {"codec_path": "0.codec.html", "form_name": "main"},
        {"codec_path": "1.codec.html", "form_name": "aside"},
    ]

    with pytest.raises(tool_codec.DraftFileConflictError, match="reread") as stale:
        tool_codec._merge_page_codecs(
            context,
            {
                "forms": forms,
                "output_path": "2.codec.html",
                "expected_sha256": "0" * 64,
            },
        )
    assert stale.value.failure_kind == "conflict"
    assert target.read_text(encoding="utf-8") == first
    assert not list(tmp_path.glob(".*.codec.html.*"))

    target.unlink()
    real_merge = tool_codec.merge_page_codecs

    def mutate_source(codecs, form_names):
        merged = real_merge(codecs, form_names)
        second_path.write_text(changed, encoding="utf-8")
        return merged

    monkeypatch.setattr(tool_codec, "merge_page_codecs", mutate_source)
    with pytest.raises(tool_codec.DraftFileConflictError, match="before merging"):
        tool_codec._merge_page_codecs(
            context,
            {"forms": forms, "output_path": "2.codec.html"},
        )
    assert not target.exists()
    assert second_path.read_text(encoding="utf-8") == changed
    assert not list(tmp_path.glob(".*.codec.html.*"))


def test_merge_page_codecs_inherits_each_induced_input_holdout_group(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    article = to_codec_html(
        Template(parts=["<article><h1>", Hole(field="title"), "</h1></article>"])
    )
    gallery = to_codec_html(
        Template(parts=['<section><img src="', Hole(field="image_url"), '"></section>'])
    )
    (tmp_path / "0.codec.html").write_text(article, encoding="utf-8")
    (tmp_path / "1.codec.html").write_text(gallery, encoding="utf-8")
    article_train = [
        {
            "capture_id": capture_id,
            "url": f"https://example.com/articles/{capture_id}",
            "html": f"<article><h1>Article {capture_id}</h1></article>",
        }
        for capture_id in (21, 22)
    ]
    gallery_train = [
        {
            "capture_id": capture_id,
            "url": f"https://example.com/galleries/{capture_id}",
            "html": f'<section><img src="image-{capture_id}.jpg"></section>',
        }
        for capture_id in (31, 32)
    ]
    article_group = tool_codec.induction_capture_groups(article_train)[0]
    gallery_group = tool_codec.induction_capture_groups(gallery_train)[0]
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
        codec_induction_evidence={
            "0.codec.html": (
                tool_codec._induction_evidence_group(article_train, article_group),
            ),
            "1.codec.html": (
                tool_codec._induction_evidence_group(gallery_train, gallery_group),
            ),
        },
    )
    pages = {
        23: {
            "capture_id": 23,
            "url": "https://example.com/articles/23",
            "html": "<article><h1>Article 23</h1></article>",
        },
        33: {
            "capture_id": 33,
            "url": "https://example.com/galleries/33",
            "html": '<section><img src="image-33.jpg"></section>',
        },
    }
    _install_samples(monkeypatch, pages)

    merged = tool_codec._merge_page_codecs(
        context,
        {
            "forms": [
                {"codec_path": "0.codec.html", "form_name": "article"},
                {"codec_path": "1.codec.html", "form_name": "gallery"},
            ],
            "output_path": "2.codec.html",
        },
    )
    one_group_only = tool_codec._validate_codec(
        context,
        {"codec_path": "2.codec.html", "capture_ids": [23]},
    )

    assert merged["status"] == "ok"
    assert len(context.codec_induction_evidence["2.codec.html"]) == 2
    assert one_group_only["status"] == "validation_failed"
    assert one_group_only["reason"] == "induction_holdout_required"
    assert one_group_only["induction_holdout"]["passed_group_count"] == 1
    assert [
        row.get("eligible_holdout_capture_ids")
        for row in one_group_only["induction_holdout"]["groups"]
    ] == [None, [33]]


def test_merge_page_codecs_rejects_induced_inputs_from_one_structure_group(
    tmp_path,
) -> None:
    first = to_codec_html(
        Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"])
    )
    second = to_codec_html(
        Template(parts=["<main><h1>", Hole(field="headline"), "</h1></main>"])
    )
    (tmp_path / "0.codec.html").write_text(first, encoding="utf-8")
    (tmp_path / "1.codec.html").write_text(second, encoding="utf-8")
    samples = [
        {
            "capture_id": capture_id,
            "url": f"https://example.com/articles/{capture_id}",
            "html": f"<main><h1>Article {capture_id}</h1></main>",
        }
        for capture_id in (21, 22, 23, 24)
    ]
    group = tool_codec.induction_capture_groups(samples)[0]
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        codec_induction_evidence={
            "0.codec.html": (
                tool_codec._induction_evidence_group(samples[:2], group),
            ),
            "1.codec.html": (
                tool_codec._induction_evidence_group(samples[2:], group),
            ),
        },
    )

    with pytest.raises(ValueError, match="share one induction structure group"):
        tool_codec._merge_page_codecs(
            context,
            {
                "forms": [
                    {"codec_path": "0.codec.html", "form_name": "title"},
                    {"codec_path": "1.codec.html", "form_name": "headline"},
                ],
                "output_path": "2.codec.html",
            },
        )

    assert not (tmp_path / "2.codec.html").exists()


def test_merge_page_codecs_requires_unique_numbered_paths_and_shared_page_type(
    tmp_path,
) -> None:
    first = to_codec_html(
        Template(
            parts=["<main><h1>", Hole(field="title"), "</h1></main>"],
            page_type="article",
        )
    )
    second = to_codec_html(
        Template(
            parts=["<aside><p>", Hole(field="body"), "</p></aside>"],
            page_type="gallery",
        )
    )
    (tmp_path / "0.codec.html").write_text(first, encoding="utf-8")
    (tmp_path / "1.codec.html").write_text(second, encoding="utf-8")
    context = SimpleNamespace(phase="build", package_path=str(tmp_path))

    with pytest.raises(ValueError, match="root-level numbered"):
        tool_codec._merge_page_codecs(
            context,
            {
                "forms": [
                    {"codec_path": "nested/0.codec.html", "form_name": "first"},
                    {"codec_path": "1.codec.html", "form_name": "second"},
                ],
                "output_path": "2.codec.html",
            },
        )
    with pytest.raises(ValueError, match="codec_path values must be unique"):
        tool_codec._merge_page_codecs(
            context,
            {
                "forms": [
                    {"codec_path": "0.codec.html", "form_name": "first"},
                    {"codec_path": "0.codec.html", "form_name": "second"},
                ],
                "output_path": "2.codec.html",
            },
        )
    with pytest.raises(ValueError, match="shared page_type"):
        tool_codec._merge_page_codecs(
            context,
            {
                "forms": [
                    {"codec_path": "0.codec.html", "form_name": "first"},
                    {"codec_path": "1.codec.html", "form_name": "second"},
                ],
                "output_path": "2.codec.html",
            },
        )
    assert not (tmp_path / "2.codec.html").exists()


def test_merge_page_codecs_rejects_symlink_input_without_writing(tmp_path) -> None:
    outside = tmp_path / "outside.codec.html"
    outside.write_text(
        to_codec_html(Template(parts=["<main>outside</main>"])),
        encoding="utf-8",
    )
    (tmp_path / "0.codec.html").symlink_to(outside)
    (tmp_path / "1.codec.html").write_text(
        to_codec_html(Template(parts=["<main>inside</main>"])),
        encoding="utf-8",
    )

    with pytest.raises(PathSafetyError, match="symlink"):
        tool_codec._merge_page_codecs(
            SimpleNamespace(phase="build", package_path=str(tmp_path)),
            {
                "forms": [
                    {"codec_path": "0.codec.html", "form_name": "outside"},
                    {"codec_path": "1.codec.html", "form_name": "inside"},
                ],
                "output_path": "2.codec.html",
            },
        )

    assert not (tmp_path / "2.codec.html").exists()
    assert not list(tmp_path.glob(".*.codec.html.*"))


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
        "semantic_fields": True,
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


def test_canonicalize_codec_stabilizes_single_field_authored_json_metadata(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    authored = (
        '<script type="application/webarchiver+codec">\n'
        '{"codec_version":1,"page_type":"product","sample_count":1,'
        '"confidence":1.0,"url_patterns":[],"holes":{}}\n'
        "</script>\n"
        '<script type="application/json" data-wa--json>'
        '{"kind":"product","id":{{product_id}}}'
        "</script>"
    )
    path.write_text(authored, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    result = tool_codec._canonicalize_codec(
        context,
        {"codec_path": "0.codec.html"},
    )
    canonical = path.read_text(encoding="utf-8")
    reparsed = tool_codec.from_codec_html(canonical)
    again = tool_codec._canonicalize_codec(
        context,
        {"codec_path": "0.codec.html"},
    )

    assert result["status"] == "ok"
    assert result["text_fixed_point"] is True
    assert '"__json"' in canonical
    assert '"product_id": {' not in canonical
    assert tool_codec.to_codec_html(reparsed) == canonical
    assert again["changed"] is False


def test_canonicalize_codec_checks_reparse_before_replacing_original(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "0.codec.html"
    original = _codec()
    path.write_text(original, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )
    monkeypatch.setattr(tool_codec, "to_codec_html", lambda _template: "<invalid>")

    with pytest.raises(ValueError, match=r"missing webarchiver\+codec"):
        tool_codec._canonicalize_codec(
            context,
            {"codec_path": "0.codec.html"},
        )

    assert path.read_text(encoding="utf-8") == original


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


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (
            {"codec_path": "0.codec.html", "unsupported_probe": "not-an-edit"},
            "contains unsupported arguments",
        ),
        (
            {"codec_path": "0.codec.html"},
            "requires at least one explicit",
        ),
        (
            {"codec_path": "0.codec.html", "field_actions": []},
            "requires at least one explicit",
        ),
        (
            {"codec_path": "0.codec.html", "contract": {}},
            "requires at least one explicit",
        ),
    ],
)
def test_edit_codec_contract_rejects_unknown_or_empty_edits_without_rewriting(
    tmp_path,
    arguments: dict[str, object],
    message: str,
) -> None:
    path = tmp_path / "0.codec.html"
    before = _codec()
    path.write_text(before, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match=message):
        tool_codec._edit_codec_contract(context, arguments)

    assert path.read_text(encoding="utf-8") == before


def test_edit_codec_contract_argument_guards_run_before_codec_lookup(tmp_path) -> None:
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match="contains unsupported arguments"):
        tool_codec._edit_codec_contract(
            context,
            {"codec_path": "missing.codec.html", "unsupported_probe": True},
        )
    with pytest.raises(ValueError, match="requires at least one explicit"):
        tool_codec._edit_codec_contract(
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


def test_replace_codec_field_references_only_rewrites_typed_references() -> None:
    align = {
        "data_paths": ["title"],
        "constant": {"title": "title"},
        "decode": ["title"],
        "path_fields": {"title": "title"},
        "volatile_paths": {"title": "title"},
        "string_parts": {
            "title": {
                "chunks": [
                    {"lit": "title"},
                    {"field": "title"},
                ],
                "fields": ["title"],
                "label": "title",
            }
        },
        "record_type": "title",
    }
    template = Template(
        parts=[
            Hole(field="title"),
            Hole(
                field="slug",
                derive=[
                    "concat",
                    {"field": "title"},
                    {"lit": "title"},
                    ["upper", {"field": "title"}],
                ],
            ),
            Hole(
                field="state",
                content_kind="rich_html",
                embedded="json",
                embedded_align=align,
            ),
        ],
        meta={
            "apex_hostname": "title",
            "record_schema": {
                "record_type": "title",
                "required_fields": ["source_url", "title"],
                "optional_fields": ["other", "title"],
                "key_fields": ["title"],
            },
            "record_identity": {
                "source_url_field": "title",
                "render_key": "title",
                "upsert_policy": "title",
            },
            "semantic_policy": {
                "useful_data": ["title"],
                "noise_even_if_variable": ["title"],
            },
            "record_asserts": [
                {"fields": ["title", "other"], "tol": "title"}
            ],
            "runtime_enrichment": {"fields": ["title"]},
            "runtime_asserts": {
                "render_must_include": ["title"],
                "literal_probe": "title",
            },
            "derives": {
                "title": {
                    "fn": ["identity", {"field": "title"}],
                    "match": "title",
                },
                "slug": {
                    "fn": ["concat", {"field": "title"}, {"lit": "title"}]
                },
            },
            "defaults": {"title": "title"},
            "volatiles": {"title": {"type": "title"}},
            "schema_migration": {
                "renamed": {"legacy": "title", "title": "legacy"},
                "removed": ["title"],
                "added": ["title"],
                "key_migration": {"title": "title"},
            },
            "structural_decisions": [
                {"field": "title", "decision": "title"}
            ],
        },
    )

    tool_codec._replace_codec_field_references(template, "title", "headline")

    holes = {hole.field: hole for hole in template.walk_holes()}
    assert "headline" in holes
    assert holes["slug"].derive == [
        "concat",
        {"field": "headline"},
        {"lit": "title"},
        ["upper", {"field": "headline"}],
    ]
    assert template.meta["record_schema"] == {
        "record_type": "title",
        "required_fields": ["source_url", "headline"],
        "optional_fields": ["other", "headline"],
        "key_fields": ["headline"],
    }
    assert template.meta["record_identity"] == {
        "source_url_field": "headline",
        "render_key": "headline",
        "upsert_policy": "title",
    }
    assert template.meta["semantic_policy"] == {
        "useful_data": ["headline"],
        "noise_even_if_variable": ["headline"],
    }
    assert template.meta["record_asserts"] == [
        {"fields": ["headline", "other"], "tol": "title"}
    ]
    assert template.meta["runtime_enrichment"] == {"fields": ["headline"]}
    assert template.meta["runtime_asserts"] == {
        "render_must_include": ["headline"],
        "literal_probe": "title",
    }
    assert template.meta["derives"] == {
        "headline": {
            "fn": ["identity", {"field": "headline"}],
            "match": "title",
        },
        "slug": {
            "fn": ["concat", {"field": "headline"}, {"lit": "title"}]
        },
    }
    assert template.meta["defaults"] == {"headline": "title"}
    assert template.meta["volatiles"] == {"headline": {"type": "title"}}
    assert template.meta["schema_migration"] == {
        "renamed": {"legacy": "headline", "title": "legacy"},
        "removed": ["title"],
        "added": ["headline"],
        "key_migration": {"headline": "title"},
    }
    assert template.meta["structural_decisions"] == [
        {"field": "headline", "decision": "title"}
    ]
    assert template.meta["apex_hostname"] == "title"
    assert align == {
        "data_paths": ["title"],
        "constant": {"title": "title"},
        "decode": ["title"],
        "path_fields": {"title": "headline"},
        "volatile_paths": {"title": "headline"},
        "string_parts": {
            "title": {
                "chunks": [
                    {"lit": "title"},
                    {"field": "headline"},
                ],
                "fields": ["title"],
                "label": "title",
            }
        },
        "record_type": "title",
    }


def test_edit_codec_contract_bare_call_is_rejected_without_materializing_contract(
    tmp_path,
) -> None:
    codec, _pages = _large_embedded_codec_and_samples()
    path = tmp_path / "0.codec.html"
    path.write_text(codec, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match="requires at least one explicit"):
        tool_codec._edit_codec_contract(
            context,
            {"codec_path": "0.codec.html"},
        )

    assert path.read_text(encoding="utf-8") == codec


def test_edit_codec_contract_keeps_large_derived_contract_transient(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codec, pages = _large_embedded_codec_and_samples()
    path = tmp_path / "0.codec.html"
    path.write_text(codec, encoding="utf-8")
    _install_samples(monkeypatch, pages)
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
            "page_type": "embedded-listing",
            "field_actions": [
                {"action": "rename", "field": "title", "new_field": "headline"}
            ],
        },
    )
    edited_source = path.read_text(encoding="utf-8")
    edited = tool_codec.from_codec_html(edited_source)
    validation = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )

    assert result["status"] == "ok"
    assert result["changed"] is True
    assert result["after_chars"] - len(codec) < 512
    assert "record_schema" not in edited.meta
    assert "semantic_policy" not in edited.meta
    assert edited.page_type == "embedded-listing"
    assert {hole.field for hole in edited.walk_holes()} >= {"state", "headline"}
    assert tool_codec.to_codec_html(edited) == edited_source
    assert validation["status"] == "ok"
    assert all(page["passed"] is True for page in validation["pages"])
    assert validation["quality"]["unexplained_page_count"] == 0


def test_edit_codec_contract_projects_embedded_prefixes_atomically(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    align = {
        "data_paths": [
            "content.title",
            "content.description",
            "noise.raw",
            "noise.composite",
            "noise.encoded~value",
        ],
        "constant": {
            "content.kind": "work",
            "noise.tracking": "stable",
            "noise.encoded~fixed": "unchanged",
        },
        "decode": ["noise.encoded"],
        "path_fields": {
            "content.title": "work_title",
            "noise.raw": "tracking_id",
        },
        "string_parts": {
            "noise.composite": {
                "chunks": [
                    {"lit": "prefix:"},
                    {"field": "composite_value"},
                    {"lit": ":suffix"},
                ]
            }
        },
        "volatile_paths": {"noise.nonce": "nonce"},
    }
    template = Template(
        parts=[
            '<article data-layout="stable"><script>',
            Hole(
                field="state",
                content_kind="rich_html",
                embedded="generic-json",
                embedded_align=align,
            ),
            "</script><footer>",
            Hole(field="footer_label"),
            "</footer></article>",
        ],
        meta={
            "record_schema": {
                "record_type": "embedded_work",
                "required_fields": ["source_url", "work_title"],
                "optional_fields": [
                    "state.content.description",
                    "tracking_id",
                    "composite_value",
                    "state.noise.encoded~value",
                    "footer_label",
                ],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {
                "useful_data": [
                    "work_title",
                    "state.content.description",
                    "tracking_id",
                    "composite_value",
                    "state.noise.encoded~value",
                    "footer_label",
                ]
            },
            "runtime_asserts": {"body_not_empty": False},
            "volatiles": {"nonce": {"type": "string"}},
        },
    )
    codec = to_codec_html(template)

    def page(capture_id: int, suffix: str, *, noisy: bool = False) -> dict[str, object]:
        state = {
            "content": {
                "title": f"Title {suffix}",
                "description": f"Description {suffix}",
                "kind": "work",
            },
            "noise": (
                {"completely": ["different", suffix]}
                if noisy
                else {
                    "raw": f"tracking-{suffix}",
                    "composite": f"prefix:{suffix}:suffix",
                    "encoded": json.dumps(
                        {"value": suffix, "fixed": "unchanged"},
                        separators=(",", ":"),
                    ),
                    "tracking": "stable",
                    "nonce": f"nonce-{suffix}",
                }
            ),
        }
        return {
            "capture_id": capture_id,
            "url": f"https://example.com/works/{capture_id}",
            "html": (
                '<article data-layout="stable"><script>window.__STATE__='
                + json.dumps(state, ensure_ascii=False, separators=(",", ":"))
                + f";</script><footer>Footer {suffix}</footer></article>"
            ),
        }

    pages = {
        11: page(11, "a"),
        12: page(12, "b"),
        13: page(13, "c", noisy=True),
    }
    _install_samples(monkeypatch, pages)
    path = tmp_path / "0.codec.html"
    path.write_text(codec, encoding="utf-8")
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
            "field_actions": [
                {
                    "action": "project_embedded",
                    "field": "state",
                    "mode": "retain",
                    "path_prefixes": ["content"],
                }
            ],
        },
    )
    edited_source = path.read_text(encoding="utf-8")
    edited = tool_codec.from_codec_html(edited_source)
    carrier = next(hole for hole in edited.walk_holes() if hole.field == "state")
    edited_align = carrier.embedded_align
    validation = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12, 13]},
    )

    assert result["status"] == "ok"
    assert result["applied"][0]["before"] == {
        "data_paths": 5,
        "constant_paths": 3,
        "decode_paths": 1,
        "volatile_paths": 1,
    }
    assert result["applied"][0]["after"] == {
        "data_paths": 2,
        "constant_paths": 1,
        "decode_paths": 0,
        "volatile_paths": 0,
    }
    assert result["after_chars"] < len(codec)
    assert edited_align["data_paths"] == [
        "content.title",
        "content.description",
    ]
    assert edited_align["constant"] == {"content.kind": "work"}
    assert edited_align["decode"] == []
    assert edited_align["path_fields"] == {"content.title": "work_title"}
    assert edited_align["string_parts"] == {}
    assert edited_align["volatile_paths"] == {}
    assert edited.meta["record_schema"]["optional_fields"] == [
        "state.content.description",
        "footer_label",
    ]
    assert edited.meta["semantic_policy"]["useful_data"] == [
        "work_title",
        "state.content.description",
        "footer_label",
    ]
    assert "volatiles" not in edited.meta
    assert tool_codec.to_codec_html(edited) == edited_source
    assert validation["status"] == "ok"
    assert validation["quality"]["round_trip_passed"] == 3
    assert validation["quality"]["unexplained_page_count"] == 0

    broken_external = str(pages[11]["html"]).replace(
        "<footer>", "<aside>", 1
    ).replace("</footer>", "</aside>", 1)
    assert tool_codec.assert_codec(edited_source, broken_external)["status"] != "ok"


def test_embedded_projection_prefix_matching_obeys_json_path_boundaries() -> None:
    assert tool_codec._embedded_path_has_prefix("content.title", "content")
    assert tool_codec._embedded_path_has_prefix("items[0].title", "items")
    assert tool_codec._embedded_path_has_prefix("encoded~inner.value", "encoded")
    assert not tool_codec._embedded_path_has_prefix("contentious.title", "content")
    assert not tool_codec._embedded_path_has_prefix("itemsExtra[0]", "items")


def test_edit_codec_contract_ignores_only_boundary_matched_embedded_prefix(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    path.write_text(
        to_codec_html(
            Template(
                parts=[
                    "<script>",
                    Hole(
                        field="state",
                        content_kind="rich_html",
                        embedded="generic-json",
                        embedded_align={
                            "data_paths": [
                                "content.item",
                                "contentious.item",
                            ],
                            "constant": {
                                "content.stable": "drop",
                                "contentious.stable": "keep",
                            },
                            "decode": [],
                        },
                    ),
                    "</script><p>",
                    Hole(field="label"),
                    "</p>",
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
                    "action": "project_embedded",
                    "field": "state",
                    "mode": "ignore",
                    "path_prefixes": ["content"],
                }
            ],
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))
    carrier = next(hole for hole in edited.walk_holes() if hole.field == "state")

    assert result["status"] == "ok"
    assert carrier.embedded_align["data_paths"] == ["contentious.item"]
    assert carrier.embedded_align["constant"] == {
        "contentious.stable": "keep"
    }


def test_embedded_projection_drops_an_empty_authored_semantic_policy(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    path.write_text(
        to_codec_html(
            Template(
                parts=[
                    "<script>",
                    Hole(
                        field="state",
                        content_kind="rich_html",
                        embedded="generic-json",
                        embedded_align={
                            "data_paths": ["content.title"],
                            "constant": {"kind": "listing"},
                            "decode": [],
                        },
                    ),
                    "</script>",
                ],
                meta={
                    "record_schema": {
                        "record_type": "listing",
                        "required_fields": ["source_url"],
                        "optional_fields": ["state.content.title"],
                        "key_fields": ["source_url"],
                    },
                    "semantic_policy": {
                        "useful_data": ["state.content.title"]
                    },
                },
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
                    "action": "project_embedded",
                    "field": "state",
                    "mode": "ignore",
                    "path_prefixes": ["content"],
                }
            ],
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert edited.meta["record_schema"]["optional_fields"] == []
    assert "semantic_policy" not in edited.meta


def test_embedded_projection_prunes_only_its_record_oneof_form(tmp_path) -> None:
    path = tmp_path / "0.codec.html"

    def arm(name: str) -> Template:
        return Template(
            parts=[
                f'<script data-form="{name}">',
                Hole(
                    field="state",
                    content_kind="rich_html",
                    embedded="json",
                    embedded_align={
                        "constant": {},
                        "data_paths": ["item.title", "item.id"],
                        "decode": [],
                        "path_fields": {
                            "item.title": "title",
                            "item.id": "item_id",
                        },
                        "volatile_paths": {"session.nonce": "nonce"},
                    },
                ),
                "</script>",
            ]
        )

    path.write_text(
        to_codec_html(
            Template(
                parts=[
                    "<main>",
                    Hole(
                        field="page",
                        kind="oneof",
                        arms=[("a", arm("a")), ("b", arm("b"))],
                    ),
                    "</main>",
                ],
                meta={
                    "record_schema": {
                        "oneof_forms": {
                            name: {
                                "record_type": name,
                                "required_fields": ["source_url"],
                                "optional_fields": ["title", "item_id"],
                                "key_fields": ["source_url"],
                            }
                            for name in ("a", "b")
                        }
                    },
                    "semantic_policy": {
                        "useful_data": ["title", "item_id"]
                    },
                    "volatiles": {"nonce": {"type": "string"}},
                },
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
                    "action": "project_embedded",
                    "field": "page/a/state",
                    "mode": "ignore",
                    "path_prefixes": ["item.title", "session.nonce"],
                }
            ],
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))
    forms = edited.meta["record_schema"]["oneof_forms"]

    assert result["status"] == "ok"
    assert forms["a"]["optional_fields"] == ["item_id"]
    assert forms["b"]["optional_fields"] == ["title", "item_id"]
    assert edited.meta["semantic_policy"]["useful_data"] == ["title", "item_id"]
    assert edited.meta["volatiles"] == {"nonce": {"type": "string"}}


def test_nested_embedded_projection_does_not_prune_same_named_parent_field(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    path.write_text(
        to_codec_html(
            Template(
                parts=[
                    "<main><h1>",
                    Hole(field="title", presence=0.5),
                    "</h1>",
                    Hole(
                        field="details",
                        kind="opt",
                        presence=0.5,
                        body=Template(
                            parts=[
                                "<script>",
                                Hole(
                                    field="state",
                                    content_kind="rich_html",
                                    embedded="json",
                                    embedded_align={
                                        "constant": {},
                                        "data_paths": ["item.title", "item.id"],
                                        "decode": [],
                                        "path_fields": {
                                            "item.title": "title",
                                            "item.id": "child_id",
                                        },
                                    },
                                ),
                                "</script>",
                            ]
                        ),
                    ),
                    "</main>",
                ],
                meta={
                    "record_schema": {
                        "record_type": "page",
                        "required_fields": ["source_url"],
                        "optional_fields": ["title", "details"],
                        "key_fields": ["source_url"],
                    },
                    "semantic_policy": {"useful_data": ["title", "details"]},
                },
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
                    "action": "project_embedded",
                    "field": "details/state",
                    "mode": "ignore",
                    "path_prefixes": ["item.title"],
                }
            ],
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert edited.meta["record_schema"]["optional_fields"] == ["title", "details"]
    assert edited.meta["semantic_policy"]["useful_data"] == ["title", "details"]


def test_embedded_projection_rejects_shared_repeated_path_alignment(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"

    def carrier() -> Hole:
        return Hole(
            field="state",
            content_kind="rich_html",
            embedded="json",
            embedded_align={
                "constant": {"keep": "x", "drop": "y"},
                "data_paths": [],
                "decode": [],
            },
        )

    original = to_codec_html(
        Template(
            parts=[
                "<main><script>",
                carrier(),
                "</script><script>",
                carrier(),
                "</script></main>",
            ]
        )
    )
    path.write_text(original, encoding="utf-8")
    parsed = tool_codec.from_codec_html(original)
    holes = tool_codec._codec_hole_paths(parsed)

    assert set(holes) == {"state#1", "state#2"}
    assert holes["state#1"].embedded_align is holes["state#2"].embedded_align

    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )
    with pytest.raises(ValueError, match="unique encodable carrier path"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "field_actions": [
                    {
                        "action": "project_embedded",
                        "field": "state#1",
                        "mode": "ignore",
                        "path_prefixes": ["drop"],
                    }
                ],
            },
        )

    assert path.read_text(encoding="utf-8") == original


def test_embedded_projection_rejects_container_metadata_masquerading_as_carrier(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    original = to_codec_html(
        Template(
            parts=[
                "<main>",
                Hole(
                    field="state",
                    kind="iter",
                    item=Template(parts=["<i>fixed</i>"]),
                    count=(1, 1, 1),
                    embedded="json",
                    embedded_align={
                        "constant": {"keep": "x", "drop": "y"},
                        "data_paths": [],
                        "decode": [],
                    },
                ),
                "</main>",
            ]
        )
    )
    path.write_text(original, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match="rich-html var embedded JSON carrier"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "field_actions": [
                    {
                        "action": "project_embedded",
                        "field": "state",
                        "mode": "ignore",
                        "path_prefixes": ["drop"],
                    }
                ],
            },
        )

    assert path.read_text(encoding="utf-8") == original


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


def test_equal_relations_requires_capture_ids_before_evidence_lookup(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    original = _codec()
    path.write_text(original, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match="equal_relations requires capture_ids"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "equal_relations": [
                    {"source_field": "title", "target_field": "slug"}
                ],
            },
        )

    assert path.read_text(encoding="utf-8") == original


def test_equal_relations_uses_the_requested_nested_scope_not_first_bare_field(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    template = Template(
        parts=[
            '<main><section id="primary">',
            Hole(
                field="primary_items",
                kind="iter",
                item=Template(parts=["<p><b>", Hole(field="label"), "</b></p>"]),
                count=(1, 1, 1),
            ),
            '</section><section id="secondary">',
            Hole(
                field="secondary_items",
                kind="iter",
                item=Template(
                    parts=[
                        "<p><b>",
                        Hole(field="label"),
                        "</b><i>",
                        Hole(field="copy"),
                        "</i></p>",
                    ]
                ),
                count=(1, 1, 1),
            ),
            "</section></main>",
        ]
    )
    path = tmp_path / "0.codec.html"
    original = to_codec_html(template)
    path.write_text(original, encoding="utf-8")
    _install_samples(
        monkeypatch,
        {
            11: {
                "capture_id": 11,
                "html": (
                    '<main><section id="primary"><p><b>A</b></p></section>'
                    '<section id="secondary"><p><b>B</b><i>A</i></p></section></main>'
                ),
            },
            12: {
                "capture_id": 12,
                "html": (
                    '<main><section id="primary"><p><b>C</b></p></section>'
                    '<section id="secondary"><p><b>D</b><i>C</i></p></section></main>'
                ),
            },
        },
    )
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
        storage=object(),
    )

    with pytest.raises(ValueError, match="not exact.*capture 11"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "capture_ids": [11, 12],
                "equal_relations": [
                    {
                        "source_field": "secondary_items/label",
                        "target_field": "secondary_items/copy",
                    }
                ],
            },
        )

    assert path.read_text(encoding="utf-8") == original


def test_equal_relations_verifies_every_iterator_occurrence(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "0.codec.html"
    original = to_codec_html(
        Template(
            parts=[
                "<main><ul>",
                Hole(
                    field="items",
                    kind="iter",
                    item=Template(
                        parts=[
                            "<li><b>",
                            Hole(field="label"),
                            "</b><i>",
                            Hole(field="copy"),
                            "</i></li>",
                        ]
                    ),
                    count=(2, 2, 2),
                ),
                "</ul></main>",
            ]
        )
    )
    path.write_text(original, encoding="utf-8")
    _install_samples(
        monkeypatch,
        {
            11: {
                "capture_id": 11,
                "html": (
                    "<main><ul><li><b>A</b><i>A</i></li>"
                    "<li><b>B</b><i>WRONG</i></li></ul></main>"
                ),
            },
            12: {
                "capture_id": 12,
                "html": (
                    "<main><ul><li><b>C</b><i>C</i></li>"
                    "<li><b>D</b><i>D</i></li></ul></main>"
                ),
            },
        },
    )
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
        storage=object(),
    )

    with pytest.raises(ValueError, match="capture 11 occurrence 2"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "capture_ids": [11, 12],
                "equal_relations": [
                    {
                        "source_field": "items/label",
                        "target_field": "items/copy",
                    }
                ],
            },
        )

    assert path.read_text(encoding="utf-8") == original


def test_derive_identity_rejects_cross_record_scope_binding(tmp_path) -> None:
    path = tmp_path / "0.codec.html"
    original = to_codec_html(
        Template(
            parts=[
                "<main>",
                Hole(
                    field="primary",
                    kind="iter",
                    item=Template(parts=["<b>", Hole(field="label"), "</b>"]),
                    count=(1, 1, 1),
                ),
                Hole(
                    field="secondary",
                    kind="iter",
                    item=Template(
                        parts=[
                            "<i>",
                            Hole(field="label"),
                            "</i><u>",
                            Hole(field="copy"),
                            "</u>",
                        ]
                    ),
                    count=(1, 1, 1),
                ),
                "</main>",
            ]
        )
    )
    path.write_text(original, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match="target execution scope"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "field_actions": [
                    {
                        "action": "derive_identity",
                        "field": "secondary/copy",
                        "source_field": "primary/label",
                    }
                ],
            },
        )

    assert path.read_text(encoding="utf-8") == original


def test_opaque_cascade_is_limited_to_the_selected_source_scope(tmp_path) -> None:
    path = tmp_path / "0.codec.html"

    def item() -> Template:
        return Template(
            parts=[
                "<b>",
                Hole(field="label"),
                "</b><i>",
                Hole(field="copy", derive=["identity", {"field": "label"}]),
                "</i>",
            ]
        )

    path.write_text(
        to_codec_html(
            Template(
                parts=[
                    "<main>",
                    Hole(field="primary", kind="iter", item=item(), count=(1, 1, 1)),
                    Hole(field="secondary", kind="iter", item=item(), count=(1, 1, 1)),
                    "</main>",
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
                {"action": "opaque", "field": "primary/label"}
            ],
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))
    paths = tool_codec._codec_hole_paths(edited)

    assert result["status"] == "ok"
    assert paths["primary/label"].opaque is True
    assert paths["primary/copy"].opaque is True
    assert paths["primary/copy"].derive is None
    assert paths["secondary/label"].opaque is False
    assert paths["secondary/copy"].opaque is False
    assert paths["secondary/copy"].derive == ["identity", {"field": "label"}]


def test_derive_identity_allows_only_runtime_derive_leaf_targets(tmp_path) -> None:
    path = tmp_path / "0.codec.html"
    original = to_codec_html(
        Template(
            parts=[
                "<main><h1>",
                Hole(field="title"),
                "</h1>",
                Hole(
                    field="content_scope",
                    kind="scope",
                    body=Template(parts=["<section>fixed</section>"]),
                    assert_depth="structure",
                ),
                "</main>",
            ]
        )
    )
    path.write_text(original, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match="ordinary atomic leaf"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "field_actions": [
                    {
                        "action": "derive_identity",
                        "field": "scope",
                        "source_field": "title",
                    }
                ],
            },
        )

    assert path.read_text(encoding="utf-8") == original


@pytest.mark.parametrize(
    "field_action, message",
    [
        (
            {"action": "rename", "field": "scope", "new_field": "content_scope"},
            "scope fields are not encoded",
        ),
        (
            {"action": "opaque", "field": "scope"},
            "requires an encodable leaf hole",
        ),
        (
            {"action": "volatile", "field": "scope"},
            "requires an encodable leaf hole",
        ),
    ],
)
def test_codec_edit_rejects_scope_actions_that_cannot_be_serialized(
    tmp_path,
    field_action: dict[str, str],
    message: str,
) -> None:
    path = tmp_path / "0.codec.html"
    original = to_codec_html(
        Template(
            parts=[
                "<main>",
                Hole(
                    field="content_scope",
                    kind="scope",
                    body=Template(parts=["<section>fixed</section>"]),
                    assert_depth="structure",
                ),
                "</main>",
            ]
        )
    )
    path.write_text(original, encoding="utf-8")
    context = SimpleNamespace(
        phase="build",
        package_path=str(tmp_path),
        apex_hostname="example.com",
    )

    with pytest.raises(ValueError, match=message):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "field_actions": [field_action],
            },
        )

    assert path.read_text(encoding="utf-8") == original


def test_edit_codec_contract_exact_path_renames_one_repeated_nested_field(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    path.write_text(
        to_codec_html(
            Template(
                parts=[
                    "<main>",
                    Hole(
                        field="primary_items",
                        kind="iter",
                        item=Template(parts=["<a>", Hole(field="label"), "</a>"]),
                        count=(1, 1, 1),
                    ),
                    Hole(
                        field="secondary_items",
                        kind="iter",
                        item=Template(parts=["<b>", Hole(field="label"), "</b>"]),
                        count=(1, 1, 1),
                    ),
                    "</main>",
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

    with pytest.raises(ValueError, match="ambiguous.*exact path"):
        tool_codec._edit_codec_contract(
            context,
            {
                "codec_path": "0.codec.html",
                "field_actions": [
                    {"action": "rename", "field": "label", "new_field": "primary_label"}
                ],
            },
        )

    result = tool_codec._edit_codec_contract(
        context,
        {
            "codec_path": "0.codec.html",
            "field_actions": [
                {
                    "action": "rename",
                    "field": "primary_items/label",
                    "new_field": "primary_label",
                }
            ],
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))
    fields = [hole.field for hole in edited.walk_holes()]

    assert result["status"] == "ok"
    assert result["applied"] == [
        {
            "action": "rename",
            "path": "primary_items/label",
            "old_field": "label",
            "new_field": "primary_label",
        }
    ]
    assert fields.count("primary_label") == 1
    assert fields.count("label") == 1


def test_codec_hole_paths_keep_iterator_item_and_separator_targets_distinct(
    tmp_path,
) -> None:
    path = tmp_path / "0.codec.html"
    path.write_text(
        to_codec_html(
            Template(
                parts=[
                    "<main>",
                    Hole(
                        field="items",
                        kind="iter",
                        item=Template(parts=["<b>", Hole(field="label"), "</b>"]),
                        separator=Template(
                            parts=["<i>", Hole(field="label"), "</i>"]
                        ),
                        count=(2, 2, 2),
                    ),
                    "</main>",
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
    before = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))

    assert set(tool_codec._codec_hole_paths(before)) == {
        "items",
        "items/label",
        "items/@separator/label",
    }

    result = tool_codec._edit_codec_contract(
        context,
        {
            "codec_path": "0.codec.html",
            "field_actions": [
                {
                    "action": "rename",
                    "field": "items/@separator/label",
                    "new_field": "separator_label",
                }
            ],
        },
    )
    edited = tool_codec.from_codec_html(path.read_text(encoding="utf-8"))
    fields = [hole.field for hole in edited.walk_holes()]

    assert result["status"] == "ok"
    assert fields.count("label") == 1
    assert fields.count("separator_label") == 1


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
        "semantic_fields": None,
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


def test_validate_codec_rejects_generic_stored_fields_with_actionable_targets(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def codec(field: str) -> str:
        return to_codec_html(
            Template(
                parts=[
                    "<main><h1>",
                    Hole(field="title"),
                    "</h1><p>",
                    Hole(field=field),
                    "</p></main>",
                ]
            )
        )

    codec_path = tmp_path / "0.codec.html"
    codec_path.write_text(codec("region_1"), encoding="utf-8")
    _install_samples(
        monkeypatch,
        {
            11: {
                "capture_id": 11,
                "url": "https://example.com/a",
                "html": "<main><h1>Alpha</h1><p>First body</p></main>",
            },
            12: {
                "capture_id": 12,
                "url": "https://example.com/b",
                "html": "<main><h1>Beta</h1><p>Second body</p></main>",
            },
        },
    )
    context = SimpleNamespace(
        package_path=str(tmp_path), apex_hostname="example.com", storage=object()
    )

    result = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )

    assert result["status"] == "validation_failed"
    assert result["reason"] == "generic_stored_fields_require_semantic_resolution"
    assert result["checks"]["semantic_fields"] is False
    assert result["semantic_review"]["target_fields"] == ["region_1"]
    assert result["repair_target_page"] == {
        "limit": 32,
        "returned": 1,
        "total": 1,
        "omitted": 0,
        "has_more": False,
        "page_complete": True,
    }
    [target] = result["repair_targets"]
    assert target["codec"] == "0.codec.html"
    assert target["kind"] == "resolve_generic_field"
    assert target["field"] == "region_1"
    assert target["required_action"] == "semantic_name_or_nonstored_boilerplate"
    assert target["codec_sha256"] == result["codec_sha256"]
    assert target["codec_span"]["field"] == "region_1"

    codec_path.write_text(codec("body"), encoding="utf-8")
    repaired = tool_codec._validate_codec(
        context,
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )

    assert repaired["status"] == "ok"
    assert repaired["checks"]["semantic_fields"] is True
    assert "repair_targets" not in repaired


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
    requested_field_sets = []

    def fake_scan(_codec, _samples, *, fields=None):
        requested_field_sets.append(fields)
        return {
            "status": "ok",
            "sample_count": 2,
            "equal_pairs": equal_pairs,
            "derive_candidates": derive_candidates,
            "vocabulary": {"urljoin": [2, 2]},
        }

    monkeypatch.setattr(tool_codec, "scan_codec_relations", fake_scan)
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
    assert requested_field_sets == [None, None, None, ["copy_4"]]


def test_compact_relation_scan_surfaces_large_unfocused_fail_fast_guidance(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "0.codec.html").write_text(_codec(), encoding="utf-8")
    _install_samples(monkeypatch)

    def fake_scan(_codec, _samples, *, fields=None):
        assert fields is None
        return {
            "status": "focused_fields_required",
            "sample_count": 2,
            "input_sample_count": 2,
            "complete_sample_count": 2,
            "partial_sample_count": 0,
            "skipped_sample_count": 0,
            "status_counts": {"ok": 2},
            "field_count": 900,
            "unfocused_field_limit": 128,
            "instruction": "Pass fields containing every named candidate.",
            "equal_pairs": [],
            "derive_candidates": [],
        }

    monkeypatch.setattr(tool_codec, "scan_codec_relations", fake_scan)
    result = tool_codec._scan_codec_relations(
        SimpleNamespace(package_path=str(tmp_path), storage=object()),
        {"codec_path": "0.codec.html", "capture_ids": [11, 12]},
    )

    assert result["status"] == "focused_fields_required"
    assert result["field_count"] == 900
    assert result["unfocused_field_limit"] == 128
    assert result["instruction"].startswith("Pass fields")
    assert result["relation_summary"]["relation_count"] == 0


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
    assert focused["edit_target_summary"] == {
        "target_count": 2,
        "exact_paths": ["region_1", "region_2"],
        "exact_paths_omitted": 0,
        "path_kinds": {"default": "var", "overrides": {}},
        "scope_paths": [],
        "embedded_paths": [],
        "project_embedded_paths": [],
        "embedded_prefixes": {},
        "action_requirements": {
            "rename": "not scope; pass new_field",
            "opaque|unopaque|volatile": "var only",
            "derive_identity": "atomic var pair in one record scope",
            "assert_scope|noextract": "scope_paths only",
            "project_embedded": "project_embedded_paths + listed prefix",
        },
        "ambiguous_bare_fields": [],
        "profile_fields_are_record_paths": True,
        "missing_fields_are_action_targets": False,
    }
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


def test_codec_edit_target_summary_distinguishes_scope_and_embedded_holes() -> None:
    codec = to_codec_html(
        Template(
            parts=[
                "<main>",
                Hole(
                    field="content_scope",
                    kind="scope",
                    body=Template(parts=["<h1>", Hole(field="title"), "</h1>"]),
                    assert_depth="structure",
                ),
                "<script>",
                Hole(
                    field="state",
                    content_kind="rich_html",
                    embedded="json",
                    embedded_align={
                        "constant": {"kind": "item"},
                        "data_paths": ["item.title"],
                        "decode": [],
                    },
                ),
                "</script></main>",
            ]
        )
    )

    summary = tool_codec._codec_edit_target_summary(codec)

    assert summary["exact_paths"] == [
        "scope",
        "scope/title",
        "state",
    ]
    assert summary["scope_paths"] == ["scope"]
    assert summary["path_kinds"] == {
        "default": "var",
        "overrides": {"scope": "scope"},
    }
    assert summary["embedded_paths"] == ["state"]
    assert summary["project_embedded_paths"] == ["state"]
    assert summary["embedded_prefixes"] == {
        "state": {
            "aligned_path_count": 2,
            "prefixes": [
                {"prefix": "item", "aligned_paths": 1},
                {"prefix": "item.title", "aligned_paths": 1},
                {"prefix": "kind", "aligned_paths": 1},
            ],
            "prefixes_omitted": 0,
        }
    }
    assert summary["missing_fields_are_action_targets"] is False
    assert "new_field" in summary["action_requirements"]["rename"]
    assert "scope_paths" in summary["action_requirements"]["assert_scope|noextract"]


def test_codec_edit_target_summary_marks_container_paths() -> None:
    codec = to_codec_html(
        Template(
            parts=[
                "<ul>",
                Hole(
                    field="items",
                    kind="iter",
                    item=Template(parts=["<li>", Hole(field="title"), "</li>"]),
                    count=(1, 1, 2),
                ),
                "</ul>",
            ]
        )
    )

    summary = tool_codec._codec_edit_target_summary(codec)

    assert summary["path_kinds"] == {
        "default": "var",
        "overrides": {"items": "iter"},
    }
    assert summary["scope_paths"] == []
    assert summary["project_embedded_paths"] == []
    assert summary["action_requirements"]["opaque|unopaque|volatile"] == "var only"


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
