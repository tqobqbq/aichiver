from __future__ import annotations

import base64
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, LlmJob
from aichiver.packages.console.service import SiteAiConsoleService

FileSpec = tuple[str, int, bytes]


def test_candidate_browser_is_bound_to_the_database_commit(api) -> None:
    client, db, console = api
    router_source = b"def route(ctx, url):\n    return object()\n"
    job, commit_oid = _committed_job(
        db,
        console,
        operation="create",
        files=(
            ("router.py", 0o644, router_source),
            ("lifecycle.py", 0o644, b"def prepare(): pass\n"),
        ),
    )

    files = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/files",
        params={"candidate_commit_oid": commit_oid},
    ).json()
    content = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/files/router.py",
        params={"candidate_commit_oid": commit_oid},
    ).json()

    assert files["candidate_commit_oid"] == commit_oid
    assert [row["path"] for row in files["items"]] == [
        "lifecycle.py",
        "router.py",
    ]
    assert all(set(row) == {"executable", "path", "size"} for row in files["items"])
    assert content["candidate_commit_oid"] == commit_oid
    assert content["content"] == router_source.decode()
    assert content["encoding"] == "utf-8"
    assert content["has_more"] is False


def test_create_diff_is_commit_bound_and_fully_pageable(api) -> None:
    client, db, console = api
    binary = b"\x00\xffcandidate-binary\x00"
    job, commit_oid = _committed_job(
        db,
        console,
        operation="create",
        files=(
            ("router.py", 0o644, b"def route(ctx, url):\n    return object()\n" * 8),
            ("payload.bin", 0o644, binary),
        ),
    )

    pages: list[dict[str, object]] = []
    offset = 0
    while True:
        response = client.get(
            f"/api/site-ai/jobs/{job.id}/candidate/diff",
            params={
                "candidate_commit_oid": commit_oid,
                "offset": offset,
                "limit": 23,
            },
        )
        assert response.status_code == 200
        page = response.json()
        pages.append(page)
        if not page["has_more"]:
            break
        offset = int(page["next_offset"])

    content = "".join(str(page["content"]) for page in pages).encode()
    assert pages[0]["base_commit_oid"] is None
    assert pages[0]["candidate_commit_oid"] == commit_oid
    assert len(content) == pages[0]["total_bytes"]
    assert all(page["candidate_commit_oid"] == commit_oid for page in pages)
    assert b"--- /dev/null" in content
    assert base64.b64encode(binary) not in content
    assert f"+++ b/payload.bin (binary; size={len(binary)})\nBinary file added.\n".encode() in content

    stale = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/diff",
        params={"candidate_commit_oid": "f" * 40},
    )
    assert stale.status_code == 409


def test_diff_preserves_empty_files_modes_and_missing_final_newlines(api) -> None:
    client, db, console = api
    job, commit_oid = _committed_job(
        db,
        console,
        operation="create",
        files=(
            ("empty.txt", 0o755, b""),
            ("line\nbreak.py", 0o644, b"pass\n"),
            ("one.txt", 0o644, b"one"),
            ("two.txt", 0o644, b"two"),
        ),
    )

    response = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/diff",
        params={"candidate_commit_oid": commit_oid},
    )

    assert response.status_code == 200
    content = response.json()["content"]
    assert "--- /dev/null\n+++ b/empty.txt\n" in content
    assert "mode empty.txt: absent -> 100755\n" in content
    assert "+one\n\\ No newline at end of file\n" in content
    assert "+two\n\\ No newline at end of file\n" in content
    assert "+one--- /dev/null" not in content
    assert '+++ "b/line\\nbreak.py"\n' in content


def test_candidate_files_are_losslessly_range_pageable(api) -> None:
    client, db, console = api
    text = "π🙂candidate\n".encode()
    binary = b"\x00\xff\x01binary\x00tail"
    job, commit_oid = _committed_job(
        db,
        console,
        operation="create",
        files=(
            ("a.txt", 0o644, text),
            ("b.bin", 0o755, binary),
            ("c.txt", 0o644, b"complete\n"),
        ),
    )

    summaries: list[dict[str, object]] = []
    offset = 0
    while True:
        page = client.get(
            f"/api/site-ai/jobs/{job.id}/candidate/files",
            params={
                "candidate_commit_oid": commit_oid,
                "offset": offset,
                "limit": 1,
            },
        ).json()
        summaries.extend(page["items"])
        if not page["has_more"]:
            break
        offset = int(page["next_offset"])

    assert [(row["path"], row["executable"]) for row in summaries] == [
        ("a.txt", False),
        ("b.bin", True),
        ("c.txt", False),
    ]
    assert _read_file_pages(client, job.id, commit_oid, "a.txt") == text
    metadata = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/files/b.bin",
        params={"candidate_commit_oid": commit_oid},
    ).json()
    assert metadata == {
        "candidate_commit_oid": commit_oid, "path": "b.bin", "size": len(binary),
        "executable": True, "type": "bytes", "has_more": False, "next_offset": None,
    }


def _committed_job(
    db: Session,
    console: SiteAiConsoleService,
    *,
    operation: str,
    files: tuple[FileSpec, ...],
) -> tuple[LlmJob, str]:
    apex = db.get(ApexDomain, 1)
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation=operation,
        # PostgreSQL enforces the fresh candidate-state invariant at every
        # flush; the commit is not known until the candidate is written.
        state="generating",
        claim_epoch=1,
    )
    db.add(job)
    db.flush()
    workspace = console.layout.candidate_workspace(job.id, 1)
    workspace.mkdir(parents=True)
    for relative_path, mode, content in files:
        destination = workspace.joinpath(*Path(relative_path).parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        destination.chmod(mode)
    committed = console.exports.repository.commit_candidate(
        job_id=job.id,
        claim_epoch=1,
        base_commit=None,
    )
    job.state = "awaiting_review"
    job.candidate_commit_oid = committed
    db.commit()
    return job, committed


def _read_file_pages(
    client: TestClient,
    job_id: int,
    commit_oid: str,
    path: str,
) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        response = client.get(
            f"/api/site-ai/jobs/{job_id}/candidate/files/{path}",
            params={
                "candidate_commit_oid": commit_oid,
                "offset": offset,
                "limit": 4,
            },
        )
        assert response.status_code == 200
        page = response.json()
        chunks.append(str(page["content"]).encode())
        if not page["has_more"]:
            break
        assert page["next_offset"] > offset
        offset = page["next_offset"]
    return b"".join(chunks)
