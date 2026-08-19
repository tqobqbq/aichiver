from __future__ import annotations

import base64

import hashlib

from fastapi.testclient import TestClient

from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, LlmJob

from aichiver.site_ai.source.candidates import CandidateScope

from aichiver.site_ai.console.service import SiteAiConsoleService

from aichiver.site_ai.package.tree import PackageTree, PackageTreeEntry


def test_candidate_browser_reads_only_the_sealed_digest(api) -> None:
    client, db, console = api
    router_source = b"def route(ctx, url):\n    return object()\n"
    apex = db.get(ApexDomain, 1)
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation="reuse",
        state="validating",
        claim_epoch=1,
    )
    db.add(job)
    db.commit()
    scope = CandidateScope(job_id=job.id, claim_epoch=1)
    console.candidates.create_workspace(
        scope,
        package_id=1,
        source=PackageTree.from_entries(
            (
                PackageTreeEntry(
                    path="router.py",
                    mode=0o100644,
                    data=router_source,
                ),
                PackageTreeEntry(
                    path="lifecycle.py",
                    mode=0o100644,
                    data=b"def prepare(ctx): pass\ndef trial(ctx): pass\n",
                ),
            )
        ),
    )
    seal = console.candidates.freeze(scope)
    job.state = "awaiting_review"
    job.candidate_digest = seal.digest
    db.commit()

    files = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/files",
        params={"candidate_digest": seal.digest},
    ).json()
    content = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/files/router.py",
        params={"candidate_digest": seal.digest},
    ).json()

    assert [row["path"] for row in files["items"]] == [
        "lifecycle.py",
        "router.py",
    ]
    assert all(
        set(row) == {"executable", "path", "sha256", "size", "type"}
        for row in files["items"]
    )
    assert files["tree_digest"] == seal.digest
    assert content["content"] == router_source.decode("utf-8")
    assert content["encoding"] == "utf-8"
    assert content["has_more"] is False


def test_create_diff_is_empty_based_digest_bound_and_fully_pageable(api) -> None:
    client, db, console = api
    binary = b"\x00\xffcandidate-binary\x00"
    job, seal = _sealed_job(
        db,
        console,
        operation="create",
        entries=(
            PackageTreeEntry(
                path="router.py",
                mode=0o100644,
                data=(b"def route(ctx, url):\n    return object()\n" * 8),
            ),
            PackageTreeEntry(path="payload.bin", mode=0o100644, data=binary),
        ),
    )

    pages: list[dict[str, object]] = []
    offset = 0
    while True:
        response = client.get(
            f"/api/site-ai/jobs/{job.id}/candidate/diff",
            params={
                "candidate_digest": seal.digest,
                "offset": offset,
                "limit": 23,
            },
        )
        assert response.status_code == 200
        page = response.json()
        pages.append(page)
        if not page["has_more"]:
            break
        offset = page["next_offset"]

    content = "".join(str(page["content"]) for page in pages).encode("utf-8")
    assert pages[0]["base_digest"] == PackageTree.from_entries(()).digest
    assert pages[0]["candidate_digest"] == seal.digest
    assert len(content) == pages[0]["total_bytes"]
    assert hashlib.sha256(content).hexdigest() == pages[0]["sha256"]
    assert all(page["sha256"] == pages[0]["sha256"] for page in pages)
    assert b"--- /dev/null" in content
    assert base64.b64encode(binary) in content

    stale = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/diff",
        params={"candidate_digest": "f" * 64},
    )
    assert stale.status_code == 409


def test_diff_preserves_empty_files_modes_and_missing_final_newlines(api) -> None:
    client, db, console = api
    job, seal = _sealed_job(
        db,
        console,
        operation="create",
        entries=(
            PackageTreeEntry(path="empty.txt", mode=0o100755, data=b""),
            PackageTreeEntry(path="line\nbreak.py", mode=0o100644, data=b"pass\n"),
            PackageTreeEntry(path="one.txt", mode=0o100644, data=b"one"),
            PackageTreeEntry(path="two.txt", mode=0o100644, data=b"two"),
        ),
    )

    response = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/diff",
        params={"candidate_digest": seal.digest},
    )

    assert response.status_code == 200
    content = response.json()["content"]
    assert "--- /dev/null\n+++ b/empty.txt\n" in content
    assert "mode empty.txt: absent -> 100755\n" in content
    assert "+one\n\\ No newline at end of file\n" in content
    assert "+two\n\\ No newline at end of file\n" in content
    assert "+one--- /dev/null" not in content
    assert '+++ "b/line\\nbreak.py"\n' in content
    assert "+++ b/line\nbreak.py\n" not in content


def test_candidate_files_are_hash_listed_and_losslessly_range_pageable(api) -> None:
    client, db, console = api
    text = "π🙂candidate\n".encode()
    binary = b"\x00\xff\x01binary\x00tail"
    entries = (
        PackageTreeEntry(path="a.txt", mode=0o100644, data=text),
        PackageTreeEntry(path="b.bin", mode=0o100755, data=binary),
        PackageTreeEntry(path="c.txt", mode=0o100644, data=b"complete\n"),
    )
    job, seal = _sealed_job(db, console, operation="create", entries=entries)

    summaries: list[dict[str, object]] = []
    offset = 0
    while True:
        page = client.get(
            f"/api/site-ai/jobs/{job.id}/candidate/files",
            params={
                "candidate_digest": seal.digest,
                "offset": offset,
                "limit": 1,
            },
        ).json()
        summaries.extend(page["items"])
        if not page["has_more"]:
            break
        offset = page["next_offset"]

    assert [(row["path"], row["type"]) for row in summaries] == [
        ("a.txt", "text"),
        ("b.bin", "bytes"),
        ("c.txt", "text"),
    ]
    assert [row["sha256"] for row in summaries] == [
        hashlib.sha256(entry.data).hexdigest() for entry in entries
    ]
    assert _read_file_pages(client, job.id, seal.digest, "a.txt") == text
    assert _read_file_pages(client, job.id, seal.digest, "b.bin") == binary


def _sealed_job(
    db: Session,
    console: SiteAiConsoleService,
    *,
    operation: str,
    entries: tuple[PackageTreeEntry, ...],
    reviewed: bool = False,
):
    apex = db.get(ApexDomain, 1)
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation=operation,
        state="validating",
        claim_epoch=1,
    )
    db.add(job)
    db.flush()
    scope = CandidateScope(job_id=job.id, claim_epoch=1)
    console.candidates.fence_claim(
        scope,
        package_id=1,
        retain_reviewed=False,
    )
    console.candidates.create_workspace(
        scope,
        package_id=1,
        source=PackageTree.from_entries(entries),
    )
    seal = console.candidates.freeze(scope)
    if reviewed:
        console.candidates.mark_reviewed(
            seal,
            claim_scope=scope,
        )
    job.state = "awaiting_review"
    job.candidate_digest = seal.digest
    db.commit()
    return job, seal


def _read_file_pages(
    client: TestClient,
    job_id: int,
    digest: str,
    path: str,
) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        response = client.get(
            f"/api/site-ai/jobs/{job_id}/candidate/files/{path}",
            params={
                "candidate_digest": digest,
                "offset": offset,
                "limit": 4,
            },
        )
        assert response.status_code == 200
        page = response.json()
        chunks.append(
            str(page["content"]).encode("utf-8")
            if page["encoding"] == "utf-8"
            else base64.b64decode(page["content"], validate=True)
        )
        if not page["has_more"]:
            break
        assert page["next_offset"] > offset
        offset = page["next_offset"]
    return b"".join(chunks)
