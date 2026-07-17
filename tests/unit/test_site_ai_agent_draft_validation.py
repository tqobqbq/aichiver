from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from webarchiver.site_ai import agent_draft_validation
from webarchiver.site_ai.agent_draft_validation import (
    DraftValidationError,
    validate_agent_draft,
)
from webarchiver.site_ai.agent_lease import FinishArtifacts
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


def _codec_source() -> str:
    return to_codec_html(
        Template(
            page_type="article",
            url_patterns=("/items/*",),
            meta={
                "apex_hostname": "example.com",
                "record_schema": {
                    "record_type": "article",
                    "required_fields": ["title"],
                    "optional_fields": [],
                    "key_fields": ["title"],
                },
                "semantic_policy": {
                    "useful_data": ["title"],
                    "noise_even_if_variable": [],
                },
            },
            parts=["<main><h1>", Hole(field="title"), "</h1></main>"],
        )
    )


def _review_codec_source(parts: list[str | Hole]) -> str:
    fields = [part.field for part in parts if isinstance(part, Hole)]
    return to_codec_html(
        Template(
            page_type="article",
            url_patterns=("/items/*",),
            meta={
                "apex_hostname": "example.com",
                "record_schema": {
                    "record_type": "article",
                    "required_fields": fields,
                    "optional_fields": [],
                    "key_fields": fields[:1],
                },
                "semantic_policy": {
                    "useful_data": fields,
                    "noise_even_if_variable": [],
                },
            },
            parts=parts,
        )
    )


def _script_source() -> str:
    return (
        "from scripts.system.script_base import ScriptBase\n"
        "class GeneratedScript(ScriptBase):\n    pass\n"
        "_SCRIPT = GeneratedScript()\n"
        "simulate_schema = _SCRIPT.simulate_schema\n"
        "apply_schema = _SCRIPT.apply_schema\n"
        "receive_url = _SCRIPT.receive_url\n"
        "capture_url = _SCRIPT.capture_url\n"
        "analyze_html = _SCRIPT.analyze_html\n"
        "render_url = _SCRIPT.render_url\n"
        "render_capture = _SCRIPT.render_capture\n"
    )


def _write_valid_draft(root: Path, *, with_plans: bool = False) -> FinishArtifacts:
    root.mkdir()
    (root / "0.py").write_text(_script_source(), encoding="utf-8")
    (root / "0.codec.html").write_text(_codec_source(), encoding="utf-8")
    (root / "router.py").write_text(
        "def route_url(url):\n    return '0.py'\n", encoding="utf-8"
    )
    plans = {"plans.py:incremental": 60} if with_plans else {}
    if with_plans:
        (root / "plans.py").write_text(
            "def incremental(ctx):\n    return None\n", encoding="utf-8"
        )
    return FinishArtifacts(
        scripts=["0.py"],
        codecs=["0.codec.html"],
        router="router.py",
        plans=plans,
    )


def _install_historical_samples(
    monkeypatch,
    samples: list[dict[str, object]],
) -> None:
    monkeypatch.setattr(
        agent_draft_validation,
        "historical_html_samples_for_apex",
        lambda *_args, **_kwargs: samples,
    )
    monkeypatch.setattr(
        agent_draft_validation,
        "script_codec_names",
        lambda **_kwargs: {"0.py": "0.codec.html"},
    )
    monkeypatch.setattr(
        agent_draft_validation,
        "route_samples_to_codecs",
        lambda routed, **_kwargs: {"0.codec.html": routed},
    )


def test_validate_agent_draft_accepts_complete_package_and_reports_hashes(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root, with_plans=True)

    report = validate_agent_draft(
        draft_root=root,
        artifacts=artifacts,
        apex_hostname="example.com",
    )

    assert report["status"] == "ok"
    assert report["script_count"] == 1
    assert report["codec_count"] == 1
    assert report["historical_sample_count"] == 0
    hashes = report["artifact_sha256"]
    assert set(hashes) == {"0.py", "0.codec.html", "router.py", "plans.py"}
    assert all(len(digest) == 64 for digest in hashes.values())


def test_validate_agent_draft_reports_all_python_contract_failures(tmp_path) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root, with_plans=True)
    (root / "0.py").write_text(
        "class GeneratedScript:\n    pass\nreceive_url = object()\n", encoding="utf-8"
    )
    (root / "router.py").write_text("route = object()\n", encoding="utf-8")
    (root / "plans.py").write_text(
        "def other(ctx):\n    return None\n", encoding="utf-8"
    )

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
        )

    issues = "\n".join(raised.value.issues)
    assert "missing module-level crawler export(s)" in issues
    assert "crawler must subclass ScriptBase or SiteScript" in issues
    assert "missing module-level router export(s): route_url" in issues
    assert "missing module-level plans export(s): incremental" in issues
    assert raised.value.report["status"] == "failed"


def test_validate_agent_draft_rejects_unsafe_paths_and_non_bijective_artifacts(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    _write_valid_draft(root)
    (root / "1.codec.html").write_text(_codec_source(), encoding="utf-8")
    artifacts = FinishArtifacts(
        scripts=["0.py", "0.py"],
        codecs=["1.codec.html"],
        router="../router.py",
    )

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
        )

    issues = "\n".join(raised.value.issues)
    assert "agent draft router escapes root" in issues
    assert "crawler scripts must be unique numbered N.py files" in issues
    assert "numbered crawler/codec stems must form an exact bijection" in issues


def test_validate_agent_draft_rejects_invalid_codec_with_failed_report(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.codec.html").write_text("<main>not a codec</main>", encoding="utf-8")

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
        )

    assert any(issue.startswith("0.codec.html:") for issue in raised.value.issues)
    assert raised.value.report["status"] == "failed"
    assert "0.codec.html" in raised.value.report["artifact_sha256"]


def test_validate_agent_draft_rejects_duplicate_stored_addresses_for_repair(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        to_codec_html(
            Template(
                parts=[
                    '<main><a title="',
                    Hole(field="a_title"),
                    '"><img title="',
                    Hole(field="a_title"),
                    '"></a></main>',
                ]
            )
        ),
        encoding="utf-8",
    )

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
        )

    [issue] = raised.value.issues
    assert issue.startswith("0.codec.html: stored address collision:")
    assert "$.a_title x2[root#0,root#1]" in issue
    assert "prove equal => keep first stored" in issue
    assert "No re-induction/literal edits" in issue
    assert raised.value.report["duplicate_stored_addresses"] == {
        "0.codec.html": [
            {
                "address": "$.a_title",
                "count": 2,
                "positions": ["root#0", "root#1"],
                "positions_omitted": 0,
            }
        ]
    }
    assert raised.value.report["duplicate_stored_address_targets"] == {
        "0.codec.html": ["$.a_title"]
    }
    assert raised.value.report["duplicate_stored_address_counts"] == {
        "0.codec.html": 1
    }


def test_validate_agent_draft_rejects_remaining_exact_equal_stored_pairs(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        _review_codec_source(
            [
                "<main><i>",
                Hole(field="primary_label"),
                "</i><b>",
                Hole(field="mirror_label"),
                "</b></main>",
            ]
        ),
        encoding="utf-8",
    )
    samples = [
        {
            "url": "https://example.com/items/1",
            "html": "<main><i>Alpha</i><b>Alpha</b></main>",
        },
        {
            "url": "https://example.com/items/2",
            "html": "<main><i>Beta</i><b>Beta</b></main>",
        },
    ]
    _install_historical_samples(monkeypatch, samples)

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    [issue] = raised.value.issues
    assert issue.startswith("0.codec.html: exact equal stored targets remain:")
    assert "primary_label->mirror_label" in issue
    assert "identity derive" in issue
    assert "No re-induction/literal edits" in issue
    assert len(issue) <= 300
    assert raised.value.report["exact_equal_relation_targets"] == {
        "0.codec.html": [
            {"source": "primary_label", "target": "mirror_label"}
        ]
    }
    assert raised.value.report["exact_equal_relation_counts"] == {
        "0.codec.html": 1
    }


def test_validate_agent_draft_runs_historical_router_and_round_trip_gate(
    monkeypatch, tmp_path
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    samples = [
        {"url": "https://example.com/items/1", "html": "<main><h1>A</h1></main>"}
    ]
    observed: dict[str, object] = {}

    def fake_historical(db, *, apex_domain_id, storage_factory, limit):
        observed["historical"] = (db, apex_domain_id, storage_factory, limit)
        return samples

    def fake_script_codec_names(*, scripts, codecs):
        observed["declared"] = (scripts, codecs)
        return {"0.py": "0.codec.html"}

    def fake_route(candidate_samples, *, script_codecs, router_path):
        observed["routing"] = (candidate_samples, script_codecs, router_path)
        return {"0.codec.html": candidate_samples}

    def fake_round_trip(plan, codec_samples):
        observed["round_trip"] = (plan, codec_samples)
        return [
            {
                "index": 0,
                "url": samples[0]["url"],
                "status": "ok",
                "passed": True,
                "round_trip_equal": True,
                "drift": [],
                "drift_hint": "",
            }
        ]

    monkeypatch.setattr(
        agent_draft_validation, "historical_html_samples_for_apex", fake_historical
    )
    monkeypatch.setattr(
        agent_draft_validation, "script_codec_names", fake_script_codec_names
    )
    monkeypatch.setattr(agent_draft_validation, "route_samples_to_codecs", fake_route)
    monkeypatch.setattr(
        agent_draft_validation, "observe_codec_round_trip_samples", fake_round_trip
    )
    storage_factory = lambda: object()

    with Session() as db:
        report = validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=storage_factory,
        )

    assert report["status"] == "ok"
    assert report["historical_sample_count"] == 1
    assert observed["historical"] == (db, 7, storage_factory, 10)
    assert observed["round_trip"][1:] == (samples,)


def test_noncanonical_codec_reports_exact_historical_anchor_repair_target(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    canonical = _review_codec_source(
        [
            '<script>setHeader("<span>',
            Hole(field="title"),
            '</span>\\");',
            Hole(field="tail"),
            "</script>",
        ]
    )
    (root / "0.codec.html").write_text(
        canonical.replace("\n</script>", "\n \n</script>", 1),
        encoding="utf-8",
    )
    samples = [
        {
            "capture_id": 17,
            "url": "https://example.com/items/1",
            "html": '<script>setHeader("<span>A</span>");middle</script>',
        }
    ]
    _install_historical_samples(monkeypatch, samples)

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    assert "codec text fixed-point failed" in str(raised.value)
    target = raised.value.report["repair_targets"][0]
    assert target == {
        "codec": "0.codec.html",
        "kind": "historical_drift",
        "field": "*",
        "drift_kind": "anchor",
        "reason": "anchor_missing",
        "expected": '</span>\\");',
        "observed": '</span>");',
        "samples": [
            {
                "index": 0,
                "capture_id": 17,
                "url": "https://example.com/items/1",
            }
        ],
    }


def test_validate_agent_draft_rejects_unreviewed_all_generic_codec_with_actionable_fields(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        _review_codec_source(
            [
                "<main><h1>",
                Hole(field="region_1"),
                "</h1><h2>Details</h2><section>",
                Hole(field="region_2", content_kind="rich_html"),
                "</section></main>",
            ]
        ),
        encoding="utf-8",
    )
    samples = [
        {
            "url": "https://example.com/items/1",
            "html": "<main><h1>Alpha</h1><h2>Details</h2><section><p>A</p></section></main>",
        },
        {
            "url": "https://example.com/items/2",
            "html": "<main><h1>Beta</h1><h2>Details</h2><section><p>B</p></section></main>",
        },
    ]
    _install_historical_samples(monkeypatch, samples)

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    issues = "\n".join(raised.value.issues)
    assert "Rename plain [region_1[Details]]" in issues
    assert "must_lift_shared_markup=true: region_2<p>" in issues
    assert "field renames cannot satisfy maximality" in issues
    assert all(len(issue) <= 300 for issue in raised.value.issues)


def test_validate_agent_draft_requests_focused_review_when_all_generic_values_are_markup(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        _review_codec_source(
            [
                "<main><h2>Details</h2><section>",
                Hole(field="region_1", content_kind="rich_html"),
                "</section></main>",
            ]
        ),
        encoding="utf-8",
    )
    samples = [
        {"html": "<main><h2>Details</h2><section><p>A</p></section></main>"},
        {"html": "<main><h2>Details</h2><section><p>B</p></section></main>"},
    ]
    _install_historical_samples(monkeypatch, samples)

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    [issue] = raised.value.issues
    assert "must_lift_shared_markup=true: region_1<p>" in issue
    assert "field renames cannot satisfy maximality" in issue


def test_validate_agent_draft_reviews_plain_leaf_present_in_optional_samples(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        _review_codec_source(
            [
                "<main>",
                Hole(
                    field="region_1",
                    kind="opt",
                    body=Template(
                        parts=[
                            "<aside><h2>Promo</h2><span>",
                            Hole(field="region_2"),
                            "</span></aside>",
                        ]
                    ),
                    presence=2 / 3,
                ),
                "</main>",
            ]
        ),
        encoding="utf-8",
    )
    samples = [
        {"html": "<main><aside><h2>Promo</h2><span>A</span></aside></main>"},
        {"html": "<main></main>"},
        {"html": "<main><aside><h2>Promo</h2><span>B</span></aside></main>"},
    ]
    _install_historical_samples(monkeypatch, samples)

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    [issue] = raised.value.issues
    assert "Rename plain [region_2[Promo]]" in issue


def test_validate_agent_draft_reviews_generic_rich_fragment_in_mixed_semantic_codec(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        _review_codec_source(
            [
                "<main><h1>",
                Hole(field="title"),
                "</h1><h2>Details</h2><section>",
                Hole(field="region_1", content_kind="rich_html"),
                "</section></main>",
            ]
        ),
        encoding="utf-8",
    )
    samples = [
        {
            "html": "<main><h1>Alpha</h1><h2>Details</h2><section><p>A</p></section></main>"
        },
        {
            "html": "<main><h1>Beta</h1><h2>Details</h2><section><p>B</p></section></main>"
        },
    ]
    _install_historical_samples(monkeypatch, samples)

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    [issue] = raised.value.issues
    assert "must_lift_shared_markup=true: region_1<p>" in issue
    assert "field renames cannot satisfy maximality" in issue


def test_validate_agent_draft_requires_semantic_name_for_indivisible_generic_rich_fragment(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)

    def source(field: str) -> str:
        return _review_codec_source(
            [
                "<main><h1>",
                Hole(field="title"),
                "</h1><h2>Details</h2><section>",
                Hole(field=field, content_kind="rich_html"),
                "</section></main>",
            ]
        )

    (root / "0.codec.html").write_text(source("region_1"), encoding="utf-8")
    samples = [
        {
            "html": "<main><h1>Alpha</h1><h2>Details</h2>"
            "<section><p>A</p></section></main>"
        },
        {
            "html": "<main><h1>Beta</h1><h2>Details</h2>"
            "<section><div>B</div></section></main>"
        },
    ]
    _install_historical_samples(monkeypatch, samples)

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    [issue] = raised.value.issues
    targets = tuple(raised.value.report["semantic_review_targets"]["0.codec.html"])
    assert targets == ("region_1",)
    assert "Rich [region_1[Details]]" in issue
    assert "each must leave region_N by finish" in issue
    assert "shared/separable => literal/opt + named leaves" in issue
    assert "focused evidence proves indivisible => one rich var renamed by adjacent label" in issue
    assert "<p>" not in issue
    assert "<div>" not in issue
    assert len(issue) <= 300

    (root / "0.codec.html").write_text(source("details"), encoding="utf-8")
    with Session() as db:
        report = validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
            semantic_review_targets={"0.codec.html": targets},
        )

    assert report["status"] == "ok"


def test_validate_agent_draft_frozen_targets_do_not_roll_into_noise_holes(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)

    def source(first: str, second: str) -> str:
        return _review_codec_source(
            [
                "<main><h1>",
                Hole(field="title"),
                "</h1><section id='a'>",
                Hole(field=first, content_kind="rich_html"),
                "</section><section id='b'>",
                Hole(field=second, content_kind="rich_html"),
                "</section><aside>",
                Hole(field="region_3", content_kind="rich_html"),
                "</aside></main>",
            ]
        )

    samples = [
        {
            "html": "<main><h1>Alpha</h1><section id='a'><p>A</p></section>"
            "<section id='b'><b>B</b></section><aside><i>C</i></aside></main>"
        },
        {
            "html": "<main><h1>Beta</h1><section id='a'><div>D</div></section>"
            "<section id='b'><strong>E</strong></section>"
            "<aside><em>F</em></aside></main>"
        },
    ]
    _install_historical_samples(monkeypatch, samples)
    (root / "0.codec.html").write_text(source("region_1", "region_2"), encoding="utf-8")

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    targets = tuple(raised.value.report["semantic_review_targets"]["0.codec.html"])
    assert targets == ("region_1", "region_2")
    (root / "0.codec.html").write_text(source("details_a", "details_b"), encoding="utf-8")

    with Session() as db:
        report = validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
            semantic_review_targets={"0.codec.html": targets},
        )

    assert report["status"] == "ok"


def test_validate_agent_draft_scans_shared_markup_after_first_profile_page(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    parts: list[str | Hole] = ["<main>"]
    first = ["<main>"]
    second = ["<main>"]
    for index in range(13):
        prefix = f'<section data-slot="{index:02d}">'
        field = f"slot_{index:02d}"
        parts.extend([prefix, Hole(field=field, content_kind="rich_html"), "</section>"])
        if index < 12:
            first.extend([prefix, f"<p>A{index:02d}</p>", "</section>"])
            second.extend([prefix, f"<div>B{index:02d}</div>", "</section>"])
        else:
            first.extend([prefix, "<em>A12</em>", "</section>"])
            second.extend([prefix, "<em>B12</em>", "</section>"])
    parts.append("</main>")
    first.append("</main>")
    second.append("</main>")
    (root / "0.codec.html").write_text(
        _review_codec_source(parts),
        encoding="utf-8",
    )
    _install_historical_samples(
        monkeypatch,
        [{"html": "".join(first)}, {"html": "".join(second)}],
    )

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    assert raised.value.report["shared_markup_targets"] == {
        "0.codec.html": [
            {
                "field": "slot_12",
                "present_on": 2,
                "occurrences": 2,
                "distinct": 2,
                "markup_values": 2,
                "shape_count": 1,
                "common_tags": ["em"],
                "must_lift_shared_markup": True,
            }
        ]
    }
    assert raised.value.report["shared_markup_counts"] == {"0.codec.html": 1}
    assert raised.value.report["shared_markup_audits"] == {
        "0.codec.html": {
            "candidate_count": 13,
            "markup_offsets_scanned": [0, 12],
            "must_lift_count": 1,
        }
    }
    assert "must_lift_shared_markup=true: slot_12<em>" in str(raised.value)


def test_validate_agent_draft_shared_markup_gate_survives_rename_and_identical_values(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    samples = [
        {
            "html": '<main><h1>Alpha</h1><section><!--metadata-->'
            '<aside class="badge">Fixed</aside><!--/metadata--></section></main>'
        },
        {
            "html": '<main><h1>Beta</h1><section><!--metadata-->'
            '<aside class="badge">Fixed</aside><!--/metadata--></section></main>'
        },
        {"html": "<main><h1>Gamma</h1><section></section></main>"},
    ]
    _install_historical_samples(monkeypatch, samples)

    for field in ("region_1", "product_metadata"):
        (root / "0.codec.html").write_text(
            to_codec_html(
                Template(
                    page_type="article",
                    url_patterns=("/items/*",),
                    meta={
                        "apex_hostname": "example.com",
                        "record_schema": {
                            "record_type": "article",
                            "required_fields": ["title"],
                            "optional_fields": ["metadata_block"],
                            "key_fields": ["title"],
                        },
                        "semantic_policy": {
                            "useful_data": ["title", "metadata_block"],
                            "noise_even_if_variable": [],
                        },
                    },
                    parts=[
                        "<main><h1>",
                        Hole(field="title"),
                        "</h1><section>",
                        Hole(
                            field="metadata_block",
                            kind="opt",
                            presence=2 / 3,
                            body=Template(
                                parts=[
                                    "<!--metadata-->",
                                    Hole(field=field, content_kind="rich_html"),
                                    "<!--/metadata-->",
                                ]
                            ),
                        ),
                        "</section></main>",
                    ],
                )
            ),
            encoding="utf-8",
        )
        with Session() as db, pytest.raises(DraftValidationError) as raised:
            validate_agent_draft(
                draft_root=root,
                artifacts=artifacts,
                apex_hostname="example.com",
                db=db,
                apex_domain_id=7,
                storage_factory=lambda: object(),
            )

        [target] = raised.value.report["shared_markup_targets"]["0.codec.html"]
        assert target == {
            "field": f"metadata_block.{field}",
            "present_on": 2,
            "occurrences": 2,
            "distinct": 1,
            "markup_values": 2,
            "shape_count": 1,
            "common_tags": ["aside"],
            "must_lift_shared_markup": True,
        }
        assert (
            f"must_lift_shared_markup=true: metadata_block.{field}<aside>"
            in str(raised.value)
        )
        assert "field renames cannot satisfy maximality" in str(raised.value)


def test_validate_agent_draft_accepts_rich_values_without_shared_markup_candidate(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        _review_codec_source(
            [
                "<main><section>",
                Hole(field="details", content_kind="rich_html"),
                "</section></main>",
            ]
        ),
        encoding="utf-8",
    )
    _install_historical_samples(
        monkeypatch,
        [
            {"html": "<main><section><p>A</p></section></main>"},
            {"html": "<main><section><div>B</div></section></main>"},
        ],
    )

    with Session() as db:
        report = validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
        )

    assert report["status"] == "ok"
    assert report["shared_markup_targets"] == {}
    assert report["shared_markup_counts"] == {}
    assert report["shared_markup_audits"] == {
        "0.codec.html": {
            "candidate_count": 1,
            "markup_offsets_scanned": [0],
            "must_lift_count": 0,
        }
    }
