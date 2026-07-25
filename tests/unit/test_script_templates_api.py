from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import webarchiver.api.routes_script_templates as routes
from webarchiver.api.routes_script_templates import create_script_template


def test_script_template_route_exists() -> None:
    assert callable(create_script_template)


def test_script_template_route_uses_platform_transport(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    def create(db, **kwargs: object) -> dict[str, str]:
        calls.append({"db": db, **kwargs})
        return {"status": "trial"}

    monkeypatch.setattr(
        routes,
        "service",
        SimpleNamespace(create_script_template=create),
    )
    db = object()

    result = create_script_template(
        {"name": "example", "script_tables": ["example_records"]},
        db=db,
    )

    assert result == {"status": "trial"}
    assert calls == [
        {
            "db": db,
            "name": "example",
            "script_tables": ["example_records"],
        }
    ]


def test_script_template_route_rejects_legacy_transport_parameter() -> None:
    with pytest.raises(HTTPException) as exc:
        create_script_template(
            {
                "name": "example",
                "module_capture_transport": (
                    "webarchiver.capture.requests_capture.fetch_url"
                ),
            },
            db=object(),
        )

    assert exc.value.status_code == 400
    assert "module_capture_transport is unsupported" in exc.value.detail
