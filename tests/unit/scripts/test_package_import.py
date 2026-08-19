def test_repo_root_scripts_package_is_importable_under_pytest() -> None:
    import scripts

    assert scripts.__file__ is not None
    assert scripts.__file__.endswith("scripts/__init__.py")
