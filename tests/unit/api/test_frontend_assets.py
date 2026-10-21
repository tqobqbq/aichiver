from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from aichiver.api.frontend import revision_frontend_asset
from aichiver.packages.frontend.models import FrontendRelease
from aichiver.packages.frontend.storage import FrontendReleaseStorage


@pytest.mark.parametrize("method", ["HEAD", "GET"])
def test_head_and_not_modified_do_not_read_asset_bytes(tmp_path, monkeypatch, method):
    revision = "a" * 40
    storage = FrontendReleaseStorage(tmp_path)
    root = storage.release_root(7, revision)
    root.mkdir(parents=True)
    body = b"console.log('asset')"
    (root / "app.js").write_bytes(body)
    release = FrontendRelease(7, revision)
    runtime = SimpleNamespace(
        resolve_static=lambda *_args: release,
        resolve_asset=lambda current, path: storage.resolve(current.package_id, current.revision, path),
    )

    def request(method, headers=()):
        return revision_frontend_asset(
            "console", revision, "app.js",
            Request({"type": "http", "method": method, "headers": headers}),
            db=None, runtime=runtime,
        )

    original = request("GET")
    assert original.body == body

    def unexpected_read(_path):
        raise AssertionError("HEAD/304 must not read the asset body")

    monkeypatch.setattr(Path, "read_bytes", unexpected_read)
    headers = [(b"if-none-match", original.headers["etag"].encode())] if method == "GET" else []
    response = request(method, headers)
    assert response.status_code == (304 if method == "GET" else 200)
    assert response.body == b""
    if method == "HEAD":
        assert response.headers["content-length"] == str(len(body))

    (root / "app.js").unlink()
    with pytest.raises(HTTPException) as missing:
        request(method, headers)
    assert missing.value.status_code == 404
