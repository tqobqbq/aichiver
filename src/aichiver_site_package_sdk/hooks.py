from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import TypeAlias

from ._validation import require_stable_name
from .results import ProcessUrlResult
from .state import UrlProcessState

ProcessHook: TypeAlias = Callable[[object, object, UrlProcessState], object]


class HookContractError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class HookEntry:
    id: str
    hook: ProcessHook

    def __post_init__(self) -> None:
        require_stable_name(self.id, label="hook id")
        if not callable(self.hook):
            raise TypeError("hook must be callable")


class HookChain:
    def __init__(
        self,
        entries: Iterable[tuple[str, ProcessHook] | HookEntry] = (),
    ) -> None:
        self._entries: list[HookEntry] = []
        self._frozen = False
        for raw_entry in entries:
            entry = (
                raw_entry
                if isinstance(raw_entry, HookEntry)
                else HookEntry(raw_entry[0], raw_entry[1])
            )
            if self._index(entry.id) is not None:
                raise ValueError(f"duplicate hook id: {entry.id}")
            self._entries.append(entry)

    @property
    def frozen(self) -> bool:
        return self._frozen

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(entry.id for entry in self._entries)

    def freeze(self) -> None:
        self._frozen = True

    def insert_before(
        self,
        existing_id: str,
        hook_id: str,
        hook: ProcessHook,
    ) -> None:
        self._insert(existing_id, HookEntry(hook_id, hook), after=False)

    def insert_after(
        self,
        existing_id: str,
        hook_id: str,
        hook: ProcessHook,
    ) -> None:
        self._insert(existing_id, HookEntry(hook_id, hook), after=True)

    def replace(
        self,
        existing_id: str,
        hook_id: str,
        hook: ProcessHook,
    ) -> None:
        self._ensure_mutable()
        index = self._required_index(existing_id)
        if hook_id != existing_id and self._index(hook_id) is not None:
            raise ValueError(f"duplicate hook id: {hook_id}")
        self._entries[index] = HookEntry(hook_id, hook)

    def remove(self, hook_id: str) -> None:
        self._ensure_mutable()
        self._entries.pop(self._required_index(hook_id))

    def __iter__(self) -> Iterator[HookEntry]:
        self.freeze()
        return iter(tuple(self._entries))

    def __len__(self) -> int:
        return len(self._entries)

    def _insert(self, existing_id: str, entry: HookEntry, *, after: bool) -> None:
        self._ensure_mutable()
        if self._index(entry.id) is not None:
            raise ValueError(f"duplicate hook id: {entry.id}")
        index = self._required_index(existing_id) + int(after)
        self._entries.insert(index, entry)

    def _ensure_mutable(self) -> None:
        if self._frozen:
            raise HookContractError("hook chain is frozen")

    def _required_index(self, hook_id: str) -> int:
        require_stable_name(hook_id, label="hook id")
        index = self._index(hook_id)
        if index is None:
            raise KeyError(hook_id)
        return index

    def _index(self, hook_id: str) -> int | None:
        return next(
            (index for index, entry in enumerate(self._entries) if entry.id == hook_id),
            None,
        )


def run_process_hooks(
    script: object,
    ctx: object,
    state: UrlProcessState,
    hooks: HookChain,
) -> ProcessUrlResult | None:
    if type(state) is not UrlProcessState:
        raise TypeError("hook state must be UrlProcessState")
    if not isinstance(hooks, HookChain):
        raise TypeError("hooks must be HookChain")
    identity = state.request
    current = state
    for entry in hooks:
        returned = entry.hook(script, ctx, current)
        if type(returned) is UrlProcessState:
            if returned.request != identity:
                raise HookContractError(
                    f"hook {entry.id!r} changed process operation identity"
                )
            current = returned
            continue
        if type(returned) is ProcessUrlResult and returned.outcome in {
            "skipped",
            "deferred",
        }:
            return returned
        raise HookContractError(
            f"hook {entry.id!r} returned an invalid value: "
            f"{type(returned).__name__}"
        )
    return None


__all__ = [
    "HookChain",
    "HookContractError",
    "HookEntry",
    "ProcessHook",
    "run_process_hooks",
]
