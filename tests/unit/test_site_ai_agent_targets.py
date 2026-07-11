from __future__ import annotations

from types import SimpleNamespace

import pytest

from webarchiver.site_ai.agent_lease import FolderRequest
from webarchiver.site_ai.agent_supervisor import TargetValidationError
from webarchiver.site_ai.agent_targets import build_db_target_validator


class _FakeQuery:
    def __init__(self, result: object) -> None:
        self._result = result

    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def one_or_none(self) -> object:
        return self._result

    def first(self) -> object:
        return self._result


class _FakeDb:
    def __init__(self, *, apex=None, script=None, package=None) -> None:
        self._by_model = {"ApexDomain": apex, "CrawlerScript": script, "SiteAiPackage": package}

    def query(self, model) -> _FakeQuery:
        return _FakeQuery(self._by_model.get(model.__name__))


def _validator(db, tmp_path, *, apex_domain_id=7, locked=frozenset()):
    return build_db_target_validator(db, apex_domain_id=apex_domain_id, script_root=tmp_path, locked_folder_keys=locked)


def test_new_package_is_grantable_without_a_stable_target_yet(tmp_path) -> None:
    validate = _validator(_FakeDb(), tmp_path)
    target = validate(FolderRequest(choice="new", new_folder_name="example_com_article"))
    assert target.folder_key == "new"
    assert target.source_dir is None
    assert target.target_script_id is None


def test_existing_zero_script_is_a_real_package_target(tmp_path) -> None:
    source = tmp_path / "site_packages" / "0"
    source.mkdir(parents=True)
    db = _FakeDb(apex=SimpleNamespace(id=7, route_script_id=0), script=SimpleNamespace(id=0))

    target = _validator(db, tmp_path)(FolderRequest(choice="existing", script_id=0))

    assert target.folder_key == "script-0"
    assert target.source_dir == source
    assert target.target_script_id == 0


def test_existing_script_owned_via_route_script(tmp_path) -> None:
    source = tmp_path / "site_packages" / "5"
    source.mkdir(parents=True)
    db = _FakeDb(apex=SimpleNamespace(id=7, route_script_id=5), script=SimpleNamespace(id=5))
    target = _validator(db, tmp_path)(FolderRequest(choice="existing", script_id=5))
    assert target.folder_key == "script-5"
    assert target.source_dir == source
    assert target.target_script_id == 5


def test_existing_script_owned_via_package_link(tmp_path) -> None:
    db = _FakeDb(
        apex=SimpleNamespace(id=7, route_script_id=0),
        script=SimpleNamespace(id=9),
        package=SimpleNamespace(id=1, apex_domain_id=7, script_id=9),
    )
    target = _validator(db, tmp_path)(FolderRequest(choice="existing", script_id=9))
    assert target.folder_key == "script-9"
    assert target.source_dir is None
    assert target.target_script_id == 9


def test_package_target_keeps_its_script_identity(tmp_path) -> None:
    package_dir = tmp_path / "review" / "1"
    package_dir.mkdir(parents=True)
    db = _FakeDb(package=SimpleNamespace(id=1, apex_domain_id=7, script_id=0, package_path=str(package_dir)))

    target = _validator(db, tmp_path)(FolderRequest(choice="package", package_id=1))

    assert target.folder_key == "script-0"
    assert target.source_dir == package_dir
    assert target.target_script_id == 0


def test_package_target_without_script_identity_is_refused(tmp_path) -> None:
    db = _FakeDb(package=SimpleNamespace(id=1, apex_domain_id=7, script_id=None, package_path="/tmp/review/1"))
    with pytest.raises(TargetValidationError, match="has no script_id"):
        _validator(db, tmp_path)(FolderRequest(choice="package", package_id=1))


def test_package_target_not_owned_by_apex_is_refused(tmp_path) -> None:
    db = _FakeDb(package=SimpleNamespace(id=1, apex_domain_id=8, script_id=4, package_path="/tmp/review/1"))
    with pytest.raises(TargetValidationError, match="not owned by apex"):
        _validator(db, tmp_path)(FolderRequest(choice="package", package_id=1))


def test_apex_target_uses_apex_route_script_id_including_zero(tmp_path) -> None:
    source = tmp_path / "site_packages" / "0"
    source.mkdir(parents=True)
    db = _FakeDb(apex=SimpleNamespace(id=7, route_script_id="0"))

    target = _validator(db, tmp_path)(FolderRequest(choice="apex", apex_domain_id=7))

    assert target.folder_key == "script-0"
    assert target.source_dir == source
    assert target.target_script_id == 0


def test_apex_target_must_match_current_apex(tmp_path) -> None:
    db = _FakeDb(apex=SimpleNamespace(id=7, route_script_id=0))
    with pytest.raises(TargetValidationError, match="does not match"):
        _validator(db, tmp_path)(FolderRequest(choice="apex", apex_domain_id=8))


def test_existing_script_without_registration_is_refused(tmp_path) -> None:
    db = _FakeDb(apex=SimpleNamespace(id=7, route_script_id=0), script=None)
    with pytest.raises(TargetValidationError, match="no registered script"):
        _validator(db, tmp_path)(FolderRequest(choice="existing", script_id=42))


def test_existing_script_not_owned_by_apex_is_refused(tmp_path) -> None:
    db = _FakeDb(apex=SimpleNamespace(id=7, route_script_id=0), script=SimpleNamespace(id=42), package=None)
    with pytest.raises(TargetValidationError, match="not owned by apex"):
        _validator(db, tmp_path)(FolderRequest(choice="existing", script_id=42))


def test_locked_target_is_refused(tmp_path) -> None:
    db = _FakeDb(apex=SimpleNamespace(id=7, route_script_id=3), script=SimpleNamespace(id=3))
    validate = _validator(db, tmp_path, locked=frozenset({"script-3"}))
    with pytest.raises(TargetValidationError, match="locked"):
        validate(FolderRequest(choice="existing", script_id=3))


@pytest.mark.parametrize(
    "target_request",
    [
        FolderRequest(choice="existing", script_id=0),
        FolderRequest(choice="package", package_id=1),
        FolderRequest(choice="apex", apex_domain_id=7),
    ],
)
def test_target_aliases_share_the_same_script_lock(tmp_path, target_request) -> None:
    package_dir = tmp_path / "review" / "1"
    package_dir.mkdir(parents=True)
    db = _FakeDb(
        apex=SimpleNamespace(id=7, route_script_id=0),
        script=SimpleNamespace(id=0),
        package=SimpleNamespace(id=1, apex_domain_id=7, script_id=0, package_path=str(package_dir)),
    )

    validate = _validator(db, tmp_path, locked=frozenset({"script-0"}))

    with pytest.raises(TargetValidationError, match="script-0 is locked"):
        validate(target_request)
