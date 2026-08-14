from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.db.models import RuntimeSetting
from webarchiver.db.session import ProjectSession
from webarchiver.route_packages.execution_context import (
    ExecutionScopeRequired,
    bind_execution_scope,
    current_execution_scope,
)
from webarchiver.settings import Settings
from webarchiver.site_ai.limits import (
    global_lifecycle_limits,
    resolve_effective_limits,
)
from webarchiver.site_ai.runtime_limits import (
    DatabaseLifecycleLimitsProvider,
    RuntimeLimitSettingError,
    SITE_AI_LIMIT_SETTING_KEYS,
)


class _Scope:
    can_execute = True

    def __init__(self) -> None:
        self.assertions = 0
        self.quarantined: list[BaseException | None] = []

    def assert_active(self) -> None:
        assert current_execution_scope() is self
        self.assertions += 1

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.quarantined.append(cause)


def test_provider_schema_contains_exactly_fourteen_site_ai_keys() -> None:
    assert len(SITE_AI_LIMIT_SETTING_KEYS) == 14
    assert all(key.startswith("site_ai_") for key in SITE_AI_LIMIT_SETTING_KEYS)


@pytest.fixture()
def limits_database(
    postgres_database_engine: Engine,
    postgres_session_factory: sessionmaker[Session],
) -> SimpleNamespace:
    gated_factory = sessionmaker(
        bind=postgres_database_engine,
        class_=ProjectSession,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )
    return SimpleNamespace(
        engine=postgres_database_engine,
        gated_factory=gated_factory,
        writer_factory=postgres_session_factory,
        baseline=global_lifecycle_limits(Settings(_env_file=None)),
    )


def _write_setting(
    database: SimpleNamespace,
    *,
    key: str,
    payload: object,
) -> None:
    with database.writer_factory() as db:
        row = db.query(RuntimeSetting).filter(RuntimeSetting.key == key).one_or_none()
        if row is None:
            db.add(RuntimeSetting(key=key, value_json=payload))
        else:
            row.value_json = payload
        db.flush()
        db.commit()


def test_provider_requires_an_existing_execution_scope(
    limits_database: SimpleNamespace,
) -> None:
    calls: list[object] = []

    def session_factory(**kwargs: object) -> Session:
        calls.append(kwargs)
        return limits_database.gated_factory(**kwargs)

    provider = DatabaseLifecycleLimitsProvider(
        session_factory,
        limits_database.baseline,
    )

    with pytest.raises(ExecutionScopeRequired):
        provider()

    assert calls == []


def test_two_providers_observe_every_committed_update_without_a_cache(
    limits_database: SimpleNamespace,
) -> None:
    calls: list[object] = []

    def session_factory(**kwargs: object) -> Session:
        calls.append(kwargs["execution_scope"])
        return limits_database.gated_factory(**kwargs)

    first_provider = DatabaseLifecycleLimitsProvider(
        session_factory,
        limits_database.baseline,
    )
    second_provider = DatabaseLifecycleLimitsProvider(
        session_factory,
        limits_database.baseline,
    )
    scope = _Scope()

    with bind_execution_scope(scope):
        original = first_provider()
        _write_setting(
            limits_database,
            key="site_ai_runtime_memory_bytes",
            payload={"value": 123_456},
        )
        observed_by_second = second_provider()
        _write_setting(
            limits_database,
            key="site_ai_runtime_memory_bytes",
            payload={"value": 654_321},
        )
        observed_by_first = first_provider()
        with limits_database.writer_factory() as db:
            db.query(RuntimeSetting).filter(
                RuntimeSetting.key == "site_ai_runtime_memory_bytes"
            ).delete()
            db.flush()
            db.commit()
        restored = second_provider()

    assert original.runtime["memory_bytes"] == (
        limits_database.baseline.runtime["memory_bytes"]
    )
    assert observed_by_second.runtime["memory_bytes"] == 123_456
    assert observed_by_first.runtime["memory_bytes"] == 654_321
    assert restored.runtime["memory_bytes"] == original.runtime["memory_bytes"]
    assert calls == [scope, scope, scope, scope]
    assert scope.assertions >= 12
    assert scope.quarantined == []


def test_returned_and_effective_limits_remain_frozen_after_a_db_update(
    limits_database: SimpleNamespace,
) -> None:
    provider = DatabaseLifecycleLimitsProvider(
        limits_database.gated_factory,
        limits_database.baseline,
    )
    scope = _Scope()

    with bind_execution_scope(scope):
        first = provider()
        effective = resolve_effective_limits(
            first,
            {"validation": {}, "runtime": {}},
        )
        old_value = effective.runtime["memory_bytes"]
        _write_setting(
            limits_database,
            key="site_ai_runtime_memory_bytes",
            payload={"value": int(old_value) + 1},
        )
        fresh = provider()

    assert effective.runtime["memory_bytes"] == old_value
    assert fresh.runtime["memory_bytes"] == int(old_value) + 1
    with pytest.raises(TypeError):
        effective.runtime["memory_bytes"] = 1  # type: ignore[index]


@pytest.mark.parametrize(
    ("key", "payload"),
    [
        ("site_ai_runtime_memory_bytes", {}),
        ("site_ai_runtime_memory_bytes", []),
        ("site_ai_runtime_memory_bytes", {"value": "1024"}),
        ("site_ai_runtime_memory_bytes", {"value": 0}),
        ("site_ai_runtime_memory_bytes", {"value": 1.5}),
        ("site_ai_validation_wall_seconds", {"value": False}),
        ("site_ai_validation_wall_seconds", {"value": 10**1_000}),
    ],
)
def test_known_invalid_rows_fail_closed_without_using_the_baseline(
    limits_database: SimpleNamespace,
    key: str,
    payload: object,
) -> None:
    _write_setting(limits_database, key=key, payload=payload)
    provider = DatabaseLifecycleLimitsProvider(
        limits_database.gated_factory,
        limits_database.baseline,
    )

    with bind_execution_scope(_Scope()):
        with pytest.raises(RuntimeLimitSettingError, match=key):
            provider()


def test_unknown_non_site_ai_rows_are_ignored(
    limits_database: SimpleNamespace,
) -> None:
    _write_setting(
        limits_database,
        key="crawl_workers",
        payload={"value": "corrupt but unrelated"},
    )
    _write_setting(
        limits_database,
        key="not_a_real_key",
        payload={},
    )
    provider = DatabaseLifecycleLimitsProvider(
        limits_database.gated_factory,
        limits_database.baseline,
    )

    with bind_execution_scope(_Scope()):
        limits = provider()

    assert limits.as_dict() == limits_database.baseline.as_dict()


def test_unknown_site_ai_rows_fail_closed(
    limits_database: SimpleNamespace,
) -> None:
    key = "site_ai_runtime_unknown_resource"
    _write_setting(
        limits_database,
        key=key,
        payload={"value": 1},
    )
    provider = DatabaseLifecycleLimitsProvider(
        limits_database.gated_factory,
        limits_database.baseline,
    )

    with bind_execution_scope(_Scope()):
        with pytest.raises(RuntimeLimitSettingError, match=key):
            provider()
