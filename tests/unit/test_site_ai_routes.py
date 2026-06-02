from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.routes_site_ai import (
    approve_site_ai_package,
    list_site_ai_packages,
    record_site_ai_instruction,
    render_site_ai_url,
    render_site_ai_url_html,
    site_ai_package_review,
)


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


def test_list_site_ai_packages_calls_review_service() -> None:
    db = MagicMock()
    expected = {"items": [{"id": 1}]}

    with patch("webarchiver.api.routes_site_ai.review_service.list_packages", return_value=expected) as mock_list:
        result = list_site_ai_packages(status=" candidate ", limit=5, db=db)

    assert result == expected
    mock_list.assert_called_once_with(db, status="candidate", limit=5)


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
