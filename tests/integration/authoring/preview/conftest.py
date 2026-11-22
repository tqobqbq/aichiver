"""Disposable Btrfs subvolume for physical PostgreSQL snapshot tests."""
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest

from aichiver.authoring.review_snapshot import delete_snapshot


@pytest.fixture
def snapshot_source():
    parent = os.environ.get('AICHIVER_TEST_SNAPSHOT_ROOT')
    if not parent:
        pytest.skip('requires an explicitly configured disposable Btrfs test volume')
    root = Path(parent) / ('source-' + uuid4().hex)
    subprocess.run(['btrfs', 'subvolume', 'create', str(root)], check=True, capture_output=True)
    try:
        yield root
    finally:
        delete_snapshot(root)
