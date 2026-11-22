"""Real COW/recovery/isolation checks on a small disposable Btrfs subvolume."""
from pathlib import Path
import subprocess
import os
import json

import pytest
from sqlalchemy import create_engine, text

from aichiver.authoring.review_snapshot import cleanup_empty_quotas, snapshot_usage, writable_snapshot
from aichiver.authoring.testing import sandbox
from tests.helpers.preview_candidate import candidate


def test_atomic_snapshot_recovers_commits_and_isolates_sql_and_files(tmp_path, snapshot_source):
    root = candidate(tmp_path / 'candidate')
    with sandbox(candidate=root, package_id=1, apexes={1: 'example.com'}, data_root=snapshot_source) as source:
        source.sql('CREATE TABLE related(id integer PRIMARY KEY, title text)')
        source.sql("INSERT INTO related VALUES (1,'before')")
        source.sql('INSERT INTO sample_state VALUES (1,1,0,NULL)')
        source.sql('CREATE INDEX related_title ON related(title)')
        payload = Path(source.settings.local_artifact_root) / 'cow-test.bin'
        payload.write_bytes(b'a' * (8 * 1024**2))
        source_pid = (snapshot_source / 'postgres' / 'postmaster.pid').read_text().splitlines()[0]
        settings = source.settings.model_copy(update={'site_ai_snapshot_root': str(snapshot_source)})
        with writable_snapshot(settings) as (branch, url, info):
            group = '0/' + subprocess.check_output(['btrfs', 'inspect-internal', 'rootid', str(branch)], text=True).strip()
            engine = create_engine(url)
            try:
                with engine.begin() as db:
                    assert db.execute(text('SELECT title FROM related JOIN sample_state USING(id)')).scalar_one() == 'before'
                    db.execute(text("UPDATE related SET title='preview' WHERE id=1"))
                    db.execute(text('CREATE TABLE preview_only(value integer)'))
                source.sql("INSERT INTO related VALUES (2,'later')")
                with writable_snapshot(settings) as (_second, second_url, _info):
                    other = create_engine(second_url)
                    try:
                        with other.connect() as db:
                            assert db.execute(text('SELECT title FROM related ORDER BY id')).scalars().all() == ['before', 'later']
                    finally:
                        other.dispose()
                with engine.connect() as db:
                    assert db.execute(text('SELECT title FROM related ORDER BY id')).scalars().all() == ['preview']
                with (branch / 'artifacts' / payload.name).open('r+b') as f:
                    f.write(b'branch')
                assert payload.read_bytes()[:6] == b'aaaaaa'
                with payload.open('r+b') as f:
                    f.seek(64)
                    f.write(b'source')
                assert (branch / 'artifacts' / payload.name).read_bytes()[64:70] == b'aaaaaa'
                subprocess.run(['btrfs', 'filesystem', 'sync', str(branch)], check=True, capture_output=True)
                usage = snapshot_usage(branch)
                assert usage['exclusive_bytes'] < usage['referenced_bytes'] / 2
                assert info['backend'] == 'btrfs'
                assert source.sql("SELECT to_regclass('preview_only') AS table_name") == [{'table_name': None}]
                assert source.sql('SELECT title FROM related ORDER BY id') == [{'title': 'before'}, {'title': 'later'}]
                assert (snapshot_source / 'postgres' / 'postmaster.pid').read_text().splitlines()[0] == source_pid
            finally:
                engine.dispose()
        assert not branch.exists()
        subprocess.run(['btrfs', 'subvolume', 'sync', str(snapshot_source.parent), group.split('/')[1]], check=True, capture_output=True)
        subprocess.run(['btrfs', 'filesystem', 'sync', str(snapshot_source)], check=True, capture_output=True)
        cleanup_empty_quotas(snapshot_source)
        quotas = json.loads(subprocess.check_output(['btrfs', '--format', 'json', 'qgroup', 'show', '--raw', str(snapshot_source)], text=True))['qgroup-show']
        assert group not in {row['qgroupid'] for row in quotas}
        assert source.sql('SELECT count(*) AS n FROM related') == [{'n': 2}]


def test_snapshot_starts_with_restrictive_service_umask(tmp_path, snapshot_source):
    root = candidate(tmp_path / 'candidate')
    with sandbox(candidate=root, package_id=1, apexes={1: 'example.com'}, data_root=snapshot_source) as source:
        settings = source.settings.model_copy(update={'site_ai_snapshot_root': str(snapshot_source)})
        previous = os.umask(0o077)
        try:
            with writable_snapshot(settings) as (_branch, url, _info):
                engine = create_engine(url)
                try:
                    with engine.connect() as db:
                        assert db.execute(text('SELECT 1')).scalar_one() == 1
                finally:
                    engine.dispose()
        finally:
            os.umask(previous)


def test_failed_snapshot_does_not_fall_back_to_copy_or_delete_existing_data(tmp_path, snapshot_source):
    root = candidate(tmp_path / 'candidate')
    with sandbox(candidate=root, package_id=1, apexes={1: 'example.com'}, data_root=snapshot_source) as source:
        with pytest.raises(RuntimeError, match='full copies are disabled'):
            with writable_snapshot(source.settings.model_copy(update={'site_ai_snapshot_root': ''})):
                pytest.fail('unconfigured snapshots must not run')
        settings = source.settings.model_copy(update={'site_ai_snapshot_root': str(snapshot_source)})
        with pytest.raises(FileExistsError):
            with writable_snapshot(settings, destination=snapshot_source):
                pytest.fail('must not replace the live subvolume')
        assert source.sql('SELECT 1 AS alive') == [{'alive': 1}]
        with pytest.raises(ValueError, match='deliberate failure'):
            with writable_snapshot(settings) as (branch, _url, _info):
                raise ValueError('deliberate failure')
        assert not branch.exists()
