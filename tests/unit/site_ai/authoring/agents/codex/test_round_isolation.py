from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from aichiver.site_ai.authoring.agents.codex import (
    home,
    native_runtime,
    permissions,
    turn,
)
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)

from tests.unit.site_ai.authoring.agents.codex.support import (
    _REAL_PREPARE_SITE_AI_CODEX_HOME,
)
from aichiver.site_ai.authoring.generation.target_selection import (
    run_agent_target_selection,
)


def _stub_codex_home(path: str | Path, **_kwargs: object) -> dict[str, object]:
    home = Path(path)
    home.mkdir(mode=0o700)
    (home / "sessions").mkdir(mode=0o700)
    return {}


def test_anonymous_codex_runtime_allocations_are_distinct_and_empty(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    monkeypatch.setattr(
        home,
        "prepare_site_ai_codex_home",
        _stub_codex_home,
    )

    first = home.prepare_site_ai_codex_runtime()
    first_canary = first["workspace"] / "round-one-canary"
    first_canary.write_text("round-one-only", encoding="utf-8")
    second = home.prepare_site_ai_codex_runtime()

    assert first["session_root"] != second["session_root"]
    assert first["workspace"] != second["workspace"]
    assert first["codex_home"] != second["codex_home"]
    assert list(second["workspace"].iterdir()) == []
    assert list((second["codex_home"] / "sessions").iterdir()) == []
    assert first_canary.read_text(encoding="utf-8") == "round-one-only"


def test_anonymous_codex_runtime_retries_a_random_name_collision(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    runtime_root.mkdir(mode=0o700)
    collision_token = "1" * 32
    selected_token = "2" * 32
    (runtime_root / f"session-{collision_token}").mkdir(mode=0o700)
    tokens = iter((collision_token, selected_token))
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    monkeypatch.setattr(
        home,
        "prepare_site_ai_codex_home",
        _stub_codex_home,
    )
    monkeypatch.setattr(
        home.secrets,
        "token_hex",
        lambda length: next(tokens) if length == 16 else "3" * (length * 2),
    )

    runtime = home.prepare_site_ai_codex_runtime()

    assert runtime["session_root"] == runtime_root / f"session-{selected_token}"
    assert (runtime_root / f"session-{collision_token}").is_dir()


def test_fresh_round_does_not_consume_retained_prior_rollout(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    native_root = tmp_path / "codex-agent-native-runtime"
    source_home = tmp_path / "source-codex-home"
    catalog = tmp_path / "catalog"
    source_home.mkdir()
    catalog.mkdir()
    (source_home / "config.toml").write_text("", encoding="utf-8")
    (source_home / "auth.json").write_text(
        '{"synthetic":"credential"}',
        encoding="utf-8",
    )
    (catalog / "catalog.json").write_text("{}", encoding="utf-8")
    round_one_canary = "wa-prior-round-canary-0123456789abcdef"
    session_ids = iter(
        (
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222",
        )
    )
    launches: list[dict[str, object]] = []
    rollout_paths: list[Path] = []

    monkeypatch.setenv("CODEX_HOME", str(source_home))
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        home,
        "prepare_site_ai_codex_home",
        _REAL_PREPARE_SITE_AI_CODEX_HOME,
    )
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_native_runtime_root",
        lambda: native_root,
    )
    monkeypatch.setattr(
        native_runtime,
        "_resolve_native_codex_helper",
        lambda _binary=None: Path("/opt/aichiver-test/native-codex"),
    )
    monkeypatch.setattr(
        native_runtime,
        "_prepare_anonymous_codex_native_runtime",
        lambda home, _helper: (
            Path("/opt/aichiver-test/native-codex"),
            native_root / Path(home).parent.name,
        ),
    )
    monkeypatch.setattr(
        permissions,
        "_assert_effective_site_ai_mcp_surface",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        turn,
        "audit_codex_rollout",
        lambda *_args, **_kwargs: audit_model_visible_value(""),
    )

    def fake_run(
        argv: list[str],
        *,
        input: str,
        timeout: float | None,
        env: dict[str, str],
        cwd: str | None = None,
        stdout_line_observer=None,
        authoring_handoff=None,
    ) -> SimpleNamespace:
        del timeout, stdout_line_observer, authoring_handoff
        launch_index = len(launches)
        session_id = next(session_ids)
        codex_home = Path(env["CODEX_HOME"])
        workspace = Path(cwd or "")
        assert not list((codex_home / "sessions").iterdir())
        if launch_index == 1:
            prior_root = Path(str(launches[0]["codex_home"])).parent
            assert "resume" not in argv
            assert str(prior_root) not in argv
            assert str(prior_root) not in input
            assert str(prior_root) not in env.values()
            assert round_one_canary not in input
            assert round_one_canary not in env.values()
            assert all(
                round_one_canary not in path.read_text(encoding="utf-8")
                for path in workspace.rglob("*")
                if path.is_file()
            )
        rollout = codex_home / "sessions" / f"rollout-{session_id}.jsonl"
        rollout.write_text(
            round_one_canary if launch_index == 0 else "round-two-only",
            encoding="utf-8",
        )
        rollout_paths.append(rollout)
        output_path = Path(argv[argv.index("--output-last-message") + 1])
        output_path.write_text(
            json.dumps({"action": "finish", "reason": "none", "payload_json": "{}"}),
            encoding="utf-8",
        )
        launches.append(
            {
                "argv": list(argv),
                "input": input,
                "env": dict(env),
                "cwd": workspace,
                "codex_home": codex_home,
            }
        )
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"session_id": session_id}) + "\n",
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    first = run_agent_target_selection(workspace=catalog, prompt="select target")
    second = run_agent_target_selection(workspace=catalog, prompt="select target")

    assert first.choice == second.choice == "none"
    assert len(launches) == 2
    first_home = Path(str(launches[0]["codex_home"]))
    second_home = Path(str(launches[1]["codex_home"]))
    assert first_home != second_home
    assert not (first_home / "config.toml").exists()
    assert not (first_home / "auth.json").exists()
    assert not (second_home / "config.toml").exists()
    assert not (second_home / "auth.json").exists()
    assert rollout_paths[0].read_text(encoding="utf-8") == round_one_canary
    assert round_one_canary not in rollout_paths[1].read_text(encoding="utf-8")
