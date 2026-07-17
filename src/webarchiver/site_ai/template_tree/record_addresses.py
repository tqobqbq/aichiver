from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass

from webarchiver.site_ai.template_tree.model import Hole, Template

MAX_REPORTED_DUPLICATE_ADDRESSES = 5
MAX_DUPLICATE_STORED_ADDRESS_TARGETS = 64
_MAX_REPORTED_POSITIONS = 3
_MAX_ISSUE_CHARS = 300
_PLAIN_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")


@dataclass(frozen=True, slots=True)
class DuplicateStoredAddress:
    address: str
    count: int
    positions: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        positions = list(self.positions[:_MAX_REPORTED_POSITIONS])
        return {
            "address": self.address,
            "count": self.count,
            "positions": positions,
            "positions_omitted": max(0, self.count - len(positions)),
        }


class StoredAddressCollisionError(ValueError):
    def __init__(self, duplicates: tuple[DuplicateStoredAddress, ...]) -> None:
        self.duplicates = duplicates
        super().__init__(stored_address_collision_issue(duplicates))


@dataclass(frozen=True, slots=True)
class _AddressPart:
    field: str
    sequence: bool = False


@dataclass(frozen=True, slots=True)
class _StoredWrite:
    address: tuple[_AddressPart, ...]
    position: str
    guards: tuple[tuple[int, int], ...]


def duplicate_stored_record_addresses(
    template: Template,
) -> tuple[DuplicateStoredAddress, ...]:
    """Return stored addresses written by compatible, independently present holes.

    Iterator/optional/oneof containers create nested record scopes; ``scope`` holes
    are transparent, exactly as extraction is. Repeated writes in different arms of
    the same oneof are not collisions because those arms cannot appear together.
    """
    writes: list[_StoredWrite] = []
    _collect_template_writes(template, (), "root", (), writes)
    by_address: dict[tuple[_AddressPart, ...], list[_StoredWrite]] = defaultdict(list)
    for write in writes:
        by_address[write.address].append(write)

    duplicates: list[DuplicateStoredAddress] = []
    for address, occurrences in by_address.items():
        conflicting: set[int] = set()
        for left in range(len(occurrences)):
            for right in range(left + 1, len(occurrences)):
                if _guards_compatible(
                    occurrences[left].guards, occurrences[right].guards
                ):
                    conflicting.update((left, right))
        if not conflicting:
            continue
        positions = tuple(occurrences[index].position for index in sorted(conflicting))
        duplicates.append(
            DuplicateStoredAddress(
                address=_format_address(address),
                count=len(positions),
                positions=positions,
            )
        )
    return tuple(
        sorted(duplicates, key=lambda duplicate: (-duplicate.count, duplicate.address))
    )


def validate_stored_record_addresses(template: Template) -> None:
    duplicates = duplicate_stored_record_addresses(template)
    if duplicates:
        raise StoredAddressCollisionError(duplicates)


def stored_address_collision_issue(
    duplicates: tuple[DuplicateStoredAddress, ...],
) -> str:
    prefix = "stored address collision: "
    suffix = (
        ". Fix all validate_codec targets: prove equal => keep first stored and "
        "make later unique identity derives; else use unique semantic stored fields. "
        "No re-induction/literal edits."
    )
    entries: list[str] = []
    for duplicate in duplicates[:MAX_REPORTED_DUPLICATE_ADDRESSES]:
        candidate = [*entries, _compact_duplicate(duplicate)]
        omitted = len(duplicates) - len(candidate)
        detail = "; ".join(candidate)
        if omitted:
            detail += f"; +{omitted}"
        if len(prefix + detail + suffix) > _MAX_ISSUE_CHARS:
            break
        entries = candidate
    if not entries:
        entries = [_compact_duplicate(duplicates[0])]
    detail = "; ".join(entries)
    omitted = len(duplicates) - len(entries)
    if omitted:
        detail += f"; +{omitted}"
    return prefix + detail + suffix


def _collect_template_writes(
    template: Template,
    record_scope: tuple[_AddressPart, ...],
    structure_scope: str,
    guards: tuple[tuple[int, int], ...],
    writes: list[_StoredWrite],
) -> None:
    ordinal = 0
    for part in template.parts:
        if isinstance(part, str):
            continue
        position = f"{structure_scope}#{ordinal}"
        _collect_hole_writes(part, record_scope, position, guards, writes)
        ordinal += 1


def _collect_hole_writes(
    hole: Hole,
    record_scope: tuple[_AddressPart, ...],
    position: str,
    guards: tuple[tuple[int, int], ...],
    writes: list[_StoredWrite],
) -> None:
    if hole.opaque:
        return
    if hole.kind == "scope":
        if (
            hole.body is not None
            and hole.extract
            and hole.assert_depth == "deep"
        ):
            _collect_template_writes(
                hole.body, record_scope, f"{position}.body", guards, writes
            )
        return

    if hole.stored and not hole.volatile:
        if (
            hole.kind == "var"
            and hole.content_kind == "rich_html"
            and hole.embedded
            and isinstance(hole.embedded_align, dict)
        ):
            for field, source in _embedded_stored_fields(hole):
                writes.append(
                    _StoredWrite(
                        (*record_scope, _AddressPart(field)),
                        f"{position}.json[{source}]",
                        guards,
                    )
                )
        else:
            writes.append(
                _StoredWrite(
                    (*record_scope, _AddressPart(hole.field)), position, guards
                )
            )

    if hole.kind == "iter" and hole.item is not None:
        _collect_template_writes(
            hole.item,
            (*record_scope, _AddressPart(hole.field, sequence=True)),
            f"{position}.item",
            guards,
            writes,
        )
    elif hole.kind == "opt" and hole.body is not None:
        _collect_template_writes(
            hole.body,
            (*record_scope, _AddressPart(hole.field)),
            f"{position}.body",
            guards,
            writes,
        )
    elif hole.kind == "oneof":
        oneof_id = id(hole)
        child_scope = (*record_scope, _AddressPart(hole.field))
        for arm_index, (arm_name, arm) in enumerate(hole.arms or ()):
            _collect_template_writes(
                arm,
                child_scope,
                f"{position}.arm[{arm_name}]",
                (*guards, (oneof_id, arm_index)),
                writes,
            )


def _embedded_stored_fields(hole: Hole):
    align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
    path_fields = (
        align.get("path_fields")
        if isinstance(align.get("path_fields"), dict)
        else {}
    )
    string_parts = (
        align.get("string_parts")
        if isinstance(align.get("string_parts"), dict)
        else {}
    )
    for raw_path in align.get("data_paths", ()) or ():
        path = str(raw_path)
        spec = string_parts.get(path)
        if isinstance(spec, dict) and isinstance(spec.get("chunks"), list):
            for index, chunk in enumerate(spec["chunks"]):
                if isinstance(chunk, dict) and chunk.get("field"):
                    yield str(chunk["field"]), f"{path}:chunk{index}"
            continue
        yield str(path_fields.get(path) or f"{hole.field}.{path}"), path


def _guards_compatible(
    left: tuple[tuple[int, int], ...], right: tuple[tuple[int, int], ...]
) -> bool:
    left_by_oneof = dict(left)
    return all(
        left_by_oneof.get(oneof_id, arm_index) == arm_index
        for oneof_id, arm_index in right
    )


def _format_address(address: tuple[_AddressPart, ...]) -> str:
    out = "$"
    for part in address:
        if _PLAIN_KEY_RE.fullmatch(part.field):
            out += f".{part.field}"
        else:
            out += f"[{json.dumps(part.field, ensure_ascii=False)}]"
        if part.sequence:
            out += "[]"
    return out


def _compact_duplicate(duplicate: DuplicateStoredAddress) -> str:
    positions = [
        _clip(position, 18)
        for position in duplicate.positions[:_MAX_REPORTED_POSITIONS]
    ]
    omitted = duplicate.count - len(positions)
    if omitted:
        positions.append(f"+{omitted}")
    return f"{_clip(duplicate.address, 20)} x{duplicate.count}[{','.join(positions)}]"


def _clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


__all__ = [
    "DuplicateStoredAddress",
    "MAX_DUPLICATE_STORED_ADDRESS_TARGETS",
    "MAX_REPORTED_DUPLICATE_ADDRESSES",
    "StoredAddressCollisionError",
    "duplicate_stored_record_addresses",
    "stored_address_collision_issue",
    "validate_stored_record_addresses",
]
