from __future__ import annotations

from pathlib import Path
from typing import Literal

from aichiver.site_ai.package.tree import PackageTree

TemplateName = Literal["minimal", "standard", "full"]
TEMPLATE_NAMES: tuple[TemplateName, ...] = ("minimal", "standard", "full")
_TEMPLATE_ROOT = (
    Path(__file__).resolve().parents[5] / "scripts" / "site_packages" / "_templates"
)


def template_root(name: TemplateName | str) -> Path:
    if type(name) is not str or name not in TEMPLATE_NAMES:
        raise ValueError(f"unknown Site-AI package template: {name!r}")
    root = (_TEMPLATE_ROOT / name).resolve(strict=True)
    if root.parent != _TEMPLATE_ROOT.resolve(strict=True) or not root.is_dir():
        raise RuntimeError("Site-AI package template root is invalid")
    return root


def load_template(name: TemplateName | str) -> PackageTree:
    return PackageTree.capture(template_root(name))


__all__ = ["TEMPLATE_NAMES", "TemplateName", "load_template", "template_root"]
