from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from webarchiver.site_ai import agent_draft_validation
from webarchiver.site_ai.agent_draft_validation import (
    DraftValidationError,
    validate_agent_draft,
)
from webarchiver.site_ai.agent_lease import FinishArtifacts
from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.induction_state import INDUCTION_STATE_PROFILE
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html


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


def _review_codec_source(
    parts: list[str | Hole],
    *,
    page_type: str = "article",
) -> str:
    fields = [part.field for part in parts if isinstance(part, Hole)]
    return to_codec_html(
        Template(
            page_type=page_type,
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
        active_crawl=(
            {
                "worthwhile": True,
                "evidence": "stable incremental discovery supports periodic crawling",
            }
            if plans
            else {
                "worthwhile": False,
                "reason": "no evidence-backed periodic discovery value",
            }
        ),
        live_checks=[{"url": "https://example.com/", "page_type": "article", "crawler": "0.py", "source_capture_ids": [1], "record_types": ["article"], "required_fields": ["source_url", "title"], "min_records": 1}],
        knowledge={"no_candidate_reason": "test fixture produced no reusable cross-site lesson"},
    )


def _write_listing_flow_draft(
    root: Path,
    *,
    submission_call: bool,
) -> FinishArtifacts:
    root.mkdir()
    script = _script_source()
    if submission_call:
        script = (
            "from scripts.system.script_base import ScriptBase\n"
            "from webarchiver.script_api import submit_url as enqueue\n"
            "class GeneratedScript(ScriptBase):\n"
            "    def site_ai_record_view(self, *, script_id, url, capture_result, artifact_id):\n"
            "        record = super().site_ai_record_view(script_id=script_id, url=url, capture_result=capture_result, artifact_id=artifact_id)\n"
            "        for discovered_url in record['detail_urls']:\n"
            "            enqueue(discovered_url)\n"
            "        enqueue(record['next_url'])\n"
            "        return record\n"
            "_SCRIPT = GeneratedScript()\n"
            "simulate_schema = _SCRIPT.simulate_schema\n"
            "apply_schema = _SCRIPT.apply_schema\n"
            "receive_url = _SCRIPT.receive_url\n"
            "capture_url = _SCRIPT.capture_url\n"
            "analyze_html = _SCRIPT.analyze_html\n"
            "render_url = _SCRIPT.render_url\n"
            "render_capture = _SCRIPT.render_capture\n"
        )
    (root / "0.py").write_text(script, encoding="utf-8")
    (root / "1.py").write_text(_script_source(), encoding="utf-8")
    (root / "0.codec.html").write_text(
        to_codec_html(
            Template(
                page_type="item-listing",
                url_patterns=("/items*",),
                meta={
                    "apex_hostname": "example.com",
                    "record_schema": {
                        "record_type": "item-listing",
                        "required_fields": ["detail_urls", "next_url"],
                        "optional_fields": [],
                        "key_fields": ["detail_urls"],
                    },
                    "semantic_policy": {
                        "useful_data": ["detail_urls", "next_url"],
                        "noise_even_if_variable": [],
                    },
                },
                parts=[
                    '<main><a class="detail" href="',
                    Hole(field="detail_urls"),
                    '">detail</a><a class="next" href="',
                    Hole(field="next_url"),
                    '">next</a></main>',
                ],
            )
        ),
        encoding="utf-8",
    )
    (root / "1.codec.html").write_text(
        to_codec_html(
            Template(
                page_type="item-detail",
                url_patterns=("/items/*",),
                meta={
                    "apex_hostname": "example.com",
                    "record_schema": {
                        "record_type": "item",
                        "required_fields": ["body"],
                        "optional_fields": [],
                        "key_fields": ["body"],
                    },
                    "semantic_policy": {
                        "useful_data": ["body"],
                        "noise_even_if_variable": [],
                    },
                },
                parts=["<main><article>", Hole(field="body"), "</article></main>"],
            )
        ),
        encoding="utf-8",
    )
    (root / "router.py").write_text(
        "from urllib.parse import urlsplit\n"
        "def route_url(url):\n"
        "    path = urlsplit(url).path\n"
        "    return '1.py' if path.startswith('/items/') else '0.py'\n",
        encoding="utf-8",
    )
    return FinishArtifacts(
        scripts=["0.py", "1.py"],
        codecs=["0.codec.html", "1.codec.html"],
        router="router.py",
        active_crawl={
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
        live_checks=[
            {
                "url": "https://example.com/items",
                "page_type": "item-listing",
                "page_role": "listing",
                "crawler": "0.py",
                "source_capture_ids": [1],
                "record_types": ["item-listing"],
                "required_fields": ["source_url", "detail_urls", "next_url"],
                "discovery_links": [
                    {
                        "field": "detail_urls",
                        "target_crawler": "1.py",
                        "target_page_type": "item-detail",
                    }
                ],
                "pagination": {
                    "next_url_field": "next_url",
                    "target_crawler": "0.py",
                },
            },
            {
                "url": "https://example.com/items/1",
                "page_type": "item-detail",
                "page_role": "detail",
                "crawler": "1.py",
                "source_capture_ids": [2],
                "record_types": ["item"],
                "required_fields": ["source_url", "body"],
                "primary_content_fields": ["body"],
            },
        ],
        knowledge={"no_candidate_reason": "no reusable lesson"},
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


def _historical_repair_targets(
    failures: list[dict[str, object]],
    source: str,
) -> list[dict[str, object]]:
    targets, page = agent_draft_validation._repair_targets(
        historical_round_trip_failures={"0.codec.html": failures},
        shared_markup_targets={},
        shared_markup_evidence={},
        exact_equal_relation_targets={},
        semantic_review_targets={},
        semantic_review_evidence={},
        duplicate_stored_address_targets={},
        duplicate_stored_address_counts={},
        codec_sources={"0.codec.html": source},
    )
    assert page["returned"] == len(targets)
    assert page["total"] == len(targets)
    return targets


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


def test_validate_agent_draft_rejects_induced_codec_without_certification(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    induction_state = {
        "profile": INDUCTION_STATE_PROFILE,
        "evidence": {
            "0.codec.html": [
                {
                    "structure_group_id": "structure-test",
                    "capture_ids": [11, 12],
                    "instance_urls": [
                        "https://example.com/items/11",
                        "https://example.com/items/12",
                    ],
                }
            ]
        },
        "certifications": {},
    }

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            induction_state=induction_state,
        )

    holdout = raised.value.report["induction_holdout"]
    assert holdout["passed"] is False
    assert holdout["required_codec_count"] == 1
    assert holdout["certified_codec_count"] == 0
    assert holdout["repair_codec_names"] == ["0.codec.html"]
    assert holdout["category_counts"] == {"certification_missing": 1}
    assert any(
        issue.startswith("0.codec.html: induced codec requires validate_codec success")
        for issue in raised.value.issues
    )


def test_validate_agent_draft_rejects_every_undeclared_python_file(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root, with_plans=True)
    helpers = root / "helpers"
    helpers.mkdir()
    (helpers / "__init__.py").write_text("", encoding="utf-8")
    (helpers / "secret.py").write_text("VALUE = 1\n", encoding="utf-8")

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
        )

    policy = raised.value.report["generated_code_capability_policy"]
    assert policy["passed"] is False
    assert policy["declared_python_files"] == ["0.py", "plans.py", "router.py"]
    assert policy["undeclared_python_files"] == [
        "helpers/__init__.py",
        "helpers/secret.py",
    ]
    assert policy["path_issues"] == [
        "undeclared Python file in agent draft is not allowed: helpers/__init__.py",
        "undeclared Python file in agent draft is not allowed: helpers/secret.py",
    ]


def test_validate_agent_draft_rejects_unrequested_plans_module(tmp_path) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "plans.py").write_text(
        "def incremental(ctx):\n    return None\n",
        encoding="utf-8",
    )

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
        )

    policy = raised.value.report["generated_code_capability_policy"]
    assert policy["passed"] is False
    assert policy["declared_python_files"] == ["0.py", "router.py"]
    assert policy["undeclared_python_files"] == ["plans.py"]
    assert policy["path_issues"] == [
        "undeclared Python file in agent draft is not allowed: plans.py"
    ]


def test_validate_agent_draft_accepts_live_check_matching_codec_contract(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    base = _write_valid_draft(root)
    artifacts = FinishArtifacts(
        scripts=base.scripts,
        codecs=base.codecs,
        router=base.router,
        active_crawl={
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
        live_checks=[
            {
                "url": "https://example.com/items/1",
                "page_type": "article",
                "crawler": "0.py",
                "source_capture_ids": [1, 2],
                "record_types": ["article"],
                "required_fields": ["source_url", "title"],
                "min_records": 1,
            }
        ],
        knowledge={"no_candidate_reason": "test fixture produced no reusable cross-site lesson"},
    )

    report = validate_agent_draft(
        draft_root=root,
        artifacts=artifacts,
        apex_hostname="example.com",
        strict_live_contract=True,
    )

    assert report["live_check_contract_issues"] == []
    assert report["live_check_contracts"] == [
        {
            "crawler": "0.py",
            "codec": "0.codec.html",
            "record_types": ["article"],
            "known_fields": ["source_url", "title"],
            "known_field_count": 2,
            "issues": [],
        }
    ]


def test_validate_agent_draft_rejects_retained_listing_urls_without_submission(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_listing_flow_draft(root, submission_call=False)

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            strict_live_contract=True,
        )

    assert raised.value.report["live_check_contract_issues"] == [
        "live check 0.py: listing declares discovery or next-page URLs, but its "
        "crawler has no call to capture_routed_url, submit_url, or submit_urls; "
        "retaining or emitting URLs does not submit them to the passive flow"
    ]


def test_validate_agent_draft_accepts_import_aliased_listing_submission_call(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_listing_flow_draft(root, submission_call=True)

    report = validate_agent_draft(
        draft_root=root,
        artifacts=artifacts,
        apex_hostname="example.com",
        strict_live_contract=True,
    )

    assert report["status"] == "ok"
    assert report["live_check_contract_issues"] == []


def test_validate_agent_draft_rejects_unrouted_code_owned_entries_without_echo(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.py").write_text(
        _script_source()
        + "\nimport re\ndef parse(value):\n"
        + "    match = re.search(r'(x)', value)\n"
        + "    return match.group(1) if match else None\n",
        encoding="utf-8",
    )
    secret_entry = "https://example.com/tags/private-subject/manga"
    monkeypatch.setattr(
        agent_draft_validation,
        "audit_code_owned_target_routing",
        lambda *_args, **_kwargs: {
            "profile": "webarchiver-target-routing-v1",
            "configured": True,
            "subject_entry_count": 2,
            "generalized_probe_count": 1,
            "live_check_near_miss_count": 0,
            "violation_count": 1,
            "category_counts": {"target_entry_unrouted": 1},
            "passed": False,
        },
    )

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            strict_live_contract=True,
        )

    assert raised.value.report["target_routing"]["status"] == "failed"
    assert raised.value.report["target_routing"]["category_counts"] == {
        "target_entry_unrouted": 1
    }
    assert raised.value.report["generated_code_capability_policy"]["passed"] is False
    assert any(
        issue == "target routing contract failed: target_entry_unrouted (1)"
        for issue in raised.value.issues
    )
    assert secret_entry not in repr(raised.value.report)


def test_validate_agent_draft_target_routing_forwards_only_query_detail_identity_urls(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    base = _write_listing_flow_draft(root, submission_call=True)
    payload = base.model_dump(mode="python")
    listing, path_detail = payload["live_checks"]
    listing["url"] = "https://example.com/items?page=private-listing"
    query_detail = dict(path_detail)
    query_detail["url"] = (
        "https://example.com/show.php?private_identity_key=987654"
    )
    payload["live_checks"] = [listing, path_detail, query_detail]
    artifacts = FinishArtifacts.model_validate(payload)
    observed: dict[str, tuple[str, ...]] = {}

    def reject_query_identity(*_args, **kwargs):
        observed["live_check_urls"] = tuple(kwargs["live_check_urls"])
        observed["query_identity_urls"] = tuple(kwargs["query_identity_urls"])
        return {
            "profile": "webarchiver-target-routing-v1",
            "configured": True,
            "violation_count": 1,
            "category_counts": {"required_query_key_not_enforced": 1},
            "passed": False,
        }

    monkeypatch.setattr(
        agent_draft_validation,
        "audit_code_owned_target_routing",
        reject_query_identity,
    )

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            strict_live_contract=True,
        )

    assert observed["live_check_urls"] == tuple(
        check.url for check in artifacts.live_checks
    )
    assert observed["query_identity_urls"] == (query_detail["url"],)
    assert raised.value.report["target_routing"]["category_counts"] == {
        "required_query_key_not_enforced": 1
    }
    encoded = repr(raised.value.report)
    assert query_detail["url"] not in encoded
    assert "private_identity_key" not in encoded
    assert "987654" not in encoded


def test_validate_agent_draft_rejects_unexecutable_live_check_contract(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    base = _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        to_codec_html(
            Template(
                page_type="type-0",
                parts=[
                    '<main><meta name="description" content="',
                    Hole(field="meta_content"),
                    '"></main>',
                ],
            )
        ),
        encoding="utf-8",
    )
    raw_media_field = "script.props.pageProps.items[0].image"
    artifacts = FinishArtifacts(
        scripts=base.scripts,
        codecs=base.codecs,
        router=base.router,
        active_crawl={
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
        live_checks=[
            {
                "url": "https://example.com/items/1",
                "page_type": "article detail",
                "crawler": "0.py",
                "source_capture_ids": [1, 2],
                "record_types": ["article"],
                "required_fields": [
                    "source_url",
                    "title",
                    "page.title",
                    "meta_content",
                ],
                "min_records": 1,
                "expect_media": True,
                "media_fields": [raw_media_field],
            }
        ],
        knowledge={"no_candidate_reason": "test fixture produced no reusable cross-site lesson"},
    )

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            strict_live_contract=True,
        )

    issues = raised.value.report["live_check_contract_issues"]
    assert any("record_types ['article'] do not match codec types ['type-0']" in issue for issue in issues)
    assert any(
        "required_fields field 'title' is not a flat field declared by the codec schema"
        in issue
        for issue in issues
    )
    assert any(
        "required_fields field 'page.title' is not a flat field declared by the codec schema"
        in issue
        for issue in issues
    )
    assert any("required_fields field 'meta_content' is a provisional generic name" in issue for issue in issues)
    assert any(f"media_fields field '{raw_media_field}' is a raw embedded path" in issue for issue in issues)
    assert all(
        "live_check_contracts.known_fields" in issue
        and "validate_codec.live_contract.fields" in issue
        for issue in issues
        if " field " in issue
    )
    assert raised.value.report["live_check_contracts"][0]["known_fields"] == [
        "meta_content",
        "source_url",
    ]


def test_validate_live_check_contract_rejects_page_type_mismatch(tmp_path) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    artifacts.live_checks[0].page_type = "different-page"

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            strict_live_contract=True,
        )

    assert any(
        "page_type 'different-page' does not match codec page_type 'article'"
        in issue
        for issue in raised.value.report["live_check_contract_issues"]
    )


def test_validate_live_check_contract_rejects_next_page_targeting_detail_codec() -> None:
    artifacts = FinishArtifacts(
        scripts=["0.py", "1.py"],
        codecs=["0.codec.html", "1.codec.html"],
        router="router.py",
        active_crawl={
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
        live_checks=[
            {
                "url": "https://example.com/items",
                "page_type": "item-listing",
                "page_role": "listing",
                "crawler": "0.py",
                "source_capture_ids": [1],
                "record_types": ["item-listing"],
                "required_fields": ["source_url", "detail_urls", "next_url"],
                "discovery_links": [
                    {
                        "field": "detail_urls",
                        "target_crawler": "1.py",
                        "target_page_type": "item-detail",
                    }
                ],
                "pagination": {
                    "next_url_field": "next_url",
                    "target_crawler": "1.py",
                },
            },
            {
                "url": "https://example.com/items/1",
                "page_type": "item-detail",
                "page_role": "detail",
                "crawler": "1.py",
                "source_capture_ids": [2],
                "record_types": ["item"],
                "required_fields": ["source_url", "body"],
                "primary_content_fields": ["body"],
            },
        ],
        knowledge={"no_candidate_reason": "no reusable lesson"},
    )
    listing = Template(
        page_type="item-listing",
        meta={
            "record_schema": {
                "record_type": "item-listing",
                "required_fields": ["source_url", "detail_urls", "next_url"],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {
                "useful_data": ["detail_urls", "next_url"],
                "noise_even_if_variable": [],
            },
        },
    )
    detail = Template(
        page_type="item-detail",
        meta={
            "record_schema": {
                "record_type": "item",
                "required_fields": ["source_url", "body"],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {
                "useful_data": ["body"],
                "noise_even_if_variable": [],
            },
        },
    )

    issues, _summaries = agent_draft_validation._validate_live_check_contracts(
        artifacts,
        {"0.codec.html": listing, "1.codec.html": detail},
    )

    assert any(
        "next_url target crawler '1.py' has codec page_type 'item-detail', "
        "expected listing page_type 'item-listing'" in issue
        for issue in issues
    )


def test_validate_live_check_contract_rejects_next_page_incompatible_schema() -> None:
    artifacts = FinishArtifacts(
        scripts=["0.py", "1.py"],
        codecs=["0.codec.html", "1.codec.html"],
        router="router.py",
        active_crawl={
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
        live_checks=[
            {
                "url": "https://example.com/items?page=1",
                "page_type": "item-listing",
                "page_role": "listing",
                "crawler": "0.py",
                "source_capture_ids": [1],
                "record_types": ["item-listing"],
                "required_fields": ["source_url", "entities", "next_url"],
                "inline_entity_fields": ["entities"],
                "pagination": {
                    "next_url_field": "next_url",
                    "target_crawler": "1.py",
                },
            },
            {
                "url": "https://example.com/items?page=2",
                "page_type": "item-listing",
                "page_role": "listing",
                "crawler": "1.py",
                "source_capture_ids": [2],
                "record_types": ["other-listing"],
                "required_fields": ["source_url", "other_entities", "is_terminal"],
                "inline_entity_fields": ["other_entities"],
                "pagination": {"terminal_field": "is_terminal"},
            },
        ],
        knowledge={"no_candidate_reason": "no reusable lesson"},
    )

    def listing_template(record_type: str, fields: list[str]) -> Template:
        return Template(
            page_type="item-listing",
            meta={
                "record_schema": {
                    "record_type": record_type,
                    "required_fields": fields,
                    "key_fields": ["source_url"],
                },
                "semantic_policy": {
                    "useful_data": fields[1:],
                    "noise_even_if_variable": [],
                },
            },
        )

    issues, _summaries = agent_draft_validation._validate_live_check_contracts(
        artifacts,
        {
            "0.codec.html": listing_template(
                "item-listing", ["source_url", "entities", "next_url"]
            ),
            "1.codec.html": listing_template(
                "other-listing",
                ["source_url", "other_entities", "is_terminal"],
            ),
        },
    )

    assert any(
        "next_url target crawler '1.py' cannot satisfy record_types "
        "['item-listing']" in issue
        for issue in issues
    )
    assert any(
        "next_url target crawler '1.py' cannot satisfy required_fields "
        "['entities', 'next_url']" in issue
        for issue in issues
    )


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


def test_validate_agent_draft_rejects_generated_code_capability_bypasses(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root, with_plans=True)
    (root / "0.py").write_text(
        "import os\n" + _script_source() + "\nsecret = os.environ.get('TOKEN')\n",
        encoding="utf-8",
    )
    (root / "router.py").write_text(
        "import requests\ndef route_url(url):\n    return '0.py'\n",
        encoding="utf-8",
    )
    (root / "plans.py").write_text(
        "from sqlalchemy import text\n"
        "def incremental(ctx):\n    return ctx.db.execute(text('select 1'))\n",
        encoding="utf-8",
    )

    with pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
        )

    policy = raised.value.report["generated_code_capability_policy"]
    assert policy["passed"] is False
    assert set(policy["issues"]) == {"0.py", "router.py", "plans.py"}
    issues = "\n".join(raised.value.issues)
    assert "import os is not allowed" in issues
    assert "attribute environ is not allowed" in issues
    assert "import requests is not allowed" in issues
    assert "import sqlalchemy is not allowed" in issues
    assert "attribute db is not allowed" in issues


def test_generated_code_capability_policy_accepts_public_script_interfaces(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "from pathlib import Path as _Path\n"
        "from urllib.parse import parse_qs, urlsplit\n"
        "from webarchiver.script_api import fetch_http, store_artifact\n"
        "package_dir = str(_Path(__file__).resolve().parent)\n"
        "def fetch(url):\n"
        "    host = urlsplit(url).hostname\n"
        "    query = parse_qs(urlsplit(url)[3])\n"
        "    return fetch_http(url) if host or query else None\n",
        encoding="utf-8",
    )

    assert agent_draft_validation.validate_generated_code_capabilities(source) == []


def test_generated_code_capability_policy_rejects_crawler_render_overrides(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "from scripts.system.site_script_base import SiteScript\n"
        "class Crawler(SiteScript):\n"
        "    def render_url(self, url, *, db=None, stage='production'):\n"
        "        return {'html': '<article>placeholder</article>'}\n"
        "    def render_capture(self, capture_kind, capture_id):\n"
        "        return '<article>placeholder</article>'\n"
        "_SCRIPT = Crawler()\n"
        "render_url = _SCRIPT.render_url\n"
        "render_capture = _SCRIPT.render_capture\n",
        encoding="utf-8",
    )

    issues = agent_draft_validation.validate_generated_code_capabilities(source)

    assert len(issues) == 2
    assert all("overrides platform-owned render_" in issue for issue in issues)
    assert all("cannot repair codec historical validation" in issue for issue in issues)
    assert all("production replay" in issue for issue in issues)
    assert all("never return fixed placeholder HTML" in issue for issue in issues)


def test_generated_code_capability_policy_allows_standard_render_exports(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(_script_source(), encoding="utf-8")

    assert agent_draft_validation.validate_generated_code_capabilities(source) == []


@pytest.mark.parametrize(
    "boundary",
    [
        "page_number * len(items) < total_count",
        "len(items) * page_number < total_count",
    ],
)
def test_generated_code_capability_policy_rejects_variable_page_length_boundary(
    tmp_path,
    boundary: str,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(f"has_next_page = {boundary}\n", encoding="utf-8")

    assert agent_draft_validation.validate_generated_code_capabilities(source) == [
        "crawler.py: generated-code capability policy: current-page length "
        "multiplied by page number is not a reliable total-count pagination "
        "boundary; use an explicit next/last-page/cursor signal or a proven "
        "fixed page size"
    ]


def test_generated_code_capability_policy_rejects_aliased_page_length_boundary(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "covered = page_number * len(items)\n"
        "available = listing.get('total', 0)\n"
        "has_next_page = covered < available\n",
        encoding="utf-8",
    )

    issues = agent_draft_validation.validate_generated_code_capabilities(source)

    assert len(issues) == 1
    assert "current-page length multiplied by page number" in issues[0]


def test_generated_code_capability_policy_rejects_boundary_driving_next_url(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "if total_count > len(items) * current_page_number:\n"
        "    record['next_url'] = next_url\n",
        encoding="utf-8",
    )

    issues = agent_draft_validation.validate_generated_code_capabilities(source)

    assert len(issues) == 1
    assert "current-page length multiplied by page number" in issues[0]


def test_generated_code_capability_policy_bounds_pagination_arithmetic_rule(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "pixel_count = width * len(rows)\n"
        "estimated_bytes = len(chunks) * chunk_size\n"
        "covered = page_size * page_number\n"
        "diagnostic_only = page_number * len(items) < total_count\n"
        "has_next_page = page_number < last_page\n",
        encoding="utf-8",
    )

    assert agent_draft_validation.validate_generated_code_capabilities(source) == []


def test_variable_page_length_boundary_rule_is_crawler_only(tmp_path) -> None:
    source = tmp_path / "router.py"
    source.write_text(
        "has_next_page = page_number * len(items) < total_count\n",
        encoding="utf-8",
    )

    assert agent_draft_validation.validate_generated_code_capabilities(source) == []


def test_generated_code_capability_policy_explains_url_query_alternative(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "from urllib.parse import urlsplit\n"
        "def query(url):\n"
        "    return urlsplit(url).query\n",
        encoding="utf-8",
    )

    assert agent_draft_validation.validate_generated_code_capabilities(source) == [
        "crawler.py: generated-code capability policy: attribute query is not "
        "allowed; for URL query text use parse_qs(urlsplit(url)[3])"
    ]


def test_generated_code_capability_policy_explains_urlparse_alternative(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "from urllib.parse import urlparse\n"
        "def path(url):\n"
        "    return urlparse(url).path\n",
        encoding="utf-8",
    )

    assert agent_draft_validation.validate_generated_code_capabilities(source) == [
        "crawler.py: generated-code capability policy: import urlparse from "
        "urllib.parse is not in the generated-code allowlist; import urlsplit instead"
    ]


def test_generated_code_capability_policy_explains_regex_group_alternative(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "import re as _re\n"
        "def capture(value):\n"
        "    match = _re.search(r'(?P<name>value)', value)\n"
        "    return match.group(1) if match else None\n",
        encoding="utf-8",
    )

    assert agent_draft_validation.validate_generated_code_capabilities(source) == [
        "crawler.py: generated-code capability policy: attribute group is not "
        "allowed; for re.Match captures use subscription instead: "
        'm[0], m[1], or m["name"]'
    ]


def test_generated_code_capability_policy_accepts_regex_match_subscriptions(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "import re as _re\n"
        "def captures(value):\n"
        "    match = _re.search(r'(?P<name>value)', value)\n"
        "    return (match[0], match[1], match['name']) if match else None\n",
        encoding="utf-8",
    )

    assert agent_draft_validation.validate_generated_code_capabilities(source) == []


def test_generated_code_capability_policy_still_rejects_path_group(
    tmp_path,
) -> None:
    source = tmp_path / "crawler.py"
    source.write_text(
        "from pathlib import Path as _Path\n"
        "def package_group():\n"
        "    return _Path(__file__).group()\n",
        encoding="utf-8",
    )

    issues = agent_draft_validation.validate_generated_code_capabilities(source)
    assert any("attribute group is not allowed" in issue for issue in issues)


def test_generated_code_capability_policy_is_scoped_by_module_role(
    tmp_path,
) -> None:
    router = tmp_path / "router.py"
    router.write_text(
        "from urllib.parse import urlsplit\n"
        "def route_url(url):\n"
        "    return '0.py' if urlsplit(url).scheme in {'http', 'https'} else ''\n",
        encoding="utf-8",
    )
    assert agent_draft_validation.validate_generated_code_capabilities(router) == []

    plans = tmp_path / "plans.py"
    plans.write_text(
        "import json\n"
        "from datetime import datetime, timezone\n"
        "from webarchiver.script_api import plan_progress\n"
        "def incremental(ctx):\n"
        "    plan_progress()\n"
        "    return json.dumps({'at': datetime.now(timezone.utc).isoformat()})\n",
        encoding="utf-8",
    )
    assert agent_draft_validation.validate_generated_code_capabilities(plans) == []

    public_api = tmp_path / "shared.py"
    public_api.write_text(
        "from webarchiver.script_api import fetch_http\n"
        "def fetch(url):\n"
        "    return fetch_http(url)\n",
        encoding="utf-8",
    )
    assert agent_draft_validation.validate_generated_code_capabilities(
        public_api,
        role="crawler",
    ) == []
    assert agent_draft_validation.validate_generated_code_capabilities(
        public_api,
        role="plans",
    ) == []
    assert any(
        "webarchiver.script_api" in issue
        for issue in agent_draft_validation.validate_generated_code_capabilities(
            public_api,
            role="router",
        )
    )

    plan_filesystem = tmp_path / "plan_filesystem.py"
    plan_filesystem.write_text(
        "from pathlib import Path\n"
        "def incremental(ctx):\n"
        "    return Path(__file__).parent\n",
        encoding="utf-8",
    )
    assert any(
        "pathlib" in issue
        for issue in agent_draft_validation.validate_generated_code_capabilities(
            plan_filesystem,
            role="plans",
        )
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "from scripts.system.baseline_script_base import SessionLocal as Safe\n",
            "import from scripts.system.baseline_script_base is not in the generated-code allowlist",
        ),
        (
            "from webarchiver import db as harmless\n",
            "internal import webarchiver is not allowed",
        ),
        ("g = open\ndef run():\n    return g('/tmp/x')\n", "name open is not allowed"),
        (
            "def run():\n    return __builtins__['open']('/tmp/x').read()\n",
            "name __builtins__ is not allowed",
        ),
        (
            "import statistics\ndef run(values):\n    return statistics.mean(values)\n",
            "import statistics is not in the generated-code allowlist",
        ),
        (
            "from webarchiver.script_api import current_runtime as helper\n",
            "import current_runtime from webarchiver.script_api is not in the generated-code allowlist",
        ),
        (
            "from pathlib import Path as P\ndef run():\n    return P('relative').stat()\n",
            "pathlib.Path is allowed only for the standard Path(__file__) package scaffold",
        ),
        (
            "from pathlib import Path as P\nQ = P\n",
            "pathlib.Path may not be aliased or passed as a value",
        ),
    ],
)
def test_generated_code_capability_policy_is_default_deny_and_alias_safe(
    tmp_path,
    source: str,
    expected: str,
) -> None:
    path = tmp_path / "generated.py"
    path.write_text(source, encoding="utf-8")

    assert any(
        expected in issue
        for issue in agent_draft_validation.validate_generated_code_capabilities(path)
    )


def test_capability_failure_blocks_router_import_during_historical_validation(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "router.py").write_text(
        "from webarchiver import db as hidden\n"
        "def route_url(url):\n    return '0.py'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        agent_draft_validation,
        "historical_html_samples_for_apex",
        lambda *_args, **_kwargs: pytest.fail(
            "historical routing must not begin after capability failure"
        ),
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

    assert raised.value.report["historical_sample_count"] == 0
    assert raised.value.report["generated_code_capability_policy"]["passed"] is False


def test_undeclared_python_file_blocks_historical_routing(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    helpers = root / "helpers"
    helpers.mkdir()
    (helpers / "secret.py").write_text("VALUE = 1\n", encoding="utf-8")
    historical_loader_called = False

    def fake_historical(*_args, **_kwargs):
        nonlocal historical_loader_called
        historical_loader_called = True
        return [
            {
                "capture_id": 1,
                "url": "https://example.com/items/1",
                "html": "<main><h1>Alpha</h1></main>",
            }
        ]

    monkeypatch.setattr(
        agent_draft_validation,
        "historical_html_samples_for_apex",
        fake_historical,
    )
    monkeypatch.setattr(
        agent_draft_validation,
        "route_samples_to_codecs",
        lambda *_args, **_kwargs: pytest.fail(
            "historical routing must not begin with undeclared Python files"
        ),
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

    assert historical_loader_called is False
    assert raised.value.report["historical_sample_count"] == 0
    assert raised.value.report["generated_code_capability_policy"]["passed"] is False


def test_validate_agent_draft_rejects_unsafe_paths_and_non_bijective_artifacts(
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "1.codec.html").write_text(_codec_source(), encoding="utf-8")
    artifacts = FinishArtifacts(
        scripts=["0.py", "0.py"],
        codecs=["1.codec.html"],
        router="../router.py",
        active_crawl={
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
        live_checks=[{"url": "https://example.com/", "page_type": "page", "crawler": "0.py", "source_capture_ids": [1], "record_types": ["page"], "required_fields": ["source_url", "title"], "min_records": 1}],
        knowledge={"no_candidate_reason": "test fixture produced no reusable cross-site lesson"},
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

    def fake_historical(
        db,
        *,
        apex_domain_id,
        storage_factory,
        limit,
        preferred_capture_ids,
    ):
        observed["historical"] = (
            db,
            apex_domain_id,
            storage_factory,
            limit,
            preferred_capture_ids,
        )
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
    assert observed["historical"] == (db, 7, storage_factory, 10, (1,))
    assert observed["round_trip"][1:] == (samples,)


def test_noncanonical_codec_reports_causal_historical_slot_repair_target(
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
    assert target["codec"] == "0.codec.html"
    assert target["kind"] == "historical_drift"
    assert target["field"] == "tail"
    assert target["drift_kind"] == "slot"
    assert target["reason"] == "slot_absent"
    assert target["samples"] == [
        {
            "index": 0,
            "capture_id": 17,
            "url": "https://example.com/items/1",
        }
    ]
    source = (root / "0.codec.html").read_text(encoding="utf-8")
    assert target["codec_sha256"] == hashlib.sha256(source.encode()).hexdigest()
    span = target["codec_span"]
    assert span["field"] == "tail"
    assert span["match_kind"] == "direct"
    [match] = span["spans"]
    raw_match = source[match["match_start"] : match["match_end"]]
    assert "tail" in raw_match


def test_long_historical_anchor_repair_target_has_verifiable_diff_metadata(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    expected = "a" * 240 + "X" + "b" * 240
    observed = "a" * 240 + "Y" + "b" * 240
    samples = [
        {
            "capture_id": 23,
            "url": "https://example.com/items/long",
            "html": "<main><h1>Long</h1></main>",
        }
    ]
    _install_historical_samples(monkeypatch, samples)
    monkeypatch.setattr(
        agent_draft_validation,
        "observe_codec_round_trip_samples",
        lambda *_args, **_kwargs: [
            {
                "index": 0,
                "capture_id": 23,
                "url": "https://example.com/items/long",
                "status": "drift",
                "passed": False,
                "round_trip_equal": False,
                "drift": [
                    {
                        "field": "*",
                        "kind": "anchor",
                        "reason": "anchor_missing",
                        "expected": expected,
                        "observed": observed,
                    }
                ],
            }
        ],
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

    target = raised.value.report["repair_targets"][0]
    assert target["expected"] != expected
    assert target["observed"] != observed
    assert target["expected_meta"] == {
        "representation": "text",
        "original_chars": len(expected),
        "original_utf8_bytes": len(expected.encode("utf-8")),
        "sha256": hashlib.sha256(expected.encode("utf-8")).hexdigest(),
        "truncated": True,
    }
    assert target["observed_meta"]["sha256"] == hashlib.sha256(
        observed.encode("utf-8")
    ).hexdigest()
    difference = target["first_difference"]
    assert difference["first_char"] == 240
    assert difference["common_suffix_chars"] == 240
    assert "X" in difference["expected_span"]["text"]
    assert "Y" in difference["observed_span"]["text"]
    assert raised.value.report["repair_target_page"] == {
        "limit": 128,
        "returned": 1,
        "total": 1,
        "omitted": 0,
        "has_more": False,
        "page_complete": True,
        "evidence_truncated": True,
    }


def test_historical_anchor_normalizes_field_and_uses_scoped_literal_span() -> None:
    source = to_codec_html(
        Template(
            parts=[
                Hole(
                    field="region_49",
                    kind="opt",
                    body=Template(
                        parts=["><img", Hole(field="script", content_kind="rich_html")]
                    ),
                )
            ]
        )
    )
    targets, page = agent_draft_validation._repair_targets(
        historical_round_trip_failures={
            "0.codec.html": [
                {
                    "index": 0,
                    "status": "drift",
                    "round_trip_equal": None,
                    "drift": [
                        {
                            "field": "region_49.",
                            "kind": "anchor",
                            "reason": "anchor_missing",
                            "expected": "><img",
                            "observed": None,
                        }
                    ],
                }
            ]
        },
        shared_markup_targets={},
        shared_markup_evidence={},
        exact_equal_relation_targets={},
        semantic_review_targets={},
        semantic_review_evidence={},
        duplicate_stored_address_targets={},
        duplicate_stored_address_counts={},
        codec_sources={"0.codec.html": source},
    )

    assert page["returned"] == 1
    [target] = targets
    assert target["field"] == "region_49"
    assert target["codec_span"]["field"] == "region_49"
    assert target["codec_span"]["match_kind"] == "literal"
    [span] = target["codec_span"]["spans"]
    assert source[span["match_start"] : span["match_end"]] == "><img"


def test_historical_slot_absent_defers_cascading_anchor_targets() -> None:
    source = _review_codec_source(
        ["<main><article>", Hole(field="Description"), "</article></main>"]
    )
    sample = {
        "index": 0,
        "capture_id": 62,
        "url": "https://example.com/items/62",
    }
    targets = _historical_repair_targets(
        [
            {
                **sample,
                "status": "drift",
                "drift": [
                    {
                        "field": "Description",
                        "kind": "slot",
                        "reason": "slot_absent",
                    },
                    {
                        "field": "*",
                        "kind": "anchor",
                        "reason": "anchor_missing",
                        "expected": "<article>",
                    },
                    {
                        "field": "*",
                        "kind": "anchor",
                        "reason": "anchor_missing",
                        "expected": "</article>",
                    },
                ],
            }
        ],
        source,
    )

    [target] = targets
    assert target["field"] == "Description"
    assert target["drift_kind"] == "slot"
    assert target["reason"] == "slot_absent"
    assert target["samples"] == [sample]
    span = target["codec_span"]
    assert span["field"] == "Description"
    assert span["match_kind"] == "direct"
    [match] = span["spans"]
    assert "Description" in source[match["match_start"] : match["match_end"]]


def test_historical_pure_anchor_failure_keeps_all_anchor_targets() -> None:
    source = _review_codec_source(
        ["<main><article>", Hole(field="Description"), "</article></main>"]
    )
    targets = _historical_repair_targets(
        [
            {
                "index": 0,
                "status": "drift",
                "drift": [
                    {
                        "field": "*",
                        "kind": "anchor",
                        "reason": "anchor_missing",
                        "expected": "<main><article>",
                    },
                    {
                        "field": "*",
                        "kind": "anchor",
                        "reason": "anchor_missing",
                        "expected": "</article></main>",
                    },
                ],
            }
        ],
        source,
    )

    assert [target["drift_kind"] for target in targets] == ["anchor", "anchor"]
    assert [target["expected"] for target in targets] == [
        "<main><article>",
        "</article></main>",
    ]
    assert all(target["codec_span"]["match_kind"] == "literal" for target in targets)


def test_root_anchor_failure_in_successful_route_dom_group_is_codec_underfit() -> None:
    samples = [
        {
            "capture_id": 71,
            "url": "https://example.com/items?page=1",
            "html": "<main><h1>First</h1></main>",
        },
        {
            "capture_id": 72,
            "url": "https://example.com/items?page=2",
            "html": "<main><h1>Second</h1></main>",
        },
    ]
    observations = [
        {
            "index": 0,
            "capture_id": 71,
            "url": samples[0]["url"],
            "status": "ok",
            "passed": True,
        },
        {
            "index": 1,
            "capture_id": 72,
            "url": samples[1]["url"],
            "status": "route_mismatch",
            "passed": False,
            "drift": [
                {
                    "field": "page",
                    "kind": "route",
                    "reason": "root_anchor_absent",
                    "expected": "<main><h1>First",
                }
            ],
        },
    ]

    failures = agent_draft_validation._diagnose_codec_underfit_literal_anchors(
        observations,
        samples,
    )
    targets = _historical_repair_targets(failures, "<main><h1>First</h1></main>")

    [target] = targets
    assert target["kind"] == "codec_underfit_literal_anchor"
    assert target["successful_capture_ids"] == [71]
    assert target["failing_capture_ids"] == [72]
    assert target["recommended_capture_ids"] == [71, 72]
    assert "router already assigned" in target["required_action"]
    assert "different URL instances" in target["required_action"]


def test_root_anchor_failure_in_another_dom_group_requires_split_codec() -> None:
    samples = [
        {
            "capture_id": 71,
            "url": "https://example.com/items?page=1",
            "html": "<main><h1>First</h1></main>",
        },
        {
            "capture_id": 72,
            "url": "https://example.com/items?page=2",
            "html": "<main><h1>Second</h1></main>",
        },
        {
            "capture_id": 81,
            "url": "https://example.com/cards?page=1",
            "html": "<main><article><p>First</p></article></main>",
        },
        {
            "capture_id": 82,
            "url": "https://example.com/cards?page=2",
            "html": "<main><article><p>Second</p></article></main>",
        },
    ]
    observations = [
        {
            "index": 0,
            "capture_id": 71,
            "url": samples[0]["url"],
            "status": "ok",
            "passed": True,
        },
        {
            "index": 1,
            "capture_id": 72,
            "url": samples[1]["url"],
            "status": "ok",
            "passed": True,
        },
        *[
            {
                "index": index,
                "capture_id": capture_id,
                "url": samples[index]["url"],
                "status": "route_mismatch",
                "passed": False,
                "drift": [
                    {
                        "field": "listing",
                        "kind": "route",
                        "reason": "root_anchor_absent",
                        "expected": "<main><h1>First",
                    }
                ],
            }
            for index, capture_id in ((2, 81), (3, 82))
        ],
    ]

    failures = agent_draft_validation._diagnose_codec_underfit_literal_anchors(
        observations,
        samples,
    )
    targets = _historical_repair_targets(
        failures,
        "<main><h1>First</h1></main>",
    )

    [target] = targets
    assert target["kind"] == "codec_route_structure_mismatch"
    assert target["successful_capture_ids"] == [71, 72]
    assert target["failing_capture_ids"] == [81, 82]
    assert target["recommended_capture_ids"] == [81, 82]
    assert "separate numbered crawler/codec pair" in target["required_action"]
    assert "do not change page_type or URL patterns" in target["required_action"]
    issue = agent_draft_validation._historical_round_trip_issue(
        "0.codec.html",
        failures,
    )
    assert "sample_indices=[2,3]" in issue
    assert "capture_ids=[81,82]" in issue


def test_root_anchor_failure_across_multiple_groups_without_any_success_requires_split() -> None:
    samples = [
        {
            "capture_id": 71,
            "url": "https://example.com/items?page=1",
            "html": "<main><h1>First</h1></main>",
        },
        {
            "capture_id": 72,
            "url": "https://example.com/items?page=2",
            "html": "<main><h1>Second</h1></main>",
        },
        {
            "capture_id": 81,
            "url": "https://example.com/cards?page=1",
            "html": "<main><article>First</article></main>",
        },
        {
            "capture_id": 82,
            "url": "https://example.com/cards?page=2",
            "html": "<main><article>Second</article></main>",
        },
    ]
    observations = [
        {
            "index": index,
            "capture_id": sample["capture_id"],
            "url": sample["url"],
            "status": "route_mismatch",
            "passed": False,
            "drift": [
                {
                    "field": "listing",
                    "kind": "route",
                    "reason": "root_anchor_absent",
                    "expected": "<main><section>",
                }
            ],
        }
        for index, sample in enumerate(samples)
    ]

    diagnosed = agent_draft_validation._diagnose_codec_underfit_literal_anchors(
        observations,
        samples,
    )

    assert {
        row["diagnosis"]["classification"]
        for row in diagnosed
    } == {"codec_route_structure_mismatch"}
    assert all(row["diagnosis"]["successful_capture_ids"] == [] for row in diagnosed)
    assert all(
        "validates none of the multiple observed structure groups"
        in row["diagnosis"]["required_action"]
        for row in diagnosed
    )
    assert {
        tuple(row["diagnosis"]["recommended_capture_ids"])
        for row in diagnosed
    } == {(71, 72), (81, 82)}


def test_root_anchor_failure_in_one_group_without_success_requires_reinduction() -> None:
    samples = [
        {
            "capture_id": 71,
            "url": "https://example.com/items?page=1",
            "html": "<main><h1>First</h1></main>",
        },
        {
            "capture_id": 72,
            "url": "https://example.com/items?page=2",
            "html": "<main><h1>Second</h1></main>",
        },
    ]
    observations = [
        {
            "index": index,
            "capture_id": sample["capture_id"],
            "url": sample["url"],
            "passed": False,
            "drift": [
                {
                    "field": "listing",
                    "kind": "route",
                    "reason": "root_anchor_absent",
                }
            ],
        }
        for index, sample in enumerate(samples)
    ]

    diagnosed = agent_draft_validation._diagnose_codec_underfit_literal_anchors(
        observations,
        samples,
    )

    assert {
        row["diagnosis"]["classification"]
        for row in diagnosed
    } == {"codec_underfit_literal_anchor"}
    assert all(
        "sole observed route/DOM structure"
        in row["diagnosis"]["required_action"]
        for row in diagnosed
    )


def test_historical_slot_targets_group_samples_across_failures() -> None:
    source = _review_codec_source(
        ["<main><article>", Hole(field="Description"), "</article></main>"]
    )
    first_sample = {
        "index": 0,
        "capture_id": 62,
        "url": "https://example.com/items/62",
    }
    second_sample = {
        "index": 1,
        "capture_id": 63,
        "url": "https://example.com/items/63",
    }
    drift = [
        {
            "field": "Description",
            "kind": "slot",
            "reason": "slot_absent",
        },
        {
            "field": "*",
            "kind": "anchor",
            "reason": "anchor_missing",
            "expected": "<article>",
        },
        {
            "field": "*",
            "kind": "anchor",
            "reason": "anchor_missing",
            "expected": "</article>",
        },
    ]
    targets = _historical_repair_targets(
        [
            {**first_sample, "status": "drift", "drift": drift},
            {**second_sample, "status": "drift", "drift": drift},
        ],
        source,
    )

    [target] = targets
    assert target["field"] == "Description"
    assert target["reason"] == "slot_absent"
    assert target["samples"] == [first_sample, second_sample]


def test_historical_round_trip_failure_keeps_bounded_reconstruction_evidence() -> None:
    difference = {
        "reason": "unmasked_reconstruction_mismatch",
        "original_page": {
            "chars": 400,
            "utf8_bytes": 400,
            "sha256": "a" * 64,
            "truncated": True,
        },
        "reconstructed_output": {
            "chars": 399,
            "utf8_bytes": 399,
            "sha256": "b" * 64,
            "truncated": True,
        },
        "first_difference": {"first_char": 120},
    }
    targets, page = agent_draft_validation._repair_targets(
        historical_round_trip_failures={
            "0.codec.html": [
                {
                    "index": 2,
                    "capture_id": 9,
                    "status": "ok",
                    "round_trip_equal": False,
                    "drift": [],
                    "round_trip_difference": difference,
                }
            ]
        },
        shared_markup_targets={},
        shared_markup_evidence={},
        exact_equal_relation_targets={},
        semantic_review_targets={},
        semantic_review_evidence={},
        duplicate_stored_address_targets={},
        duplicate_stored_address_counts={},
        codec_sources={"0.codec.html": "codec"},
    )

    [target] = targets
    assert target["kind"] == "historical_sample_failure"
    assert target["round_trip_difference"] == difference
    assert page["evidence_truncated"] is True


def test_repair_targets_return_a_deterministic_overflow_page() -> None:
    exact_targets = [
        {"source": f"left_{index}", "target": f"right_{index}"}
        for index in range(130)
    ]

    targets, page = agent_draft_validation._repair_targets(
        historical_round_trip_failures={},
        shared_markup_targets={},
        shared_markup_evidence={},
        exact_equal_relation_targets={"0.codec.html": exact_targets},
        semantic_review_targets={},
        semantic_review_evidence={},
        duplicate_stored_address_targets={},
        duplicate_stored_address_counts={},
    )

    assert len(targets) == 128
    assert targets[0]["field"] == "right_0"
    assert targets[-1]["field"] == "right_127"
    assert page == {
        "limit": 128,
        "returned": 128,
        "total": 130,
        "omitted": 2,
        "has_more": True,
        "page_complete": True,
        "evidence_truncated": False,
    }

    remaining, next_page = agent_draft_validation._repair_targets(
        historical_round_trip_failures={},
        shared_markup_targets={},
        shared_markup_evidence={},
        exact_equal_relation_targets={"0.codec.html": exact_targets[128:]},
        semantic_review_targets={},
        semantic_review_evidence={},
        duplicate_stored_address_targets={},
        duplicate_stored_address_counts={},
    )
    assert [target["field"] for target in remaining] == ["right_128", "right_129"]
    assert next_page["total"] == 2
    assert next_page["has_more"] is False


def test_repair_targets_include_exact_codec_span_and_bounded_markup_samples() -> None:
    source = "<main>\n  <title>{{{region_1}}}</title>\n</main>"
    targets, page = agent_draft_validation._repair_targets(
        historical_round_trip_failures={},
        shared_markup_targets={
            "0.codec.html": [
                {
                    "field": "region_1",
                    "common_tags": ["title"],
                    "shape_count": 1,
                    "markup_values": 2,
                }
            ]
        },
        shared_markup_evidence={
            "0.codec.html": [
                {
                    "field": "region_1",
                    "values": ["x"],
                    "markup_samples": [
                        {
                            "chars": 900,
                            "sha256": "a" * 64,
                            "truncated": True,
                            "range": [10, 210],
                            "anchor_tags": ["title"],
                            "excerpt": "x" * 900,
                        }
                    ],
                }
            ]
        },
        exact_equal_relation_targets={},
        semantic_review_targets={},
        semantic_review_evidence={},
        duplicate_stored_address_targets={},
        duplicate_stored_address_counts={},
        codec_sources={"0.codec.html": source},
    )

    assert page["returned"] == 1
    target = targets[0]
    assert target["codec_sha256"] == hashlib.sha256(source.encode()).hexdigest()
    span = target["codec_span"]
    assert span["field"] == "region_1"
    assert span["occurrence_count"] == 1
    assert span["spans"][0]["excerpt"] == source
    assert span["spans"][0]["sha256"] == hashlib.sha256(source.encode()).hexdigest()
    sample = target["evidence"]["markup_samples"][0]
    assert len(sample["excerpt"]) == 200
    assert sample["sha256"] == "a" * 64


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
    assert "each must leave a semantic name or become non-stored/opaque by finish" in issue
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

    def source(fields: list[str]) -> str:
        parts: list[str | Hole] = ["<main><h1>", Hole(field="title"), "</h1>"]
        for index, field in enumerate(fields, start=1):
            parts.extend(
                [
                    f"<section id='s{index}'>",
                    Hole(field=field, content_kind="rich_html"),
                    "</section>",
                ]
            )
        parts.append("</main>")
        return _review_codec_source(parts)

    def sample(title: str, tag: str) -> dict[str, str]:
        sections = "".join(
            f"<section id='s{index}'><{tag}>{index}</{tag}></section>"
            for index in range(1, 10)
        )
        return {"html": f"<main><h1>{title}</h1>{sections}</main>"}

    samples = [sample("Alpha", "p"), sample("Beta", "div")]
    _install_historical_samples(monkeypatch, samples)
    generic_fields = [f"region_{index}" for index in range(1, 10)]
    (root / "0.codec.html").write_text(source(generic_fields), encoding="utf-8")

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
    assert targets == tuple(f"region_{index}" for index in range(1, 9))
    repaired_fields = [f"details_{index}" for index in range(1, 9)] + ["region_9"]
    (root / "0.codec.html").write_text(source(repaired_fields), encoding="utf-8")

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


def test_validate_agent_draft_does_not_lift_tag_like_script_text(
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
        ),
        encoding="utf-8",
    )
    _install_historical_samples(
        monkeypatch,
        [
            {
                "html": '<main><script>prefix;setBody("<span>A</span>");'
                'setImage("<img src=\"/a.jpg\" />");suffix</script></main>'
            },
            {
                "html": '<main><script>prefix;setBody("<span>B</span>");'
                'setImage("<img src=\"/b.jpg\" />");suffix</script></main>'
            },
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
    assert report["shared_markup_audits"]["0.codec.html"] == {
        "candidate_count": 0,
        "markup_offsets_scanned": [],
        "must_lift_count": 0,
    }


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
                    "common_shape": [
                        {"kind": "open", "tag": "em"},
                        {"kind": "close", "tag": "em"},
                    ],
                    "common_shape_total": 2,
                    "common_shape_truncated": False,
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
                "common_shape": [
                    {"kind": "open", "tag": "aside"},
                    {"kind": "close", "tag": "aside"},
                ],
                "common_shape_total": 2,
                "common_shape_truncated": False,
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


def _detail_artifacts(
    *,
    primary_field: str,
    source_capture_ids: tuple[int, ...] = (1,),
) -> FinishArtifacts:
    return FinishArtifacts(
        scripts=["0.py"],
        codecs=["0.codec.html"],
        router="router.py",
        active_crawl={
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
        live_checks=[
            {
                "url": "https://example.com/items/1",
                "page_type": "article-detail",
                "page_role": "detail",
                "crawler": "0.py",
                "source_capture_ids": list(source_capture_ids),
                "record_types": ["article"],
                "required_fields": ["source_url", "title", primary_field],
                "primary_content_fields": [primary_field],
            }
        ],
        knowledge={"no_candidate_reason": "test fixture produced no reusable cross-site lesson"},
    )


def test_validate_agent_draft_rejects_metadata_only_detail_primary_content(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        _review_codec_source(
            [
                '<html><head><meta property="og:description" content="',
                Hole(field="body"),
                '"></head><body><main><h1>',
                Hole(field="title"),
                "</h1></main></body></html>",
            ],
            page_type="article-detail",
        ),
        encoding="utf-8",
    )
    _install_historical_samples(
        monkeypatch,
        [
            {
                "capture_id": 1,
                "url": "https://example.com/items/1",
                "html": '<html><head><meta property="og:description" content="Summary A">'
                "</head><body><main><h1>Alpha</h1></main></body></html>",
            },
            {
                "capture_id": 2,
                "url": "https://example.com/items/2",
                "html": '<html><head><meta property="og:description" content="Summary B">'
                "</head><body><main><h1>Beta</h1></main></body></html>",
            },
        ],
    )

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=_detail_artifacts(primary_field="body"),
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
            strict_live_contract=True,
        )

    assert any(
        "primary_content_fields field 'body' is present only in document metadata tags"
        in issue
        for issue in raised.value.report["live_check_contract_issues"]
    )


def test_validate_agent_draft_accepts_reader_facing_detail_primary_content(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        _review_codec_source(
            [
                "<html><body><main><h1>",
                Hole(field="title"),
                "</h1><article>",
                Hole(field="body"),
                "</article></main></body></html>",
            ],
            page_type="article-detail",
        ),
        encoding="utf-8",
    )
    _install_historical_samples(
        monkeypatch,
        [
            {
                "capture_id": 1,
                "url": "https://example.com/items/1",
                "html": "<html><body><main><h1>Alpha</h1><article>Full text A"
                "</article></main></body></html>",
            },
            {
                "capture_id": 2,
                "url": "https://example.com/items/2",
                "html": "<html><body><main><h1>Beta</h1><article>Full text B"
                "</article></main></body></html>",
            },
        ],
    )

    with Session() as db:
        report = validate_agent_draft(
            draft_root=root,
            artifacts=_detail_artifacts(primary_field="body"),
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
            strict_live_contract=True,
        )

    assert report["status"] == "ok"
    assert report["live_check_contract_issues"] == []
    assert report["primary_content_issues"] == []
    assert report["primary_content_evidence"][0]["missing_by_sample"] == []
    assert len(report["runtime_contract_checks"]) == 2
    assert all(
        row["record_view"] is True
        and row["render"] is True
        and row["status"] == "ok"
        for row in report["runtime_contract_checks"]
    )
    assert report["runtime_contract_issues"] == []


def test_validate_agent_draft_rejects_runtime_only_detail_primary_content(
    monkeypatch,
    tmp_path,
) -> None:
    """Deferring every primary field to runtime enrichment is the r104 false
    positive: historical validation proves nothing about detail content."""
    root = tmp_path / "draft"
    _write_valid_draft(root)
    runtime_codec = to_codec_html(
        Template(
            page_type="article-detail",
            url_patterns=("/items/*",),
            meta={
                "apex_hostname": "example.com",
                "record_schema": {
                    "record_type": "article",
                    "required_fields": ["source_url", "title", "body"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
                "semantic_policy": {"useful_data": ["title", "body"]},
                "runtime_enrichment": {"fields": ["body"]},
                "runtime_asserts": {
                    "body_not_empty": True,
                    "render_must_include": ["title", "body"],
                },
            },
            parts=[
                "<html><body><main><h1>",
                Hole(field="title"),
                "</h1></main></body></html>",
            ],
        )
    )
    (root / "0.codec.html").write_text(runtime_codec, encoding="utf-8")
    _install_historical_samples(
        monkeypatch,
        [
            {
                "capture_id": 1,
                "url": "https://example.com/items/1",
                "html": "<html><body><main><h1>Alpha</h1></main></body></html>",
            },
            {
                "capture_id": 2,
                "url": "https://example.com/items/2",
                "html": "<html><body><main><h1>Beta</h1></main></body></html>",
            },
        ],
    )

    with Session() as db:
        with pytest.raises(DraftValidationError) as excinfo:
            validate_agent_draft(
                draft_root=root,
                artifacts=_detail_artifacts(primary_field="body"),
                apex_hostname="example.com",
                db=db,
                apex_domain_id=7,
                storage_factory=lambda: object(),
                strict_live_contract=True,
            )

    report = excinfo.value.report
    assert any(
        "no valid structured auxiliary source-capture provenance" in issue
        for issue in excinfo.value.issues
    )
    assert report["primary_content_evidence"][0][
        "runtime_enrichment_fields_deferred_to_live"
    ] == ["body"]


def test_validate_agent_draft_defers_runtime_primary_with_api_provenance(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    _write_valid_draft(root)
    (root / "0.codec.html").write_text(
        to_codec_html(
            Template(
                page_type="article-detail",
                url_patterns=("/items/*",),
                meta={
                    "apex_hostname": "example.com",
                    "record_schema": {
                        "record_type": "article",
                        "required_fields": ["source_url", "title", "body"],
                        "optional_fields": [],
                        "key_fields": ["source_url"],
                    },
                    "semantic_policy": {"useful_data": ["title", "body"]},
                    "runtime_enrichment": {"fields": ["body"]},
                    "runtime_asserts": {
                        "body_not_empty": True,
                        "render_must_include": ["title", "body"],
                    },
                },
                parts=[
                    "<html><body><main><h1>",
                    Hole(field="title"),
                    "</h1></main></body></html>",
                ],
            )
        ),
        encoding="utf-8",
    )
    page_url = "https://example.com/items/1"
    _install_historical_samples(
        monkeypatch,
        [
            {
                "capture_id": 1,
                "url": page_url,
                "html": "<html><body><main><h1>Alpha</h1></main></body></html>",
            },
            {
                "capture_id": 3,
                "url": "https://example.com/items/2",
                "html": "<html><body><main><h1>Beta</h1></main></body></html>",
            },
        ],
    )
    page_capture = SimpleNamespace(
        id=1,
        final_url=page_url,
        status="completed",
        http_status=200,
        artifact_id=101,
        is_deleted=False,
    )
    api_capture = SimpleNamespace(
        id=2,
        final_url="https://example.com/api/items/1",
        status="completed",
        http_status=200,
        response_artifact_id=202,
        is_deleted=False,
    )
    monkeypatch.setattr(agent_draft_validation, "_session_has_bind", lambda _db: True)
    monkeypatch.setattr(
        agent_draft_validation,
        "capture_evidence_rows",
        lambda _db, *, capture_ids: [
            row
            for row in (
                (page_capture, SimpleNamespace(original_url=page_url), 7, "text/html"),
                (
                    api_capture,
                    SimpleNamespace(original_url=api_capture.final_url),
                    7,
                    "application/json",
                ),
            )
            if row[0].id in capture_ids
        ],
    )

    with Session() as db:
        report = validate_agent_draft(
            draft_root=root,
            artifacts=_detail_artifacts(
                primary_field="body",
                source_capture_ids=(1, 2),
            ),
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
            strict_live_contract=True,
        )

    assert report["status"] == "ok"
    assert report["source_capture_provenance"]["passed"] is True
    primary = report["primary_content_evidence"][0]
    assert primary["runtime_enrichment_validation"] == "deferred_to_live_gate"
    assert primary["runtime_enrichment_provenance"] == {
        "fields": ["body"],
        "auxiliary_capture_ids": [2],
        "auxiliary_capture_kinds": ["post"],
        "content_types": ["application/json"],
        "live_gate_required": True,
    }


def test_runtime_contract_projects_unlisted_codec_fields_before_assertion() -> None:
    template = prepare_codec_template(
        Template(
            page_type="article-detail",
            meta={
                "apex_hostname": "example.com",
                "record_schema": {
                    "record_type": "article",
                    "required_fields": ["source_url", "title"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
                "semantic_policy": {"useful_data": ["title"]},
                "runtime_asserts": {"body_not_empty": False},
            },
            parts=[
                "<main><h1>",
                Hole(field="title"),
                "</h1><aside>",
                Hole(field="region_71"),
                "</aside></main>",
            ],
        ),
        apex_hostname="example.com",
    )
    plan = compile_codec_html(to_codec_html(template), cache=False)
    checks, failures = agent_draft_validation._validate_runtime_contract_samples(
        "0.codec.html",
        template,
        plan,
        [
            {
                "capture_id": 1,
                "url": "https://example.com/items/1",
                "html": "<main><h1>Alpha</h1><aside>layout-a</aside></main>",
            },
            {
                "capture_id": 2,
                "url": "https://example.com/items/2",
                "html": "<main><h1>Beta</h1><aside>layout-b</aside></main>",
            },
        ],
    )

    assert failures == []
    assert all(row["record_view"] is True and row["render"] is True for row in checks)


def test_runtime_contract_renders_projected_identical_schema_root_oneof() -> None:
    template = prepare_codec_template(
        Template(
            page_type="article-detail",
            meta={
                "apex_hostname": "example.com",
                "record_schema": {
                    "record_type": "article",
                    "required_fields": ["source_url", "title", "body"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
                "semantic_policy": {"useful_data": ["title"]},
                "runtime_enrichment": {"fields": ["body"]},
                "runtime_asserts": {
                    "body_not_empty": False,
                    "render_must_include": ["title"],
                },
            },
            parts=[
                Hole(
                    field="page",
                    kind="oneof",
                    arms=[
                        (
                            "card",
                            Template(
                                parts=[
                                    '<article class="card"><h1>',
                                    Hole(field="title"),
                                    "</h1></article>",
                                ]
                            ),
                        ),
                        (
                            "feature",
                            Template(
                                parts=[
                                    '<article class="feature"><h1>',
                                    Hole(field="title"),
                                    "</h1></article>",
                                ]
                            ),
                        ),
                    ],
                )
            ],
        ),
        apex_hostname="example.com",
    )
    plan = compile_codec_html(to_codec_html(template), cache=False)

    checks, failures = agent_draft_validation._validate_runtime_contract_samples(
        "0.codec.html",
        template,
        plan,
        [
            {
                "capture_id": 1,
                "url": "https://example.com/card/1",
                "html": '<article class="card"><h1>Alpha</h1></article>',
            },
            {
                "capture_id": 2,
                "url": "https://example.com/feature/2",
                "html": '<article class="feature"><h1>Beta</h1></article>',
            },
        ],
    )

    assert failures == []
    assert len(checks) == 2
    assert all(row["record_view"] is True and row["render"] is True for row in checks)


def test_validate_agent_draft_rejects_historical_runtime_record_contract(
    monkeypatch,
    tmp_path,
) -> None:
    root = tmp_path / "draft"
    artifacts = _write_valid_draft(root)
    codec = _review_codec_source(
        ["<html><body><main><h1>", Hole(field="title"), "</h1></main></body></html>"]
    )
    template = agent_draft_validation.from_codec_html(codec)
    template.meta["runtime_asserts"] = {
        "body_not_empty": True,
        "render_must_include": ["title"],
    }
    (root / "0.codec.html").write_text(
        to_codec_html(template),
        encoding="utf-8",
    )
    _install_historical_samples(
        monkeypatch,
        [
            {
                "capture_id": 1,
                "url": "https://example.com/items/1",
                "html": "<html><body><main><h1>Alpha</h1></main></body></html>",
            }
        ],
    )

    with Session() as db, pytest.raises(DraftValidationError) as raised:
        validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname="example.com",
            db=db,
            apex_domain_id=7,
            storage_factory=lambda: object(),
            strict_live_contract=True,
        )

    assert raised.value.report["runtime_contract_issues"][0][
        "failure_kind"
    ] == "record_assert_fail"
    assert "record_view body is empty" in raised.value.report[
        "runtime_contract_issues"
    ][0]["message"]


def test_router_contract_failure_is_a_replace_entire_file_target() -> None:
    target = agent_draft_validation._router_repair_target(
        error="cannot load authored router for round-trip sample assignment",
        router_name="router.py",
        samples=[
            {"url": "https://example.com/items/001"},
            {"url": "https://example.com/items/002"},
        ],
        script_codecs={"/draft/0.py": "0.codec.html"},
    )

    assert target == {
        "kind": "router_contract",
        "file": "router.py",
        "error": "cannot load authored router for round-trip sample assignment",
        "required_export": "route_url",
        "allowed_scripts": ["0.py"],
        "sample_urls": [
            "https://example.com/items/001",
            "https://example.com/items/002",
        ],
        "required_action": (
            "replace route_url so the evidence-backed route shape maps to the "
            "only authored numbered crawler"
        ),
        "expected_routes": [
            {"url": "https://example.com/items/001", "script": "0.py"},
            {"url": "https://example.com/items/002", "script": "0.py"},
        ],
        "replace_entire_file": True,
    }


def test_multi_codec_router_target_never_assigns_every_sample_to_first_script() -> None:
    samples = [
        {
            "capture_id": 1,
            "url": "https://example.com/items?page=1",
            "html": "<main><h1>First</h1></main>",
        },
        {
            "capture_id": 2,
            "url": "https://example.com/items?page=2",
            "html": "<main><h1>Second</h1></main>",
        },
        {
            "capture_id": 3,
            "url": "https://example.com/cards?page=1",
            "html": "<main><article>First</article></main>",
        },
        {
            "capture_id": 4,
            "url": "https://example.com/cards?page=2",
            "html": "<main><article>Second</article></main>",
        },
    ]

    target = agent_draft_validation._router_repair_target(
        error="router left codec(s) without historical samples",
        router_name="router.py",
        samples=samples,
        script_codecs={
            "/draft/0.py": "0.codec.html",
            "/draft/1.py": "1.codec.html",
        },
        declared_routes=[
            {"url": samples[0]["url"], "script": "0.py"},
            {"url": samples[2]["url"], "script": "1.py"},
        ],
    )

    assert target["allowed_scripts"] == ["0.py", "1.py"]
    assert target["expected_routes"] == [
        {"url": samples[0]["url"], "script": "0.py"},
        {"url": samples[2]["url"], "script": "1.py"},
    ]
    assert {route["script"] for route in target["expected_routes"]} == {
        "0.py",
        "1.py",
    }
    assert len(target["structure_groups"]) == 2
    assert all(
        group["recommended_capture_ids"]
        for group in target["structure_groups"]
    )
    assert "do not route all groups to the first crawler" in target["required_action"]


def _overmask_template(parts: list) -> tuple:
    template = Template(
        page_type="article-detail",
        meta={
            "apex_hostname": "example.com",
            "record_schema": {
                "record_type": "article",
                "required_fields": ["source_url"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
        },
        parts=parts,
    )
    # assert_extract accepts the template directly; the audit needs no
    # governance-normalized contract, so bypass prepare_codec_template.
    return template, template


def test_overmask_audit_rejects_empty_extraction_behind_masks() -> None:
    """r104 shape: assert-depth=none over the whole page, zero stored fields."""
    from webarchiver.site_ai.template_tree.model import Hole as ModelHole

    body = Template(parts=["<main>anything</main>"])
    template, plan = _overmask_template(
        [
            "<html><body>",
            ModelHole(field="page", kind="scope", body=body, assert_depth="none"),
            "</body></html>",
        ]
    )
    issue, evidence = agent_draft_validation._overmask_audit(
        "0.codec.html",
        template,
        plan,
        [
            {
                "capture_id": 1,
                "url": "https://example.com/items/1",
                "html": "<html><body><main>Alpha content</main></body></html>",
            }
        ],
    )

    assert issue is not None
    assert "masking, not extraction" in issue or "field_key_count=0" in issue
    assert evidence["empty_record_samples"] == 1
    assert evidence["samples"][0]["extracted_field_keys"] == []


def test_overmask_audit_accepts_real_extraction() -> None:
    template, plan = _overmask_template(
        ["<main><h1>", Hole(field="title"), "</h1></main>"]
    )
    issue, evidence = agent_draft_validation._overmask_audit(
        "0.codec.html",
        template,
        plan,
        [
            {
                "capture_id": 1,
                "url": "https://example.com/items/1",
                "html": "<main><h1>Alpha</h1></main>",
            }
        ],
    )

    assert issue is None
    assert evidence["empty_record_samples"] == 0
    assert evidence["samples"][0]["extracted_field_key_count"] >= 1


def test_overmask_audit_rejects_codec_without_stored_fields() -> None:
    from webarchiver.site_ai.template_tree.model import Hole as ModelHole

    template, plan = _overmask_template(
        [
            "<main>",
            ModelHole(field="noise", volatile=True, opaque=True),
            "</main>",
        ]
    )
    issue, _evidence = agent_draft_validation._overmask_audit(
        "0.codec.html",
        template,
        plan,
        [],
    )

    assert issue is not None
    assert "no stored extractable fields" in issue
