"""Enforce current Site-AI record and URL-score identities.

Revision ID: 0101_site_ai_record_identity
Revises: 0100_drop_crawl_plans_due_index
"""

from __future__ import annotations

import re

import sqlalchemy as sa
from alembic import op


revision = "0101_site_ai_record_identity"
down_revision = "0100_drop_crawl_plans_due_index"
branch_labels = None
depends_on = None


_TABLE = "site_ai_record_views"
_IDENTITY_NAME = "uq_site_ai_record_stage_key"
_OLD_IDENTITY = (
    "site_package_id",
    "stage",
    "staging_run_id",
    "record_key",
    "is_deleted",
)
_ACTIVE_IDENTITY = (
    "site_package_id",
    "stage",
    "staging_run_id",
    "record_type",
    "record_key",
)
_TARGET_PREDICATE = {
    "postgresql": "is_deleted is false",
    "sqlite": "is_deleted is 0",
}
_URL_SCORE_CHECKS = (
    ("ck_get_urls_score_range", "score"),
    ("ck_get_urls_topic_score_range", "topic_score"),
    ("ck_get_urls_uncertainty_range", "uncertainty"),
)


def upgrade() -> None:
    identity_state = _identity_state()
    score_state = _url_score_constraint_state()
    if score_state == "missing":
        _assert_url_scores_valid()
        with op.batch_alter_table("get_urls") as batch:
            for name, column in _URL_SCORE_CHECKS:
                batch.create_check_constraint(
                    name,
                    f"{column} BETWEEN 0 AND 100",
                )
    if identity_state == "old_constraint":
        # Record views are derived data, and record_key changed from an
        # ambiguous delimiter encoding to typed canonical JSON at this
        # revision.  Keeping pre-revision rows would make the durable identity
        # unprovable.  An already-current identity, however, proves that this
        # conversion has happened and must be a data-preserving no-op.
        op.get_bind().execute(sa.text(f"DELETE FROM {_TABLE}"))
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_constraint(_IDENTITY_NAME, type_="unique")
        op.create_index(
            _IDENTITY_NAME,
            _TABLE,
            list(_ACTIVE_IDENTITY),
            unique=True,
            postgresql_where=sa.text("is_deleted IS false"),
            sqlite_where=sa.text("is_deleted IS 0"),
        )
    _assert_target_state()


def downgrade() -> None:
    if (
        _identity_state() != "active_index"
        or _url_score_constraint_state() != "current"
    ):
        raise RuntimeError("cannot downgrade from an unexpected 0101 schema")
    # Canonical-JSON record keys are not readable by the legacy producer.
    op.get_bind().execute(sa.text(f"DELETE FROM {_TABLE}"))
    with op.batch_alter_table("get_urls") as batch:
        for name, _column in _URL_SCORE_CHECKS:
            batch.drop_constraint(name, type_="check")
    op.drop_index(_IDENTITY_NAME, table_name=_TABLE)
    with op.batch_alter_table(_TABLE) as batch:
        batch.create_unique_constraint(_IDENTITY_NAME, list(_OLD_IDENTITY))
    if (
        _identity_state() != "old_constraint"
        or _url_score_constraint_state() != "missing"
    ):
        raise RuntimeError("0101 downgrade did not produce the legacy schema")


def _assert_target_state() -> None:
    if (
        _identity_state() != "active_index"
        or _url_score_constraint_state() != "current"
    ):
        raise RuntimeError("0101 upgrade did not produce the target schema")


def _identity_state() -> str:
    bind = op.get_bind()
    dialect = bind.dialect.name
    if dialect not in _TARGET_PREDICATE:
        raise RuntimeError(
            f"cannot inspect Site-AI record identity on {dialect!r}"
        )
    inspector = sa.inspect(bind)
    if not inspector.has_table(_TABLE):
        raise RuntimeError(f"missing required table {_TABLE!r}")

    identities = {_OLD_IDENTITY, _ACTIVE_IDENTITY}
    constraints = [
        constraint
        for constraint in inspector.get_unique_constraints(_TABLE)
        if constraint.get("name") == _IDENTITY_NAME
        or tuple(constraint.get("column_names") or ()) in identities
    ]
    indexes = [
        index
        for index in inspector.get_indexes(_TABLE)
        if index.get("name") == _IDENTITY_NAME
        or (
            bool(index.get("unique"))
            and tuple(index.get("column_names") or ()) in identities
        )
    ]

    if not constraints and len(indexes) == 1 and _is_active_index(
        indexes[0], dialect=dialect
    ):
        return "active_index"
    if len(constraints) == 1 and _is_old_constraint(constraints[0]):
        shadows = [index for index in indexes if _is_constraint_shadow(index)]
        if len(shadows) == len(indexes):
            return "old_constraint"
    raise RuntimeError(
        "cannot migrate Site-AI record identity: expected the exact legacy "
        "unique constraint or current active-row partial unique index"
    )


def _is_old_constraint(constraint: dict[str, object]) -> bool:
    return (
        constraint.get("name") == _IDENTITY_NAME
        and tuple(constraint.get("column_names") or ()) == _OLD_IDENTITY
    )


def _is_constraint_shadow(index: dict[str, object]) -> bool:
    return (
        index.get("name") == _IDENTITY_NAME
        and index.get("duplicates_constraint") == _IDENTITY_NAME
        and bool(index.get("unique"))
        and tuple(index.get("column_names") or ()) == _OLD_IDENTITY
        and _index_predicate(index) is None
    )


def _is_active_index(index: dict[str, object], *, dialect: str) -> bool:
    return (
        index.get("name") == _IDENTITY_NAME
        and not index.get("duplicates_constraint")
        and bool(index.get("unique"))
        and tuple(index.get("column_names") or ()) == _ACTIVE_IDENTITY
        and _normalize_predicate(_index_predicate(index))
        == _TARGET_PREDICATE[dialect]
    )


def _index_predicate(index: dict[str, object]) -> object | None:
    options = index.get("dialect_options") or {}
    if not isinstance(options, dict):
        return None
    predicates = [
        value
        for key, value in options.items()
        if key in {"postgresql_where", "sqlite_where"} and value is not None
    ]
    return predicates[0] if len(predicates) == 1 else None


def _normalize_predicate(predicate: object | None) -> str | None:
    if predicate is None:
        return None
    value = " ".join(str(predicate).strip().lower().split())
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    return value


def _url_score_constraint_state() -> str:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("get_urls"):
        raise RuntimeError("missing required table 'get_urls'")
    names = {name for name, _column in _URL_SCORE_CHECKS}
    columns = {column for _name, column in _URL_SCORE_CHECKS}
    relevant = [
        constraint
        for constraint in inspector.get_check_constraints("get_urls")
        if constraint.get("name") in names
        or any(
            re.search(rf"\b{re.escape(column)}\b", str(constraint.get("sqltext") or ""), re.I)
            for column in columns
        )
    ]
    if not relevant:
        return "missing"
    by_name = {constraint.get("name"): constraint for constraint in relevant}
    if len(relevant) == len(_URL_SCORE_CHECKS) and all(
        _is_target_score_check(by_name.get(name), column=column)
        for name, column in _URL_SCORE_CHECKS
    ):
        return "current"
    raise RuntimeError(
        "cannot migrate URL score constraints: expected all three exact "
        "range checks or none"
    )


def _is_target_score_check(
    constraint: dict[str, object] | None,
    *,
    column: str,
) -> bool:
    if constraint is None:
        return False
    options = constraint.get("dialect_options") or {}
    if isinstance(options, dict) and any(
        options.get(option)
        for option in (
            "not_valid",
            "no_inherit",
            "postgresql_not_valid",
            "postgresql_no_inherit",
        )
    ):
        return False
    expression = " ".join(
        str(constraint.get("sqltext") or "")
        .lower()
        .replace('"', "")
        .replace("(", " ")
        .replace(")", " ")
        .split()
    )
    return expression in {
        f"{column} between 0 and 100",
        f"{column} >= 0 and {column} <= 100",
    }


def _assert_url_scores_valid() -> None:
    invalid = " OR ".join(
        f"{column} IS NULL OR {column} NOT BETWEEN 0 AND 100"
        for _name, column in _URL_SCORE_CHECKS
    )
    statement = sa.text(f"SELECT 1 FROM get_urls WHERE {invalid} LIMIT 1")
    result = op.get_bind().execute(statement)
    invalid_row = result.first() if result is not None else None
    if invalid_row is not None:
        raise RuntimeError(
            "cannot add URL score constraints: out-of-range data exists"
        )
