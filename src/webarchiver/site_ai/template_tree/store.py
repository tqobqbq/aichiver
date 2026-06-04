"""Content-addressed dedup for FIXED literals and scripts (§13).

Identical boilerplate / shared bundles across page-types are stored once, keyed
by content hash; the persisted template references the key. Stdlib blake2b keeps
the engine dependency-light (the binary-artifact store uses xxh3 separately).
"""

from __future__ import annotations

import hashlib

from webarchiver.site_ai.template_tree.model import Template

_SCRIPT = (b"<script", b"</script>")


def content_key(blob: str) -> str:
    return "cas:" + hashlib.blake2b(blob.encode("utf-8"), digest_size=16).hexdigest()


class ContentStore:
    """Intern identical blobs once; reference them by key. (In-memory; the real
    backend is the existing content-addressed artifact store.)"""

    def __init__(self) -> None:
        self._by_key: dict[str, str] = {}

    def intern(self, blob: str) -> str:
        key = content_key(blob)
        self._by_key.setdefault(key, blob)
        return key

    def get(self, key: str) -> str:
        return self._by_key[key]

    def __len__(self) -> int:
        return len(self._by_key)


def dedup_literals(template: Template, store: ContentStore, *, min_len: int = 64) -> list:
    """Return the template parts with large FIXED literals interned to ``cas:`` keys.

    Identical chrome/script literals across templates collapse to one stored blob;
    rendering resolves keys back via the store. Small literals stay inline.
    """
    refs: list = []
    for p in template.parts:
        if isinstance(p, str) and (len(p) >= min_len or p.lstrip().startswith(_SCRIPT[0].decode())):
            refs.append(store.intern(p))
        else:
            refs.append(p)
    return refs
