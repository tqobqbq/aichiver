from webarchiver.route_packages.trial_staging import (
    CORE_TRIAL_TABLES,
    RoutePackageTrialStaging,
    TrialExecutionContext,
)


class FakeDb:
    def __init__(self) -> None:
        self.executed: list[tuple[str, dict[str, object]]] = []

    def execute(self, statement, params=None):
        self.executed.append((str(statement), dict(params or {})))


def test_trial_schema_name_is_stable_and_safe() -> None:
    staging = RoutePackageTrialStaging()
    assert staging.schema_name(package_id=12, trial_run_id=34) == "trial_pkg_12_run_34"
    assert staging.promoted_schema_name(package_id=12, version=3) == "pkg_12_v3"
    assert staging.artifact_namespace(package_id=12, trial_run_id=34) == "trial-artifacts/12/34"


def test_create_trial_schema_creates_schema_and_core_table_clones() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.create_trial_schema(db, schema_name="trial_pkg_12_run_34")

    executed_sql = "\n".join(sql for sql, _params in db.executed)
    assert "CREATE SCHEMA IF NOT EXISTS trial_pkg_12_run_34" in executed_sql
    for table_name in CORE_TRIAL_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS trial_pkg_12_run_34.{table_name}" in executed_sql
        assert f"LIKE public.{table_name}" in executed_sql


def test_trial_execution_context_sets_and_restores_search_path() -> None:
    db = FakeDb()
    context = TrialExecutionContext(db, schema_name="trial_pkg_12_run_34")

    with context:
        pass

    assert db.executed[0][0].startswith("SET LOCAL search_path TO trial_pkg_12_run_34, public")
    assert db.executed[-1][0] == "RESET search_path"


def test_promote_trial_schema_renames_schema() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.promote_schema(db, source_schema="trial_pkg_12_run_34", target_schema="pkg_12_v3")

    assert db.executed == [
        ("ALTER SCHEMA trial_pkg_12_run_34 RENAME TO pkg_12_v3", {}),
    ]


def test_reject_trial_schema_drops_schema() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.drop_schema(db, schema_name="trial_pkg_12_run_34")

    assert db.executed == [
        ("DROP SCHEMA IF EXISTS trial_pkg_12_run_34 CASCADE", {}),
    ]
