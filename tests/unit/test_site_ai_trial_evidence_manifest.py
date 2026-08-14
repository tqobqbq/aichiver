from __future__ import annotations

from copy import deepcopy

import pytest

from webarchiver.site_ai.trial_evidence_manifest import (
    FieldLocator,
    TRIAL_EVIDENCE_MANIFEST_MAX_ITEMS,
    TrialEvidenceManifestError,
    parse_trial_evidence_manifest,
)


def _item(entry: int = 0) -> dict[str, object]:
    return {
        "entry": entry,
        "rows": {
            "i": {"table": "site_items", "key": {"id": entry + 11}},
            "o": {"table": "site_owners", "key": {"id": entry + 21}},
            "m": {"table": "site_media", "key": {"id": entry + 31}},
        },
        "source": ["i", "source_id"],
        "owner": ["o", "source_id"],
        "observed": ["i", "fetched_at"],
        "text": [["i", "title"], ["i", "body"]],
        "media": [
            {
                "row": "m",
                "url": ["m", "source_url"],
                "artifact": ["m", "artifact_id"],
                "capture": {"kind": "get", "id": ["m", "capture_id"]},
                "observed": ["m", "fetched_at"],
            }
        ],
        "links": [
            [["i", "owner_id"], ["o", "id"]],
            [["m", "item_id"], ["i", "id"]],
        ],
        "plan": ["i", "plan_id"],
    }


def _manifest(*items: dict[str, object]) -> dict[str, object]:
    return {"v": 1, "items": list(items) or [_item()]}


def test_parses_locator_only_manifest_and_freezes_it() -> None:
    manifest = parse_trial_evidence_manifest(
        _manifest(_item(0), _item(1)), entry_count=2
    )

    assert manifest.version == 1
    assert tuple(item.entry for item in manifest.items) == (0, 1)
    assert manifest.items[0].row("i").table == "site_items"
    assert manifest.items[0].row("i").key == (("id", 11),)
    assert manifest.items[0].source == FieldLocator("i", "source_id")
    assert manifest.items[0].media[0].capture.kind == "get"
    with pytest.raises((AttributeError, TypeError)):
        manifest.items += ()  # type: ignore[misc]


def test_allows_optional_owner_plan_and_empty_content_roles() -> None:
    item = _item()
    item["owner"] = None
    item["plan"] = None
    item["text"] = []
    item["rows"] = {
        "i": item["rows"]["i"],  # type: ignore[index]
        "m": item["rows"]["m"],  # type: ignore[index]
    }
    item["links"] = [[["m", "item_id"], ["i", "id"]]]

    parsed = parse_trial_evidence_manifest(_manifest(item), entry_count=1)

    assert parsed.items[0].owner is None
    assert parsed.items[0].plan is None
    assert parsed.items[0].text == ()


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda value: value.update(extra=True), "manifest fields"),
        (lambda value: value.update(v=True), "version"),
        (lambda value: value.update(items=[]), "item count"),
        (
            lambda value: value["items"][0].update(assertions={"ok": True}),
            "item fields",
        ),
        (
            lambda value: value["items"][0]["rows"]["i"].update(
                table="public.site_items"
            ),
            "table",
        ),
        (
            lambda value: value["items"][0]["rows"]["i"].update(
                table="site_items WHERE true; --"
            ),
            "table",
        ),
        (
            lambda value: value["items"][0]["rows"]["i"].update(key={"id": True}),
            "key value",
        ),
        (
            lambda value: value["items"][0].update(source=["missing", "source_id"]),
            "alias",
        ),
        (
            lambda value: value["items"][0].update(source=["i", "SourceID"]),
            "column",
        ),
        (
            lambda value: value["items"][0]["media"][0]["capture"].update(
                kind="browser"
            ),
            "capture kind",
        ),
        (
            lambda value: value["items"][0].update(links=[[["i", "owner_id"]]]),
            "two fields",
        ),
    ],
)
def test_rejects_non_locator_or_ambiguous_shapes(mutate, message: str) -> None:
    value = _manifest()
    mutate(value)

    with pytest.raises(TrialEvidenceManifestError, match=message):
        parse_trial_evidence_manifest(value, entry_count=1)


def test_requires_exact_coverage_of_supplied_entries() -> None:
    with pytest.raises(TrialEvidenceManifestError, match="cover every"):
        parse_trial_evidence_manifest(_manifest(_item(0)), entry_count=2)

    with pytest.raises(TrialEvidenceManifestError, match="out of range"):
        parse_trial_evidence_manifest(_manifest(_item(1)), entry_count=1)


def test_rejects_unused_rows_and_duplicate_semantic_edges() -> None:
    unused = _manifest()
    unused["items"][0]["rows"]["unused"] = {  # type: ignore[index]
        "table": "unused_rows",
        "key": {"id": 1},
    }
    with pytest.raises(TrialEvidenceManifestError, match="semantic role"):
        parse_trial_evidence_manifest(unused, entry_count=1)

    duplicate = _manifest()
    duplicate["items"][0]["links"].append(  # type: ignore[index]
        deepcopy(duplicate["items"][0]["links"][0])  # type: ignore[index]
    )
    with pytest.raises(TrialEvidenceManifestError, match="must be unique"):
        parse_trial_evidence_manifest(duplicate, entry_count=1)


def test_rejects_duplicate_items_rows_and_media() -> None:
    duplicate_items = _manifest(_item(), deepcopy(_item()))
    with pytest.raises(TrialEvidenceManifestError, match="items must be unique"):
        parse_trial_evidence_manifest(duplicate_items, entry_count=1)

    duplicate_rows = _manifest()
    duplicate_rows["items"][0]["rows"]["duplicate_i"] = deepcopy(  # type: ignore[index]
        duplicate_rows["items"][0]["rows"]["i"]  # type: ignore[index]
    )
    duplicate_rows["items"][0]["text"].append(  # type: ignore[index]
        ["duplicate_i", "body"]
    )
    with pytest.raises(TrialEvidenceManifestError, match="row locators"):
        parse_trial_evidence_manifest(duplicate_rows, entry_count=1)

    duplicate_media = _manifest()
    duplicate_media["items"][0]["media"].append(  # type: ignore[index]
        deepcopy(duplicate_media["items"][0]["media"][0])  # type: ignore[index]
    )
    with pytest.raises(TrialEvidenceManifestError, match="media locators"):
        parse_trial_evidence_manifest(duplicate_media, entry_count=1)


def test_bounds_entry_count_and_manifest_size() -> None:
    with pytest.raises(TrialEvidenceManifestError, match="entry count"):
        parse_trial_evidence_manifest(
            _manifest(), entry_count=TRIAL_EVIDENCE_MANIFEST_MAX_ITEMS + 1
        )

    oversized = _manifest()
    oversized["items"][0]["rows"]["i"]["key"] = {  # type: ignore[index]
        "id": "x" * (33 * 1024)
    }
    with pytest.raises(TrialEvidenceManifestError, match="too large"):
        parse_trial_evidence_manifest(oversized, entry_count=1)
