from webarchiver.site_ai.kadoa_gate import apply_schema_migration, validate_historical_acceptance


def test_apply_schema_migration_renames_and_removes_fields() -> None:
    record = {"source_url": "https://example.com/a", "amount": "$10", "old": "drop"}

    migrated = apply_schema_migration(record, {"renamed": {"amount": "price"}, "removed": ["old"]})

    assert migrated == {"source_url": "https://example.com/a", "price": "$10"}


def test_historical_acceptance_allows_declared_rename_and_added_field() -> None:
    result = validate_historical_acceptance(
        [{"source_url": "https://example.com/a", "amount": "$10"}],
        [{"source_url": "https://example.com/a", "price": "$10", "currency": "USD"}],
        schema_migration={"renamed": {"amount": "price"}, "added": ["currency"]},
    )

    assert result.status == "accepted"
    assert result.issues == []


def test_historical_acceptance_rejects_undeclared_coverage_loss() -> None:
    result = validate_historical_acceptance(
        [{"source_url": "https://example.com/a", "title": "Title", "body": "Body"}],
        [{"source_url": "https://example.com/a", "title": "Title"}],
    )

    assert result.status == "rejected"
    assert [issue.kind for issue in result.issues] == ["field_coverage_down"]
    assert result.issues[0].field == "body"


def test_historical_acceptance_allows_declared_removed_field() -> None:
    result = validate_historical_acceptance(
        [{"source_url": "https://example.com/a", "title": "Title", "old": "value"}],
        [{"source_url": "https://example.com/a", "title": "Title"}],
        schema_migration={"removed": ["old"]},
    )

    assert result.status == "accepted"


def test_historical_acceptance_rejects_identity_key_change_without_key_migration() -> None:
    result = validate_historical_acceptance(
        [{"source_url": "https://example.com/a", "slug": "a", "title": "Title"}],
        [{"source_url": "https://example.com/a", "slug": "a", "title": "Title"}],
        old_key_fields=["source_url"],
        new_key_fields=["slug"],
    )

    assert result.status == "rejected"
    assert any(issue.kind == "identity_key_changed_without_migration" for issue in result.issues)


def test_historical_acceptance_applies_declared_key_migration() -> None:
    result = validate_historical_acceptance(
        [{"source_url": "https://example.com/a", "legacy_slug": "a", "title": "Title"}],
        [{"source_url": "https://example.com/a", "slug": "a", "title": "Title"}],
        old_key_fields=["source_url"],
        new_key_fields=["slug"],
        schema_migration={"key_migration": {"slug": "legacy_slug"}, "removed": ["legacy_slug"]},
    )

    assert result.status == "accepted"
    assert result.issues == []


def test_historical_acceptance_rejects_residual_increase() -> None:
    result = validate_historical_acceptance(
        [{"record": {"source_url": "https://example.com/a", "title": "Title"}, "quality": {"residual_bytes": 3}}],
        [{"record": {"source_url": "https://example.com/a", "title": "Title"}, "quality": {"residual_bytes": 9}}],
    )

    assert result.status == "rejected"
    assert [issue.kind for issue in result.issues] == ["unexplained_residual_increased"]


def test_historical_acceptance_uses_unexplained_residual_over_total_residual() -> None:
    result = validate_historical_acceptance(
        [{
            "record": {"source_url": "https://example.com/a", "title": "Title"},
            "quality": {"residual_bytes": 3},
            "residual_breakdown": {"unexplained_bytes": 2},
        }],
        [{
            "record": {"source_url": "https://example.com/a", "title": "Title"},
            "quality": {"residual_bytes": 20},
            "residual_breakdown": {"declared_bytes": 18, "unexplained_bytes": 2},
        }],
    )

    assert result.status == "accepted"
    assert result.issues == []
