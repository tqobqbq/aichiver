"""Runtime feedback should resolve invalid failure-category input without source reads."""
import pytest

from aichiver.authoring.testing import sandbox
from aichiver.db.enums import GetUrlErrorKind
from aichiver.packages.contracts import PackageCallFailed
from tests.helpers.preview_candidate import candidate


def test_invalid_failure_category_lists_choices_and_writes_no_receipt(tmp_path):
    root = candidate(tmp_path / 'candidate')
    with (root / 'frontend.py').open('a') as file:
        file.write('''
def record_failure(*, payload):
    from site_package_sdk import archive, FetchRequest
    archive.stage_failure(FetchRequest(url="https://example.com/item"),
                          error_kind=payload["error_kind"])
    return {"recorded": True}
''')
    with sandbox(apexes={1: 'example.com'}, candidate=root, package_id=1) as test:
        with pytest.raises(PackageCallFailed) as caught:
            test.call('frontend', 'record_failure', {'payload': {'error_kind': 'Unavailable'}})
        message = str(caught.value)
        assert 'archive.stage_failure error_kind' in message and 'Unavailable' in message
        assert all(kind.value in message for kind in GetUrlErrorKind)
        assert test.sql('SELECT failure_count FROM apex_domains WHERE id=1') == [{'failure_count': 0}]
        assert test.sql('SELECT id FROM get_captures') == []
        assert test.call('frontend', 'record_failure', {'payload': {'error_kind': 'network_error'}}) == {'recorded': True}
        assert test.sql('SELECT failure_count FROM apex_domains WHERE id=1') == [{'failure_count': 1}]
        assert len(test.sql('SELECT id FROM get_captures')) == 1
