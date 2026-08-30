from __future__ import annotations

import os

os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT_RUNTIME", "1")
os.environ.setdefault(
    "AICHIVER_APPLICATION_DEPLOYMENT_REVISION",
    "aichiver-test-deployment",
)
