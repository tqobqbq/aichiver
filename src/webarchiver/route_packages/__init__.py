"""Route-package primitives shared by the site_ai pipeline.

This package owns generic route-package concerns: manifest validation,
trial-schema staging, and lifecycle transition rules. Site-specific codec,
record-view, review, and generation policy stays in :mod:`webarchiver.site_ai`.
"""

from __future__ import annotations
