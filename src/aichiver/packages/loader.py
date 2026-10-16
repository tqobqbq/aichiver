"""Import one package source inside its Cell and dispatch calls to its fixed entries."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from types import ModuleType

from site_package_sdk import PeriodicResult

from aichiver.packages.contract import read_frontend_registration
from aichiver.packages.contracts import Invocation, PackageContractError
from aichiver.packages.source.contracts import RuntimeSnapshot

_NAMESPACE = "_aichiver_package"


class PackageLoader:
    def __init__(self, snapshot: RuntimeSnapshot) -> None:
        self.root = snapshot.source
        spec = importlib.util.spec_from_loader(_NAMESPACE, loader=None, is_package=True)
        spec.submodule_search_locations = [str(self.root)]
        sys.modules[_NAMESPACE] = importlib.util.module_from_spec(spec)
        self.router = self._load("router")
        if not callable(getattr(self.router, "select", None)):
            raise PackageContractError("router.py must define select(url, function_name, kwargs)")

    def invoke(self, invocation: Invocation) -> object:
        if invocation.entry == "lifecycle":
            lifecycle = self._load("lifecycle")
            if invocation.function_name == "validate":
                # Validation imports every fixed entry the source contains.
                read_frontend_registration(self.root)
                for name in ("periodic", "frontend"):
                    if (self.root / f"{name}.py").exists():
                        self._load(name)
                lifecycle.prepare()
                lifecycle.trial()
            else:
                lifecycle.prepare()
            return None
        if invocation.entry == "router":
            return self.router.select(invocation.url, invocation.function_name, dict(invocation.kwargs))
        if invocation.entry == "admission":
            return self.admit(invocation.kwargs["urls"])
        result = getattr(self._load(invocation.entry), invocation.function_name)(**invocation.kwargs)
        if invocation.entry == "periodic" and result is not None and type(result) is not PeriodicResult:
            raise PackageContractError("periodic function must return None or PeriodicResult")
        return result

    def admit(self, urls: list[str]) -> list[bool]:
        """Run the package's own admission for every URL of one batch."""
        decisions = [self.router.select(url, "can_admit_url", {"url": url}) for url in urls]
        if any(type(decision) is not bool for decision in decisions):
            raise PackageContractError("can_admit_url must return exact bool")
        return decisions

    @staticmethod
    def _load(name: str) -> ModuleType:
        return importlib.import_module(f"{_NAMESPACE}.{name}")


__all__ = ["PackageLoader"]
