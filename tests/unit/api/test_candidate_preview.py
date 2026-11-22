from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.api.packages.dependencies import console_service
from aichiver.authoring.state import WorkflowConflict
from aichiver.config import Settings


@pytest.fixture
def preview_client(tmp_path):
    commit = 'a' * 40
    source = tmp_path / 'candidate'
    source.mkdir()
    (source / 'frontend.json').write_text('{"name":"sample","static_root":"web"}')
    row = SimpleNamespace(state='awaiting_review', claim_epoch=3, target_package_id=9,
                          apex_domain_id=None, apex_bindings=[], candidate_commit_oid=commit)
    def require(_db, _job, expected):
        if expected != row.candidate_commit_oid:
            raise WorkflowConflict('candidate changed')
        return row
    service = SimpleNamespace(_require_candidate=require, _candidate_source=lambda *_: source)
    manager = Mock()
    manager.status.return_value = {'state': 'not_started', 'candidate_commit_oid': commit}
    manager.start.return_value = {'state': 'starting', 'candidate_commit_oid': commit}
    app = create_app(settings=Settings(_env_file=None, enforce_write_origin=False))
    app.state.resources = SimpleNamespace(candidate_previews=manager)
    app.dependency_overrides[console_service] = lambda: service
    app.dependency_overrides[db_session] = lambda: Mock()
    return TestClient(app), manager, row, commit


def test_preview_requires_the_current_pending_review_and_epoch(preview_client):
    client, manager, row, commit = preview_client
    path = '/api/site-ai/jobs/7/candidate/preview'
    assert client.get(path, params={'candidate_commit_oid': commit}).json()['frontend_name'] == 'sample'
    for candidate, epoch in [('b' * 40, 3), (commit, 2)]:
        assert client.post(path, json={'candidate_commit_oid': candidate, 'expected_review_epoch': epoch}).status_code == 409
    manager.start.assert_not_called()
    response = client.post(path, json={'candidate_commit_oid': commit, 'expected_review_epoch': 3})
    assert response.status_code == 202
    assert manager.start.call_args.kwargs['package_id'] == 9
    row.state = 'publishing'
    assert client.get(path, params={'candidate_commit_oid': commit}).status_code == 409
    assert client.get(f'{path}/{commit}/').status_code == 409
    manager.upstream.assert_not_called()


def test_opaque_preview_origin_can_only_reach_candidate_payloads(preview_client):
    client, manager, row, commit = preview_client
    path = '/api/site-ai/jobs/7/candidate/preview'
    for method, url in [('GET', '/health'), ('POST', path), ('DELETE', path)]:
        assert client.request(method, url, headers={'Origin': 'null'}).status_code == 403
    response = client.options(f'{path}/{commit}/_action', headers={'Origin': 'null'})
    assert response.status_code == 200
    assert response.headers['access-control-allow-origin'] == '*'
    manager.start.assert_not_called()
