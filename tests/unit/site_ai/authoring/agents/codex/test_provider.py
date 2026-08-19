from __future__ import annotations

import json
import os

import pytest

from aichiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
)
from aichiver.site_ai.authoring.agents.codex import home, provider, turn
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.authoring.visibility.credentials import (
    model_boundary_forbidden_values,
)
from tests.unit.site_ai.authoring.agents.codex.support import (
    _REAL_PREPARE_SITE_AI_CODEX_HOME,
)


def test_isolated_codex_home_keeps_provider_auth_and_safe_transport(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        """
model_provider = "private"
instructions = "must-not-copy"
developer_instructions = "must-not-copy"
hooks = {PreToolUse = []}
apps = {github = {enabled = false}}
skills = {config = []}
disable_response_storage = true
service_tier = "priority"

[features]
apps = false
enable_request_compression = false
hooks = true

[mcp_servers.leak]
command = "/bin/false"

[permissions.aichiver_site_ai_isolated.filesystem]
":root" = "read"

[model_providers.private]
base_url = "https://provider.invalid"
env_key = "PROVIDER_KEY"
wire_api = "responses"

[model_providers.unused]
base_url = "https://unused.invalid"

[profiles.unsafe]
sandbox_mode = "danger-full-access"
""".strip() + "\n",
        encoding="utf-8",
    )
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')
    model_catalog = {
        "fetched_at": "2026-08-18T00:00:00Z",
        "client_version": "0.147.0",
        "models": [{"slug": "gpt-5.6-luna", "display_name": "Luna"}],
    }
    (source / provider.SITE_AI_CODEX_MODELS_CACHE).write_text(
        json.dumps(model_catalog),
        encoding="utf-8",
    )
    proxy_environment = (
        "export HTTPS_PROXY=http://127.0.0.1:10808\n"
        "export HTTP_PROXY=http://127.0.0.1:10808\n"
        "export ALL_PROXY=http://127.0.0.1:10808\n"
        "export NO_PROXY=localhost,127.0.0.1\n"
    )
    (source / provider.SITE_AI_CODEX_PROXY_ENV).write_text(
        proxy_environment,
        encoding="utf-8",
    )

    audit = _REAL_PREPARE_SITE_AI_CODEX_HOME(
        target,
        source_codex_home=source,
    )

    import tomllib

    with (target / "config.toml").open("rb") as handle:
        sanitized = tomllib.load(handle)
    assert sanitized == {
        "features": {"enable_request_compression": False},
        "model_provider": "private",
        "model_providers": {
            "private": {
                "base_url": "https://provider.invalid",
                "env_key": "PROVIDER_KEY",
                "wire_api": "responses",
            }
        },
        "service_tier": "priority",
    }
    assert (target / "auth.json").read_bytes() == b'{"synthetic":"credential"}'
    assert (
        json.loads(
            (target / provider.SITE_AI_CODEX_MODELS_CACHE).read_text(encoding="utf-8")
        )
        == model_catalog
    )
    assert (target / provider.SITE_AI_CODEX_PROXY_ENV).read_text(
        encoding="utf-8"
    ) == proxy_environment
    assert (target / "auth.json").stat().st_mode & 0o777 == 0o600
    assert (
        (target / provider.SITE_AI_CODEX_MODELS_CACHE).stat().st_mode & 0o777
    ) == 0o600
    assert ((target / provider.SITE_AI_CODEX_PROXY_ENV).stat().st_mode & 0o777) == 0o600
    assert (target / "config.toml").stat().st_mode & 0o777 == 0o600
    assert target.stat().st_mode & 0o777 == 0o700
    marker_payload = json.loads(
        (target / home.SITE_AI_CODEX_HOME_MARKER).read_text(encoding="utf-8")
    )
    assert set(marker_payload) == {"profile", "version", "created_at", "owner"}
    assert marker_payload["version"] == 1
    assert marker_payload["created_at"].endswith("Z")
    assert set(marker_payload["owner"]) == {
        "pid",
        "process_start_time",
        "boot_id",
    }
    assert audit == {
        "isolated_codex_home": True,
        "provider_selected": True,
        "provider_table_copied": True,
        "auth_copied": True,
        "model_catalog_copied": True,
        "proxy_environment_copied": True,
    }


def test_source_provider_positive_allowlist_preserves_only_transport_schema(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        """model_provider = "private"
[model_providers.private]
name = "Synthetic provider"
base_url = "https://provider.invalid/v1"
env_key = "SYNTHETIC_PROVIDER_KEY"
wire_api = "responses"
query_params = {api-version = "2026-08-13"}
http_headers = {X_Feature = "stable"}
env_http_headers = {X_Environment_Feature = "SYNTHETIC_FEATURE"}
request_max_retries = 7
stream_max_retries = 8
stream_idle_timeout_ms = 9000
websocket_connect_timeout_ms = 10000
requires_openai_auth = false
supports_websockets = true
supports_standalone_web_search = false
""",
        encoding="utf-8",
    )

    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    import tomllib

    with (target / "config.toml").open("rb") as handle:
        provider = tomllib.load(handle)["model_providers"]["private"]
    assert provider == {
        "name": "Synthetic provider",
        "base_url": "https://provider.invalid/v1",
        "env_key": "SYNTHETIC_PROVIDER_KEY",
        "wire_api": "responses",
        "query_params": {"api-version": "2026-08-13"},
        "http_headers": {"X_Feature": "stable"},
        "env_http_headers": {"X_Environment_Feature": "SYNTHETIC_FEATURE"},
        "request_max_retries": 7,
        "stream_max_retries": 8,
        "stream_idle_timeout_ms": 9000,
        "websocket_connect_timeout_ms": 10000,
        "requires_openai_auth": False,
        "supports_websockets": True,
        "supports_standalone_web_search": False,
    }


@pytest.mark.parametrize("selection", ("", 'model_provider = "openai"\n'))
def test_builtin_openai_transport_and_environment_auth_are_projected(
    tmp_path,
    selection: str,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        selection + 'openai_base_url = "https://gateway.invalid/v1"\n',
        encoding="utf-8",
    )

    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    import tomllib

    with (target / "config.toml").open("rb") as handle:
        isolated = tomllib.load(handle)
    assert isolated["openai_base_url"] == "https://gateway.invalid/v1"
    if selection:
        assert isolated["model_provider"] == "openai"
    env = provider.build_site_ai_codex_subprocess_env(
        codex_home=target,
        home=tmp_path / "anonymous-home",
        base_env={
            "PATH": "/usr/bin",
            "OPENAI_API_KEY": "selected-openai-value",
            "HOST_ONLY_CANARY": "hidden",
        },
    )
    assert env["OPENAI_API_KEY"] == "selected-openai-value"
    assert "HOST_ONLY_CANARY" not in env


def test_builtin_openai_auth_prefers_copied_auth_file_over_environment(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text('{"auth_mode":"chatgpt"}', encoding="utf-8")

    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    env = provider.build_site_ai_codex_subprocess_env(
        codex_home=target,
        home=tmp_path / "anonymous-home",
        base_env={"PATH": "/usr/bin", "OPENAI_API_KEY": "must-not-copy"},
    )

    assert "OPENAI_API_KEY" not in env


def test_custom_provider_drops_unrelated_builtin_openai_transport(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        'model_provider = "private"\n'
        'openai_base_url = "https://must-not-copy.invalid/v1"\n'
        "[model_providers.private]\n"
        'base_url = "https://selected.invalid/v1"\n',
        encoding="utf-8",
    )

    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    import tomllib

    with (target / "config.toml").open("rb") as handle:
        isolated = tomllib.load(handle)
    assert "openai_base_url" not in isolated
    assert isolated["model_providers"]["private"]["base_url"] == (
        "https://selected.invalid/v1"
    )


@pytest.mark.parametrize(
    ("provider_setting", "message"),
    (
        ('unknown_future_field = "value"', "unsupported setting"),
        ('web_search = "live"', "unsupported setting"),
        ('aws = {profile = "p", region = "r"}', "unsupported setting"),
        ('auth = {command = "/bin/false"}', "command-backed auth"),
        ('experimental_bearer_token = "secret-value"', "direct bearer token"),
        ('env_key_instructions = "run something"', "forbidden setting"),
        ('base_url = "https://user:password@provider.invalid/v1"', "base_url"),
        ('base_url = "https://provider.invalid/v1?token=secret"', "base_url"),
        ('http_headers = {Authorization = "secret"}', "credential-like name"),
        ('http_headers = {Proxy_Authorization = "secret"}', "credential-like name"),
        ('http_headers = {Cookie = "secret"}', "credential-like name"),
        ('query_params = {api-key = "secret"}', "credential-like name"),
        ('query_params = {subscription_key = "secret"}', "credential-like name"),
        ('wire_api = "chat"', "wire_api"),
        ("request_max_retries = -1", "request_max_retries"),
        ('supports_websockets = "yes"', "supports_websockets"),
        (
            'env_key = "SYNTHETIC_KEY"\nrequires_openai_auth = true',
            "authentication settings conflict",
        ),
        ("query_params = {mode = 1}", "query_params"),
    ),
)
def test_source_provider_positive_allowlist_rejects_unsafe_or_invalid_fields(
    tmp_path,
    provider_setting: str,
    message: str,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
{provider_setting}
""",
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match=message) as raised:
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    assert "secret" not in str(raised.value)
    assert not os.path.lexists(target / "config.toml")


def test_source_provider_rejects_amazon_bedrock_without_isolated_aws_auth(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        """model_provider = "amazon-bedrock"
[model_providers.amazon-bedrock.aws]
profile = "synthetic-profile"
region = "us-test-1"
""",
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="unavailable"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    assert not os.path.lexists(target / "config.toml")


def test_isolated_provider_revalidation_rejects_amazon_bedrock_selection(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        'model_provider = "amazon-bedrock"\n',
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="unavailable"):
        provider._validate_isolated_provider_config(codex_home / "config.toml")


def test_preflight_codex_home_redacts_provider_credentials_without_auth(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    literals = {
        "base_user": "synthetic-base-user-a1",
        "base_password": "synthetic-base-password-b2",
        "inline_key": "synthetic-inline-key-c3",
        "http_cookie": "synthetic-http-cookie-d4",
        "http_custom": "synthetic-http-custom-e5",
        "header_cookie": "synthetic-header-cookie-f6",
        "header_custom": "synthetic-header-custom-g7",
        "endpoint_user": "synthetic-endpoint-user-h8",
        "endpoint_password": "synthetic-endpoint-password-i9",
        "auth_copy": "synthetic-auth-copy-j0",
    }
    (source / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
api_key = "{literals['inline_key']}"
endpoint = "https://{literals['endpoint_user']}:{literals['endpoint_password']}@provider.invalid/custom?mode=test#part"
http_headers = {{Cookie = "{literals['http_cookie']}", X_Custom = "{literals['http_custom']}"}}
headers = {{Cookie = "{literals['header_cookie']}", X_Custom = "{literals['header_custom']}"}}
""",
        encoding="utf-8",
    )
    (source / "auth.json").write_text(
        json.dumps({"synthetic": literals["auth_copy"]}),
        encoding="utf-8",
    )

    with pytest.raises(
        CodexAgentTurnError,
        match="unsupported setting",
    ) as raised:
        _REAL_PREPARE_SITE_AI_CODEX_HOME(
            target,
            source_codex_home=source,
            copy_auth=False,
            redact_provider_credentials=True,
        )

    for literal in literals.values():
        assert literal not in str(raised.value)
    assert not os.path.lexists(target / "config.toml")
    assert not os.path.lexists(target / "auth.json")


def test_preflight_provider_redaction_never_relaxes_base_url_validation(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    private_literal = "synthetic-password-39af"
    (source / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
base_url = "https://user:{private_literal}@provider.invalid/v1"
""",
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="base_url") as raised:
        _REAL_PREPARE_SITE_AI_CODEX_HOME(
            target,
            source_codex_home=source,
            copy_auth=False,
            redact_provider_credentials=True,
        )

    assert private_literal not in str(raised.value)
    assert not os.path.lexists(target / "config.toml")


def test_isolated_codex_credential_inventory_reads_static_transport_values(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    static_header = "static-header-value-91f72"
    static_query = "static-query-value-7ca21"
    auth_secret = "auth-opaque-value-480bd"
    access_secret = "access-opaque-value-a376e"
    account_identifier = "account-opaque-value-31ed0"
    (codex_home / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
base_url = "https://provider.invalid"
    http_headers = {{X_Feature = "{static_header}"}}
    query_params = {{api_version = "{static_query}"}}
""",
        encoding="utf-8",
    )
    (codex_home / "auth.json").write_text(
        json.dumps(
            {
                "auth_mode": "apikey",
                "OPENAI_API_KEY": auth_secret,
                "tokens": {
                    "access_token": access_secret,
                    "account_id": account_identifier,
                },
            }
        ),
        encoding="utf-8",
    )

    values = provider._isolated_codex_credential_values(codex_home)

    assert values == tuple(
        sorted(
            {
                static_header,
                static_query,
                auth_secret,
                access_secret,
                account_identifier,
            }
        )
    )
    assert "https://provider.invalid" not in values
    assert "apikey" not in values


def test_isolated_codex_credential_inventory_resolves_provider_environment(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    key_environment_name = "CUSTOM_LOGIN"
    header_environment_name = "CUSTOM_HEADER_SOURCE"
    key_secret = "provider-environment-value-20d91"
    header_secret = "header-environment-value-7b6a3"
    (codex_home / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
base_url = "https://provider.invalid"
env_key = "{key_environment_name}"
env_http_headers = {{X_Custom = "{header_environment_name}"}}
""",
        encoding="utf-8",
    )

    values = provider._isolated_codex_credential_values(
        codex_home,
        environment={
            key_environment_name: f"  {key_secret}  ",
            header_environment_name: header_secret,
        },
    )

    assert values == tuple(sorted({key_secret, header_secret}))
    assert key_environment_name not in values
    assert header_environment_name not in values


def test_codex_subprocess_environment_keeps_only_selected_provider_references(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        """model_provider = "selected"
[model_providers.selected]
env_key = "SELECTED_PROVIDER_KEY"
env_http_headers = {X_Feature = "SELECTED_PROVIDER_FEATURE"}
""",
        encoding="utf-8",
    )

    env = provider.build_site_ai_codex_subprocess_env(
        codex_home=codex_home,
        home=tmp_path / "anonymous-home",
        base_env={
            "PATH": "/usr/bin",
            "SELECTED_PROVIDER_KEY": "selected-key-value",
            "SELECTED_PROVIDER_FEATURE": "selected-feature-value",
            "UNUSED_PROVIDER_KEY": "unused-key-value",
            "OPENAI_API_KEY": "unselected-openai-value",
            "HOST_ONLY_CANARY": "must-not-reach-child",
            "HTTPS_PROXY": "http://proxy.invalid:8080",
            "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
        },
    )

    assert set(env) == {
        "CODEX_HOME",
        "HOME",
        "HTTPS_PROXY",
        "PATH",
        "SELECTED_PROVIDER_FEATURE",
        "SELECTED_PROVIDER_KEY",
        "SSL_CERT_FILE",
    }
    assert "OPENAI_API_KEY" not in env
    assert "UNUSED_PROVIDER_KEY" not in env
    assert "HOST_ONLY_CANARY" not in env


@pytest.mark.parametrize(
    "provider_setting",
    (
        'env_key = "LANG"',
        'env_http_headers = {X_Custom = "SSL_CERT_FILE"}',
    ),
)
def test_codex_subprocess_environment_rejects_reserved_provider_reference(
    tmp_path,
    provider_setting: str,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        f"""model_provider = "selected"
[model_providers.selected]
{provider_setting}
""",
        encoding="utf-8",
    )
    provider_secret = "provider-secret-444903"

    with pytest.raises(
        CodexAgentTurnError,
        match="subprocess environment is invalid",
    ) as raised:
        provider.build_site_ai_codex_subprocess_env(
            codex_home=codex_home,
            home=tmp_path / "anonymous-home",
            base_env={
                "PATH": "/usr/bin",
                "LANG": provider_secret,
                "SSL_CERT_FILE": provider_secret,
            },
        )

    for private_literal in ("LANG", "SSL_CERT_FILE", provider_secret):
        assert private_literal not in str(raised.value)


@pytest.mark.parametrize(
    ("provider_template", "capability_name"),
    tuple(
        (template, name)
        for template in (
            'env_key = "{name}"',
            'env_http_headers = {{X_Custom = "{name}"}}',
        )
        for name in (
            BROKER_TOKEN_ENV,
            BROKER_SOCKET_ENV,
            "PYTHONPATH",
            SQLALCHEMY_CEXT_RUNTIME_ENV,
        )
    ),
)
def test_codex_subprocess_environment_rejects_provider_mcp_capability_collision(
    tmp_path,
    provider_template: str,
    capability_name: str,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    provider_name = (
        capability_name.lower()
        if capability_name == BROKER_TOKEN_ENV
        else capability_name
    )
    (codex_home / "config.toml").write_text(
        f"""model_provider = "selected"
[model_providers.selected]
{provider_template.format(name=provider_name)}
""",
        encoding="utf-8",
    )
    provider_secret = "provider-secret-754d90"
    mcp_env = {
        BROKER_SOCKET_ENV: "/private/broker.sock",
        BROKER_TOKEN_ENV: "broker-secret-08a461",
        SQLALCHEMY_CEXT_RUNTIME_ENV: SQLALCHEMY_CEXT_RUNTIME_DISABLED,
        "PYTHONPATH": "/private/runtime",
    }

    with pytest.raises(
        CodexAgentTurnError,
        match="subprocess environment is invalid",
    ) as raised:
        provider.build_site_ai_codex_subprocess_env(
            codex_home=codex_home,
            home=tmp_path / "anonymous-home",
            base_env={"PATH": "/usr/bin", provider_name: provider_secret},
            mcp_env=mcp_env,
        )

    for private_literal in (
        provider_name,
        capability_name,
        provider_secret,
        *mcp_env.values(),
    ):
        assert private_literal not in str(raised.value)


def test_codex_subprocess_environment_rejects_command_backed_provider_auth(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        """model_provider = "selected"
[model_providers.selected]
auth = {command = "/usr/bin/provider-auth", args = []}
""",
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="command-backed"):
        provider.build_site_ai_codex_subprocess_env(
            codex_home=codex_home,
            home=tmp_path / "anonymous-home",
            base_env={"PATH": "/usr/bin", "HOST_ONLY_CANARY": "hidden"},
        )


@pytest.mark.parametrize(
    ("environment_name", "provider_setting", "provider_secret"),
    (
        (
            "CUSTOM_LOGIN",
            'env_key = "CUSTOM_LOGIN"',
            "q7VJ9mK4pX2cN8sR6tY3",
        ),
        (
            "CUSTOM_HEADER_SOURCE",
            'env_http_headers = {X_Custom = "CUSTOM_HEADER_SOURCE"}',
            "n4C8zL2wQ9hD6sF3vB7m",
        ),
    ),
)
def test_codex_turn_blocks_provider_environment_secret_before_model_launch(
    monkeypatch,
    tmp_path,
    caplog,
    environment_name: str,
    provider_setting: str,
    provider_secret: str,
) -> None:
    # These ordinary provider-defined names are intentionally outside the
    # generic environment-name heuristic; selected-provider dereferencing is
    # what must make their values exact model-boundary forbidden literals.
    assert model_boundary_forbidden_values({environment_name: provider_secret}) == {}
    codex_home = tmp_path.parent / f".{tmp_path.name}-provider-env-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
{provider_setting}
""",
        encoding="utf-8",
    )
    monkeypatch.setenv(environment_name, provider_secret)
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        lambda *_args, **_kwargs: pytest.fail("provider must not start"),
    )

    with pytest.raises(
        CodexAgentTurnError, match="model-visible leakage gate"
    ) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt=provider_secret,
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    assert raised.value.metrics["model_invoked"] is False
    audit = raised.value.metrics["model_visible_leakage_audit"]
    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1
    serialized_metrics = json.dumps(raised.value.metrics, ensure_ascii=False)
    for private_literal in (provider_secret, environment_name):
        assert private_literal not in str(raised.value)
        assert private_literal not in serialized_metrics
        assert private_literal not in caplog.text


@pytest.mark.parametrize("transport_key", ("http_headers", "query_params"))
def test_codex_turn_blocks_static_provider_transport_value_before_model_launch(
    monkeypatch,
    tmp_path,
    transport_key: str,
) -> None:
    codex_home = tmp_path.parent / f".{tmp_path.name}-credential-home"
    codex_home.mkdir()
    provider_secret = "q7VJ9mK4pX2cN8sR6tY3"
    (codex_home / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
{transport_key} = {{X_Feature = "{provider_secret}"}}
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        lambda *_args, **_kwargs: pytest.fail("provider must not start"),
    )

    with pytest.raises(
        CodexAgentTurnError, match="model-visible leakage gate"
    ) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt=provider_secret,
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    assert raised.value.metrics["model_invoked"] is False
    assert raised.value.metrics["model_visible_leakage_audit"]["passed"] is False
    assert provider_secret not in str(raised.value)
    assert provider_secret not in json.dumps(raised.value.metrics, ensure_ascii=False)


def test_isolated_codex_credential_inventory_rejects_dangling_auth_symlink(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text("", encoding="utf-8")
    (codex_home / "auth.json").symlink_to(tmp_path / "missing-auth.json")

    with pytest.raises(CodexAgentTurnError, match="inventory is unavailable"):
        provider._isolated_codex_credential_values(codex_home)
