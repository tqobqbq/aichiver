from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _authoring() -> str:
    return (ROOT / "docs/script-authoring.md").read_text(encoding="utf-8")


def test_script_authoring_doc_exists() -> None:
    assert (ROOT / "docs/script-authoring.md").is_file()


def test_script_authoring_documents_trial_and_trusted_boundaries() -> None:
    authoring = _authoring()

    for boundary in (
        "Trial package code may run real capture logic",
        "restricted PostgreSQL role",
        "Reviewed and promoted packages",
        "network egress is not restricted",
        "`ScriptContext`",
    ):
        assert boundary in authoring


def test_script_authoring_documents_route_package_and_worker_contracts() -> None:
    authoring = _authoring()

    for identifier in (
        "`manifest.json`",
        "`route_url(url)`",
        "generated-script trial evaluation",
        "worker capture boundary",
        "site_structure",
        "DOM shape",
        "auth-wall signals",
    ):
        assert identifier in authoring


def test_script_authoring_documents_post_identity_and_artifact_ownership() -> None:
    authoring = _authoring()

    for identifier in (
        "(full_domain_id, scheme_code, path, request_content_type_code)",
        "请求 body **不参与 URL 身份**",
        "post_captures.request_body_id",
        "post_captures.response_artifact_id",
        "(size_bytes, content_hash)",
    ):
        assert identifier in authoring


def test_script_authoring_keeps_render_offline() -> None:
    authoring = _authoring()

    assert "render_capture(capture_kind, capture_id)" in authoring
    assert "只依赖存储数据" in authoring
    assert "不抓取线上实时网页" in authoring
