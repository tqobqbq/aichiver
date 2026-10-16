"""Resident processes and operation-local resources for trusted site packages.

Runtime consumers import concrete modules so importing one adapter does not
construct the rest of the production dependency graph.
"""

from __future__ import annotations

__all__: list[str] = []
