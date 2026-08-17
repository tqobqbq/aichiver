from __future__ import annotations

from pathlib import Path

import pytest

from webarchiver.site_ai.lifecycle_contract import (
    LifecycleContractError,
    parse_package_contract,
)
from webarchiver.site_ai.package_tree import PackageTree


def _package(root: Path, *, semantic_source: str) -> Path:
    root.mkdir()
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "router.py").write_text(
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    (root / "lifecycle.py").write_text(
        "LIMITS = {'validation': {}, 'runtime': {}}\n\n"
        "def prepare(ctx):\n    return None\n\n"
        "def trial(ctx):\n    return None\n",
        encoding="utf-8",
    )
    (root / "semantic.py").write_text(semantic_source, encoding="utf-8")
    return root


def _trial_package(
    root: Path,
    *,
    trial_source: str,
    lifecycle_prefix: str = "",
    extra: dict[str, str] | None = None,
) -> Path:
    root.mkdir()
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "router.py").write_text(
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    (root / "lifecycle.py").write_text(
        lifecycle_prefix
        + "LIMITS = {'validation': {}, 'runtime': {}}\n\n"
        + "def prepare(ctx):\n    return None\n\n"
        + trial_source,
        encoding="utf-8",
    )
    for path, source in (extra or {}).items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
    return root


@pytest.mark.parametrize("method", ("cursor", "commit", "rollback"))
def test_static_semantics_rejects_unsupported_ctx_db_methods(
    tmp_path: Path,
    method: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=f"def persist(ctx):\n    ctx.db.{method}()\n",
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=unsupported_ctx_db_method path=semantic.py line=2"
    )
    assert method not in str(raised.value)


@pytest.mark.parametrize("method", ("cursor", "commit", "rollback"))
@pytest.mark.parametrize(
    "database_source",
    (
        "ctx.db",
        "getattr(ctx, 'db')",
    ),
)
def test_static_semantics_rejects_unsupported_database_alias_methods(
    tmp_path: Path,
    method: str,
    database_source: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def persist(ctx):\n"
            f"    database = {database_source}\n"
            f"    database.{method}()\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=unsupported_ctx_db_method path=semantic.py line=3"
    )
    assert method not in str(raised.value)


@pytest.mark.parametrize(
    "expression",
    (
        "ctx.http.get(url).http_status",
        "ctx.http.post(url).body_bytes",
        "ctx.browser.fetch(url).body_text",
        "response.fetched_at",
        "response.text",
        "response['http_status']",
        "response.get('http_status')",
    ),
)
def test_static_semantics_rejects_unsupported_helper_response_members(
    tmp_path: Path,
    expression: str,
) -> None:
    assignment = (
        "    response = ctx.http.get(url)\n"
        if expression.startswith("response")
        else ""
    )
    line = 3 if assignment else 2
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def fetch(ctx, url):\n" f"{assignment}" f"    return {expression}\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        f"rule=unsupported_helper_response_member path=semantic.py line={line}"
    )


@pytest.mark.parametrize(
    ("expression", "assignment", "line"),
    (
        (
            "getattr(response, 'http_status', 200)",
            "    response = ctx.http.get(url)\n",
            3,
        ),
        (
            "getattr(response, 'body_text')",
            "    response = ctx.browser.fetch(url)\n",
            3,
        ),
        (
            "getattr(ctx.http.post(url), 'text', '')",
            "",
            2,
        ),
    ),
)
def test_static_semantics_rejects_fixed_getattr_on_helper_response(
    tmp_path: Path,
    expression: str,
    assignment: str,
    line: int,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def fetch(ctx, url):\n" f"{assignment}" f"    return {expression}\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        f"rule=unsupported_helper_response_member path=semantic.py line={line}"
    )


@pytest.mark.parametrize(
    "source",
    (
        "def capture(ctx, url):\n"
        "    response = ctx.archive_capture(url)\n"
        "    return response['http_status']\n",
        "def consume(ctx, response):\n    return response.http_status\n",
        "def open_flow(ctx, url):\n"
        "    response = ctx.http.get(url)\n"
        "    response = transform(response)\n"
        "    return response.http_status\n",
        "def shadowed(ctx, url):\n"
        "    ctx = replacement_context()\n"
        "    return ctx.db.cursor()\n",
        "def rebound_database(ctx):\n"
        "    database = ctx.db\n"
        "    database = replacement_database()\n"
        "    return database.cursor()\n",
        "def dynamic_database(ctx, member):\n"
        "    database = getattr(ctx, member)\n"
        "    return database.cursor()\n",
        "def rebound_getattr(ctx, url):\n"
        "    getattr = custom_getattr\n"
        "    response = ctx.http.get(url)\n"
        "    return getattr(response, 'http_status', 200)\n",
        "def rebound_response(ctx, url):\n"
        "    response = ctx.http.get(url)\n"
        "    response = transform(response)\n"
        "    return getattr(response, 'http_status', 200)\n",
        "def mixed_dynamic_getattr(ctx, url, target, member):\n"
        "    response = ctx.http.get(url)\n"
        "    getattr(target, member)\n"
        "    return getattr(response, 'http_status', 200)\n",
    ),
)
def test_static_semantics_does_not_guess_open_runtime_api_flows(
    tmp_path: Path,
    source: str,
) -> None:
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "condition",
    (
        "ctx.apex_domain_id == 0",
        "-1 == ctx.apex_domain_id",
        "ctx.apex_domain_id == 123",
        "+77 != ctx.apex_domain_id",
    ),
)
def test_static_semantics_rejects_literal_apex_domain_identity(
    tmp_path: Path,
    condition: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=f"def matches(ctx):\n    return {condition}\n",
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=literal_apex_domain_identity path=semantic.py line=2"
    )
    assert condition not in str(raised.value)


def test_static_semantics_allows_runtime_apex_identity_comparisons(
    tmp_path: Path,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def matches(ctx, request):\n"
            "    return ctx.apex_domain_id == request['apex_domain_id']\n"
        ),
    )

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    ("statement", "parameters", "line"),
    (
        (
            "INSERT INTO trial_media "
            "(kind, capture_id, artifact_id) VALUES (%s, %s, %s)",
            "['get', 1, 1]",
            7,
        ),
        (
            "INSERT INTO trial_media " "(capture_id, artifact_id) VALUES (41, 42)",
            "None",
            7,
        ),
        (
            "INSERT INTO trial_media "
            "(request_artifact_id, response_artifact_id) "
            "VALUES (%(request)s, %(response)s)",
            "{'request': +11, 'response': 12}",
            7,
        ),
        (
            "INSERT INTO trial_media (capture_id) VALUES (77)",
            "runtime_parameters",
            7,
        ),
    ),
)
def test_static_semantics_rejects_trial_literal_archive_identity(
    tmp_path: Path,
    statement: str,
    parameters: str,
    line: int,
) -> None:
    private_statement = statement.replace("trial_media", "private_trial_table")
    root = _trial_package(
        tmp_path / "candidate",
        trial_source=(
            "def trial(ctx):\n"
            f"    ctx.db.execute({private_statement!r}, {parameters})\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        f"rule=trial_literal_archive_identity path=lifecycle.py line={line}"
    )
    assert private_statement not in str(raised.value)
    assert "private_trial_table" not in str(raised.value)
    assert str(root) not in str(raised.value)


@pytest.mark.parametrize("sql_keyword", ("sql", "statement"))
def test_static_semantics_rejects_trial_literal_identity_with_sql_keyword(
    tmp_path: Path,
    sql_keyword: str,
) -> None:
    root = _trial_package(
        tmp_path / "candidate",
        trial_source=(
            "def trial(ctx):\n"
            "    ctx.db.execute(\n"
            f"        {sql_keyword}='INSERT INTO private_trial_table(capture_id) VALUES (%s)',\n"
            "        parameters=[77],\n"
            "    )\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=trial_literal_archive_identity path=lifecycle.py line=7"
    )


def test_static_semantics_rejects_trial_literal_id_through_local_helper(
    tmp_path: Path,
) -> None:
    root = _trial_package(
        tmp_path / "candidate",
        lifecycle_prefix=(
            "def persist_trial(ctx, capture_id, artifact_id):\n"
            "    ctx.db.execute(\n"
            "        'INSERT INTO media(capture_id, artifact_id) VALUES (%s, %s)',\n"
            "        [capture_id, artifact_id],\n"
            "    )\n\n"
        ),
        trial_source=(
            "def trial(ctx):\n" "    persist_trial(ctx, capture_id=1, artifact_id=1)\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=trial_literal_archive_identity path=lifecycle.py line=2"
    )


@pytest.mark.parametrize(
    ("lifecycle_prefix", "trial_call"),
    (
        ("from .worker import persist_trial\n\n", "persist_trial(ctx, 1, 1)"),
        ("from . import worker\n\n", "worker.persist_trial(ctx, 1, 1)"),
    ),
)
def test_static_semantics_rejects_trial_literal_id_through_relative_module(
    tmp_path: Path,
    lifecycle_prefix: str,
    trial_call: str,
) -> None:
    root = _trial_package(
        tmp_path / "candidate",
        lifecycle_prefix=lifecycle_prefix,
        trial_source=f"def trial(ctx):\n    {trial_call}\n",
        extra={
            "worker.py": (
                "def persist_trial(ctx, capture_id, artifact_id):\n"
                "    ctx.db.execute(\n"
                "        'INSERT INTO media(capture_id, artifact_id) VALUES (%s, %s)',\n"
                "        (capture_id, artifact_id),\n"
                "    )\n"
            )
        },
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=trial_literal_archive_identity path=worker.py line=2"
    )


def test_static_semantics_allows_trial_archive_ids_returned_by_capability(
    tmp_path: Path,
) -> None:
    root = _trial_package(
        tmp_path / "candidate",
        trial_source="""\
def trial(ctx):
    captured = ctx.archive_capture("https://example.test/media")
    ctx.db.execute(
        "INSERT INTO media(capture_id, artifact_id) VALUES (%s, %s)",
        [captured["capture_id"], captured["artifact_id"]],
    )
""",
    )

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "trial_source",
    (
        """\
def trial(ctx):
    capture_id = resolve_capture_id()
    ctx.db.execute(
        "INSERT INTO media(capture_id, artifact_id) VALUES (%s, %s)",
        [capture_id, resolve_artifact_id()],
    )
""",
        """\
def trial(ctx):
    parameters = [1, 1]
    ctx.db.execute(
        "INSERT INTO media(capture_id, artifact_id) VALUES (%s, %s)",
        parameters,
    )
""",
        """\
def trial(ctx):
    ctx.db.execute(build_sql(), [1, 1])
""",
        """\
def trial(ctx):
    writer = ctx.db.execute
    writer(
        "INSERT INTO media(capture_id, artifact_id) VALUES (%s, %s)",
        [1, 1],
    )
""",
        """\
def trial(ctx):
    scope = locals()
    ctx.db.execute(
        "INSERT INTO media(capture_id, artifact_id) VALUES (%s, %s)",
        [1, 1],
    )
""",
        """\
def trial(ctx):
    def nested():
        ctx.db.execute(
            "INSERT INTO media(capture_id, artifact_id) VALUES (%s, %s)",
            [1, 1],
        )
    return nested
""",
        """\
def trial(ctx):
    return lambda: ctx.db.execute(
        "INSERT INTO media(capture_id, artifact_id) VALUES (%s, %s)",
        [1, 1],
    )
""",
        """\
def trial(ctx):
    ctx.db.execute(
        "INSERT INTO media(capture_id) VALUES (%s)",
        [1 + 0],
    )
""",
    ),
)
def test_static_semantics_does_not_guess_open_trial_identity_flows(
    tmp_path: Path,
    trial_source: str,
) -> None:
    root = _trial_package(tmp_path / "candidate", trial_source=trial_source)

    parse_package_contract(PackageTree.capture(root))


def test_static_semantics_does_not_follow_shadowed_trial_helper(
    tmp_path: Path,
) -> None:
    root = _trial_package(
        tmp_path / "candidate",
        lifecycle_prefix=(
            "def persist_trial(ctx):\n"
            "    ctx.db.execute('INSERT INTO media(capture_id) VALUES (1)')\n\n"
        ),
        trial_source="""\
def trial(ctx):
    persist_trial = runtime_callback()
    persist_trial(ctx)
""",
    )

    parse_package_contract(PackageTree.capture(root))


def test_static_semantics_ignores_literal_archive_id_outside_trial_closure(
    tmp_path: Path,
) -> None:
    root = _trial_package(
        tmp_path / "candidate",
        lifecycle_prefix=(
            "def prepare_trial_fixture(ctx):\n"
            "    ctx.db.execute(\n"
            "        'INSERT INTO media(capture_id, artifact_id) VALUES (1, 1)'\n"
            "    )\n\n"
        ),
        trial_source="def trial(ctx):\n    return None\n",
    )

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "condition",
    (
        "page * len(rows) >= total",
        "len(rows) * page > total",
        "total <= (page + 1) * len(rows)",
        "page * len(rows) < total",
    ),
)
def test_static_semantics_rejects_ordinal_times_current_batch_length(
    tmp_path: Path,
    condition: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def terminal(page, rows, total):\n"
            f"    if {condition}:\n"
            "        return True\n"
            "    return False\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=pagination_ordinal_times_current_batch " "path=semantic.py line=2"
    )


@pytest.mark.parametrize(
    "condition",
    (
        "offset + len(rows) >= total",
        "(page - 1) * page_size + len(rows) >= total",
        "page * page_size >= total",
        "2 * len(rows) >= total",
        "page * len([1, 2, 3]) >= total",
    ),
)
def test_static_semantics_allows_stable_pagination_spans(
    tmp_path: Path,
    condition: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def terminal(page, page_size, offset, rows, total):\n"
            f"    if {condition}:\n"
            "        return True\n"
            "    return False\n"
        ),
    )

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "expression",
    (
        "page * len(rows) >= total",
        "finish(page * len(rows) >= total)",
        "{'terminal': page * len(rows) >= total}",
    ),
)
def test_static_semantics_rejects_bad_pagination_compare_in_return_expression(
    tmp_path: Path,
    expression: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def terminal(page, rows, total, finish=lambda value: value):\n"
            f"    return {expression}\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=pagination_ordinal_times_current_batch " "path=semantic.py line=2"
    )


@pytest.mark.parametrize(
    "consumer",
    (
        "if terminal:\n        return True\n    return False",
        "while terminal:\n        return True\n    return False",
        "return terminal",
        "return {'terminal': terminal}",
    ),
)
def test_static_semantics_rejects_one_hop_bad_pagination_name_flow(
    tmp_path: Path,
    consumer: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def classify(page, rows, total):\n"
            "    terminal = page * len(rows) >= total\n"
            f"    {consumer}\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=pagination_ordinal_times_current_batch " "path=semantic.py line=2"
    )


@pytest.mark.parametrize(
    "body",
    (
        "terminal = page * len(rows) >= total\n    return None",
        "terminal = page * len(rows) >= total\n"
        "    terminal = False\n"
        "    return terminal",
        "terminal = offset + len(rows) >= total\n    return terminal",
        "terminal = page * page_size >= total\n    return terminal",
        "terminal = (page - 1) * page_size + len(rows) >= total\n    return terminal",
        "return lambda: page * len(rows) >= total",
    ),
)
def test_static_semantics_allows_unconsumed_overwritten_or_deferred_compare(
    tmp_path: Path,
    body: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def classify(page, page_size, rows, total, offset):\n" f"    {body}\n"
        ),
    )

    parse_package_contract(PackageTree.capture(root))


def test_static_semantics_does_not_flow_pagination_names_across_functions(
    tmp_path: Path,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source="""\
def calculate(page, rows, total):
    terminal = page * len(rows) >= total
    return None

def consume(terminal):
    return terminal
""",
    )

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize("literal_plan_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_static_semantics_rejects_literal_id_in_exact_scheduler_request(
    tmp_path: Path,
    literal_plan_id: int,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source="""\
def build_request(apex_domain_id):
    return {
        "kind": "plan",
        "entrypoint": "private-entrypoint",
        "plan_id": __LITERAL_PLAN_ID__,
        "apex_domain_id": apex_domain_id,
        "apex_hostname": "private-hostname",
        "budget": {"max_fetches": 1},
    }
""".replace("__LITERAL_PLAN_ID__", str(literal_plan_id)),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=literal_plan_id_in_scheduler_request " "path=semantic.py line=5"
    )
    assert str(literal_plan_id) not in str(raised.value)
    assert "private-entrypoint" not in str(raised.value)
    assert "private-hostname" not in str(raised.value)
    assert str(root) not in str(raised.value)


@pytest.mark.parametrize(
    "plan_id_expression",
    (
        "plan_id",
        "request['plan_id']",
        "resolve_plan_id()",
    ),
)
def test_static_semantics_allows_runtime_bound_scheduler_plan_id(
    tmp_path: Path,
    plan_id_expression: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def build_request(plan_id, request, resolve_plan_id):\n"
            "    return {\n"
            "        'kind': 'plan',\n"
            "        'entrypoint': 'entrypoint',\n"
            f"        'plan_id': {plan_id_expression},\n"
            "        'apex_domain_id': 7,\n"
            "        'apex_hostname': 'example.test',\n"
            "        'budget': {},\n"
            "    }\n"
        ),
    )

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "request_expression",
    (
        (
            "{'kind': 'plan', 'entrypoint': 'entrypoint', 'plan_id': 1, "
            "'apex_domain_id': 7, 'budget': {}}"
        ),
        (
            "{'kind': 'plan', 'entrypoint': 'entrypoint', 'plan_id': 1, "
            "'apex_domain_id': 7, 'apex_hostname': 'example.test', "
            "'budget': {}, 'trace': True}"
        ),
        (
            "{'kind': request_kind, 'entrypoint': 'entrypoint', 'plan_id': 1, "
            "'apex_domain_id': 7, 'apex_hostname': 'example.test', 'budget': {}}"
        ),
        (
            "{'kind': 'plan', 'entrypoint': 'entrypoint', 'plan_id': 1, "
            "'plan_id': 2, 'apex_domain_id': 7, "
            "'apex_hostname': 'example.test', 'budget': {}}"
        ),
        (
            "{**base, 'kind': 'plan', 'entrypoint': 'entrypoint', "
            "'plan_id': 1, 'apex_domain_id': 7, "
            "'apex_hostname': 'example.test', 'budget': {}}"
        ),
        (
            "{'kind': 'plan', 'entrypoint': 'entrypoint', 'plan_id': True, "
            "'apex_domain_id': 7, 'apex_hostname': 'example.test', 'budget': {}}"
        ),
        (
            "dict(kind='plan', entrypoint='entrypoint', plan_id=1, "
            "apex_domain_id=7, apex_hostname='example.test', budget={})"
        ),
    ),
)
def test_static_semantics_does_not_guess_other_scheduler_shapes(
    tmp_path: Path,
    request_expression: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "def build_request(base, request_kind):\n"
            f"    return {request_expression}\n"
        ),
    )

    parse_package_contract(PackageTree.capture(root))


def test_static_semantics_allows_position_bound_checkpoint_identity(
    tmp_path: Path,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source="""\
def checkpoint_request(requested_page, records):
    request_fingerprint = stable_digest(
        {"requested_page": requested_page, "records": records}
    )
    checkpoint = RequestCheckpoint(fingerprint=request_fingerprint)
    if should_repeat_request(checkpoint.fingerprint):
        return checkpoint
    return checkpoint
""",
    )

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    ("call", "handler"),
    (
        ("ctx.http.get('private-target')", "Exception"),
        ("ctx.browser.fetch('private-target')", "RuntimeError"),
        ("ctx.db.execute('SELECT 1')", "BaseException"),
        ("ctx.ensure_crawl_plan('refresh', 3600)", "Exception"),
        ("ctx.submit_url('private-target')", "(ValueError, Exception)"),
        ("ctx.store_artifact(b'private-value')", ""),
        ("ctx.archive_capture('private-target')", "builtins.Exception"),
    ),
)
def test_static_semantics_rejects_direct_capability_under_broad_catch(
    tmp_path: Path,
    call: str,
    handler: str,
) -> None:
    except_clause = "except:" if not handler else f"except {handler}:"
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "import builtins\n\n"
            "def collect(ctx):\n"
            "    try:\n"
            f"        return {call}\n"
            f"    {except_clause}\n"
            "        return None\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=capability_under_broad_exception_catch " "path=semantic.py line=5"
    )
    assert "private-target" not in str(raised.value)
    assert "private-value" not in str(raised.value)
    assert str(root) not in str(raised.value)


def test_static_semantics_allows_candidate_error_after_capability_returns(
    tmp_path: Path,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source="""\
class SiteShapeError(Exception):
    pass

def parse_response(response):
    if response is None:
        raise SiteShapeError()
    return response

def collect(ctx):
    response = ctx.http.get("https://example.test/item")
    try:
        return parse_response(response)
    except SiteShapeError:
        return None
""",
    )

    parse_package_contract(PackageTree.capture(root))


def test_static_semantics_does_not_treat_deferred_function_body_as_caught(
    tmp_path: Path,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source="""\
def build():
    try:
        def later(ctx):
            return ctx.http.get("https://example.test/item")
        return later
    except Exception:
        return None
""",
    )

    parse_package_contract(PackageTree.capture(root))


def test_static_semantics_rejects_unreachable_all_failed_guard(
    tmp_path: Path,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source="""\
def collect(rows):
    failures = []
    unchanged = 0
    for row in rows:
        try:
            changed = advance(row)
        except SiteShapeError as exc:
            failures.append(exc)
            changed = False
        if changed:
            record_progress()
        else:
            unchanged += 1
    if failures and unchanged == 0:
        raise failures[-1]
    return unchanged
""",
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=unreachable_all_failed_guard path=semantic.py line=14"
    )
    assert "SiteShapeError" not in str(raised.value)
    assert str(root) not in str(raised.value)


@pytest.mark.parametrize(
    "source",
    (
        """\
def collect(rows):
    failures = []
    unchanged = 0
    for row in rows:
        try:
            changed = advance(row)
        except SiteShapeError as exc:
            failures.append(exc)
            changed = False
        if changed:
            record_progress()
        else:
            unchanged += 1
    if failures and unchanged > 0:
        raise failures[-1]
""",
        """\
def collect(rows):
    failures = []
    unchanged = 0
    for row in rows:
        try:
            changed = advance(row)
        except SiteShapeError as exc:
            failures.append(exc)
            continue
        if changed:
            record_progress()
        else:
            unchanged += 1
    if failures and unchanged == 0:
        raise failures[-1]
""",
        """\
def collect(rows):
    failures = []
    unchanged = 0
    for row in rows:
        try:
            changed = advance(row)
        except SiteShapeError as exc:
            failures.append(exc)
            changed = False
        if changed:
            record_progress()
        else:
            unchanged += 1
    unchanged = normalize(unchanged)
    if failures and unchanged == 0:
        raise failures[-1]
""",
    ),
)
def test_static_semantics_does_not_guess_open_all_failed_flows(
    tmp_path: Path,
    source: str,
) -> None:
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    ("prefix", "guard", "line"),
    (
        ("", "progress == 0 and failures and unchanged == 0", 15),
        ("", "failures and 0 == unchanged", 15),
        ("async ", "failures and unchanged == 0", 15),
    ),
)
def test_static_semantics_rejects_closed_realistic_all_failed_guards(
    tmp_path: Path,
    prefix: str,
    guard: str,
    line: int,
) -> None:
    loop = "async for row in rows" if prefix else "for row in rows"
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            f"{prefix}def collect(rows):\n"
            "    failures = []\n"
            "    unchanged = 0\n"
            "    progress = 0\n"
            f"    {loop}:\n"
            "        try:\n"
            "            changed = advance(row)\n"
            "        except SiteShapeError as exc:\n"
            "            failures.append(exc)\n"
            "            changed = False\n"
            "        if changed:\n"
            "            progress += 1\n"
            "        else:\n"
            "            unchanged += 1\n"
            f"    if {guard}:\n"
            "        raise failures[-1]\n"
        ),
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        f"rule=unreachable_all_failed_guard path=semantic.py line={line}"
    )


def test_static_semantics_rejects_closed_while_all_failed_guard(
    tmp_path: Path,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source="""\
def collect(ready):
    failures = []
    unchanged = 0
    while ready():
        try:
            changed = advance()
        except SiteShapeError as exc:
            failures.append(exc)
            changed = False
        if changed:
            record_progress()
        else:
            unchanged += 1
    if failures and unchanged == 0:
        raise failures[-1]
""",
    )

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=unreachable_all_failed_guard path=semantic.py line=14"
    )


@pytest.mark.parametrize(
    "guard",
    (
        "failures.append(secret()) is None and failures and unchanged == 0",
        "mutate(failures) and failures and unchanged == 0",
        "(marker := failures) and failures and unchanged == 0",
        "await inspect(failures) and failures and unchanged == 0",
        "(yield failures) and failures and unchanged == 0",
        "failures and unchanged == 0 and ready()",
    ),
)
def test_static_semantics_allows_side_effectful_or_open_all_failed_guard(
    tmp_path: Path,
    guard: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        semantic_source=(
            "async def collect(rows):\n"
            "    failures = []\n"
            "    unchanged = 0\n"
            "    for row in rows:\n"
            "        try:\n"
            "            changed = advance(row)\n"
            "        except SiteShapeError as exc:\n"
            "            failures.append(exc)\n"
            "            changed = False\n"
            "        if changed:\n"
            "            record_progress()\n"
            "        else:\n"
            "            unchanged += 1\n"
            f"    if {guard}:\n"
            "        raise failures[-1]\n"
        ),
    )

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "guard",
    (
        "failures.append(secret()) is None and failures and unchanged == 0",
        "mutate(failures) and failures and unchanged == 0",
    ),
)
def test_static_semantics_allows_guard_mutation_that_makes_zero_reachable(
    tmp_path: Path,
    guard: str,
) -> None:
    source = _closed_all_failed_source(
        guard=guard,
        before_guard="    unchanged = len(failures) - 1\n",
    )
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "raise_expression",
    (
        "wrap(failures[-1])",
        "failures.pop()",
        "failures[index()]",
        "failures[-1].with_traceback(None)",
    ),
)
def test_static_semantics_allows_mutating_or_open_failure_raise(
    tmp_path: Path,
    raise_expression: str,
) -> None:
    source = _closed_all_failed_source(
        guard="failures and unchanged == 0",
        raise_expression=raise_expression,
    )
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "mutation",
    (
        "failures = []",
        "failures.extend([exc])",
        "if retryable(exc):\n                failures.append(exc)",
    ),
)
def test_static_semantics_allows_reset_alternate_or_conditional_append(
    tmp_path: Path,
    mutation: str,
) -> None:
    source = _closed_all_failed_source(handler_mutation=mutation)
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "handler_tail",
    (
        "if retryable(exc):\n                continue",
        "if fatal(exc):\n                raise",
        "if done(exc):\n                return None",
    ),
)
def test_static_semantics_allows_conditional_handler_transfer(
    tmp_path: Path,
    handler_tail: str,
) -> None:
    source = _closed_all_failed_source(handler_tail=handler_tail)
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


def test_static_semantics_allows_multiple_handlers_or_try_star(
    tmp_path: Path,
) -> None:
    for index, source in enumerate(
        (
            _closed_all_failed_source(
                extra_handler=(
                    "        except OtherError as exc:\n"
                    "            failures.append(exc)\n"
                    "            changed = False\n"
                )
            ),
            _closed_all_failed_source(try_keyword="try", except_keyword="except*"),
        )
    ):
        root = _package(tmp_path / f"candidate-{index}", semantic_source=source)
        parse_package_contract(PackageTree.capture(root))


def test_static_semantics_allows_nested_scope_even_with_closed_outer_shape(
    tmp_path: Path,
) -> None:
    source = _closed_all_failed_source(
        before_guard="    helper = lambda value: value\n",
    )
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "pattern",
    (
        "0 as unchanged",
        "[*unchanged]",
        "{'counter': 0, **unchanged}",
    ),
)
def test_static_semantics_allows_match_bound_counter_reset(
    tmp_path: Path,
    pattern: str,
) -> None:
    before_guard = (
        "    match current_state():\n" f"        case {pattern}:\n" "            pass\n"
    )
    source = _closed_all_failed_source(before_guard=before_guard)
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "before_classifier",
    (
        "        match truthy():\n"
        "            case _ as changed:\n"
        "                pass\n",
        "        match truthy():\n"
        "            case [*changed]:\n"
        "                pass\n",
        "        match truthy():\n"
        "            case {'value': 1, **changed}:\n"
        "                pass\n",
        "        import helper as changed\n",
    ),
)
def test_static_semantics_allows_implicit_flag_rebinding_before_classifier(
    tmp_path: Path,
    before_classifier: str,
) -> None:
    source = _closed_all_failed_source(before_classifier=before_classifier)
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


@pytest.mark.parametrize(
    "dynamic_mutation",
    (
        'locals()["failures"].append(RuntimeError())',
        'vars()["failures"].append(RuntimeError())',
        'scope = locals\n    scope()["failures"].append(RuntimeError())',
        'sys._getframe().f_locals["failures"].append(RuntimeError())',
        'getattr(sys._getframe(), "f_locals")["failures"].append(RuntimeError())',
        'builtins.eval("failures.append(RuntimeError())")',
        '__builtins__["eval"]("failures.append(RuntimeError())")',
    ),
)
def test_static_semantics_allows_dynamic_local_accumulator_mutation(
    tmp_path: Path,
    dynamic_mutation: str,
) -> None:
    source = _closed_all_failed_source(
        before_guard=f"    {dynamic_mutation}\n",
    )
    root = _package(tmp_path / "candidate", semantic_source=source)

    parse_package_contract(PackageTree.capture(root))


def test_static_semantics_reports_first_deterministic_all_failed_issue(
    tmp_path: Path,
) -> None:
    first = _closed_all_failed_source(function_name="alpha")
    second = _closed_all_failed_source(function_name="omega")
    root = _package(tmp_path / "candidate", semantic_source=first + "\n" + second)

    with pytest.raises(LifecycleContractError) as raised:
        parse_package_contract(PackageTree.capture(root))

    assert str(raised.value) == (
        "rule=unreachable_all_failed_guard path=semantic.py line=14"
    )


def test_static_semantics_large_open_ast_has_bounded_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import webarchiver.site_ai.semantic_validation as semantic_validation

    guards = "\n".join(
        f"    if unrelated_{index} == {index + 1}:\n" "        observe()"
        for index in range(700)
    )
    source = _closed_all_failed_source(before_loop=guards + "\n")
    original = semantic_validation._function_scope_nodes
    calls = 0

    def counted(function):
        nonlocal calls
        calls += 1
        return original(function)

    monkeypatch.setattr(semantic_validation, "_function_scope_nodes", counted)
    root = _package(tmp_path / "candidate", semantic_source=source)

    with pytest.raises(LifecycleContractError):
        parse_package_contract(PackageTree.capture(root))

    assert calls <= 10


def _closed_all_failed_source(
    *,
    function_name: str = "collect",
    guard: str = "failures and unchanged == 0",
    raise_expression: str = "failures[-1]",
    handler_mutation: str = "failures.append(exc)",
    handler_tail: str = "",
    extra_handler: str = "",
    try_keyword: str = "try",
    except_keyword: str = "except",
    before_loop: str = "",
    before_classifier: str = "",
    before_guard: str = "",
) -> str:
    tail = f"\n            {handler_tail}" if handler_tail else ""
    return (
        f"def {function_name}(rows):\n"
        "    failures = []\n"
        "    unchanged = 0\n"
        f"{before_loop}"
        "    for row in rows:\n"
        f"        {try_keyword}:\n"
        "            changed = advance(row)\n"
        f"        {except_keyword} SiteShapeError as exc:\n"
        f"            {handler_mutation}\n"
        f"            changed = False{tail}\n"
        f"{extra_handler}"
        f"{before_classifier}"
        "        if changed:\n"
        "            record_progress()\n"
        "        else:\n"
        "            unchanged += 1\n"
        f"{before_guard}"
        f"    if {guard}:\n"
        f"        raise {raise_expression}\n"
    )
