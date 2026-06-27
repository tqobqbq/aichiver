from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.routes_site_ai import (
    approve_site_ai_autonomy,
    approve_site_ai_package,
    check_site_ai_autonomy_storage,
    list_site_ai_packages,
    record_site_ai_instruction,
    record_site_ai_production_review,
    render_site_ai_url,
    render_site_ai_url_html,
    request_site_ai_generation,
    run_site_ai_autonomy_once,
    rewrite_site_ai_package,
    site_ai_package_review,
    update_site_ai_global_asset,
    update_site_ai_package_asset,
)
from webarchiver.site_ai.package_runtime import SitePackageRuntimeError


def test_render_site_ai_url_calls_service_with_normalized_url() -> None:
    db = MagicMock()
    expected = {"html": "<main>ok</main>", "record_keys": ["k1"]}

    with patch("webarchiver.api.routes_site_ai.service.render_site_ai_url", return_value=expected) as mock_render:
        result = render_site_ai_url(" https://example.com/a ", db=db)

    assert result == expected
    mock_render.assert_called_once_with(db, url="https://example.com/a")


def test_render_site_ai_url_html_returns_rendered_html() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_site_ai.service.render_site_ai_url",
        return_value={"html": "<main>ok</main>", "record_keys": []},
    ):
        result = render_site_ai_url_html("https://example.com/a", db=db)

    assert result == "<main>ok</main>"


def test_site_ai_router_is_mounted() -> None:
    client = TestClient(create_app())

    with patch(
        "webarchiver.api.routes_site_ai.service.render_site_ai_url",
        return_value={"html": "<main>ok</main>", "record_keys": []},
    ) as mock_render:
        response = client.get("/api/site-ai/render", params={"url": "https://example.com/a"})

    assert response.status_code == 200
    assert response.json()["html"] == "<main>ok</main>"
    mock_render.assert_called_once()


def test_render_site_ai_url_returns_structured_failure_for_missing_url() -> None:
    client = TestClient(create_app())

    response = client.get("/api/site-ai/render", params={"url": " "})

    assert response.status_code == 400
    assert response.json()["detail"] == {
        "status": "error",
        "error_kind": "validation_error",
        "reason": "url_required",
        "next_action": "fix_request",
    }


def test_render_site_ai_url_returns_structured_failure_for_runtime_conflict() -> None:
    client = TestClient(create_app())

    with patch(
        "webarchiver.api.routes_site_ai.service.render_site_ai_url",
        side_effect=SitePackageRuntimeError("raw render failure"),
    ):
        response = client.get("/api/site-ai/render", params={"url": "https://example.com/a"})

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "status": "error",
        "error_kind": "conflict",
        "reason": "site_ai_render_failed",
        "next_action": "review_package",
    }


def test_list_site_ai_packages_calls_review_service() -> None:
    db = MagicMock()
    expected = {"items": [{"id": 1}]}

    with patch("webarchiver.api.routes_site_ai.review_service.list_packages", return_value=expected) as mock_list:
        result = list_site_ai_packages(status=" candidate ", limit=5, db=db)

    assert result == expected
    mock_list.assert_called_once_with(db, status="candidate", limit=5)


def test_request_site_ai_generation_forwards_apex_identity() -> None:
    db = MagicMock()
    expected = {"status": "staging"}

    with patch("webarchiver.api.routes_site_ai.review_service.request_generation", return_value=expected) as mock_generate:
        result = request_site_ai_generation({"apex_domain_id": "7", "apex_hostname": " Example.COM "}, db=db)

    assert result == expected
    mock_generate.assert_called_once_with(db, apex_domain_id=7, apex_hostname="Example.COM")


def test_site_ai_package_review_calls_review_service_with_optional_url() -> None:
    db = MagicMock()
    expected = {"package": {"id": 2}}

    with patch("webarchiver.api.routes_site_ai.review_service.package_review", return_value=expected) as mock_review:
        result = site_ai_package_review(2, url=" https://example.com/a ", db=db)

    assert result == expected
    mock_review.assert_called_once_with(db, package_id=2, url="https://example.com/a")


def test_approve_site_ai_package_forwards_review_note() -> None:
    db = MagicMock()
    expected = {"package": {"status": "approved"}}

    with patch("webarchiver.api.routes_site_ai.review_service.approve_package", return_value=expected) as mock_approve:
        result = approve_site_ai_package(3, payload={"review_note": " ok "}, db=db)

    assert result == expected
    mock_approve.assert_called_once_with(db, package_id=3, review_note="ok")


def test_record_site_ai_instruction_forwards_reviewer_and_instruction() -> None:
    db = MagicMock()
    expected = {"package": {"status": "frozen"}}

    with patch("webarchiver.api.routes_site_ai.review_service.record_instruction", return_value=expected) as mock_instruction:
        result = record_site_ai_instruction(
            4,
            payload={"instruction": "rewrite body selector", "reviewer": "human"},
            db=db,
        )

    assert result == expected
    mock_instruction.assert_called_once_with(
        db,
        package_id=4,
        instruction="rewrite body selector",
        reviewer="human",
    )


def test_rewrite_site_ai_package_forwards_instruction() -> None:
    db = MagicMock()
    expected = {"status": "staging"}

    with patch("webarchiver.api.routes_site_ai.review_service.rewrite_package", return_value=expected) as mock_rewrite:
        result = rewrite_site_ai_package(4, payload={"instruction": "fix body"}, db=db)

    assert result == expected
    mock_rewrite.assert_called_once_with(db, package_id=4, instruction="fix body")


def test_update_site_ai_assets_forward_scope_and_content() -> None:
    db = MagicMock()
    expected = {"path": "x"}

    with patch("webarchiver.api.routes_site_ai.review_service.update_asset", return_value=expected) as mock_asset:
        assert update_site_ai_package_asset(4, "local_notes", {"content": " note "}, db=db) == expected
        assert update_site_ai_global_asset("global_prompt", {"content": "prompt"}, db=db) == expected

    assert mock_asset.call_args_list[0].kwargs == {
        "package_id": 4,
        "key": "local_notes",
        "content": " note ",
        "scope": "package",
    }
    assert mock_asset.call_args_list[1].kwargs == {
        "package_id": None,
        "key": "global_prompt",
        "content": "prompt",
        "scope": "global",
    }


def test_record_site_ai_production_review_forwards_decision() -> None:
    db = MagicMock()
    expected = {"package": {"status": "approved"}}

    with patch("webarchiver.api.routes_site_ai.review_service.record_production_review", return_value=expected) as mock_review:
        result = record_site_ai_production_review(
            9,
            payload={"decision": "continue", "reviewer": "llm", "note": "ok"},
            db=db,
        )

    assert result == expected
    mock_review.assert_called_once_with(db, package_id=9, decision="continue", reviewer="llm", note="ok")


def test_approve_site_ai_autonomy_forwards_review_note() -> None:
    db = MagicMock()
    expected = {"package": {"status": "autonomous"}}

    with patch("webarchiver.api.routes_site_ai.review_service.approve_autonomy", return_value=expected) as mock_autonomy:
        result = approve_site_ai_autonomy(9, payload={"review_note": "ok"}, db=db)

    assert result == expected
    mock_autonomy.assert_called_once_with(db, package_id=9, review_note="ok")


def test_check_site_ai_autonomy_storage_forwards_package_id() -> None:
    db = MagicMock()
    expected = {"action": "continue"}

    with patch("webarchiver.api.routes_site_ai.review_service.check_autonomy_storage", return_value=expected) as mock_check:
        result = check_site_ai_autonomy_storage(9, db=db)

    assert result == expected
    mock_check.assert_called_once_with(db, package_id=9)


def test_run_site_ai_autonomy_once_forwards_package_id() -> None:
    db = MagicMock()
    expected = {"status": "ran"}
    with patch("webarchiver.api.routes_site_ai.review_service.run_autonomy_once", return_value=expected) as mock_run:
        result = run_site_ai_autonomy_once(9, db=db)

    assert result == expected
    mock_run.assert_called_once_with(db, package_id=9)
