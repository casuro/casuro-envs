"""The task folder the generator writes, read back with Harbor's own task model and lint rules."""

from __future__ import annotations

import dataclasses
import os
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from harbor.lint.builtin import DEFAULT_RULES
from harbor.lint.models import COMPOSE_RULES
from harbor.lint.runner import lint_task
from harbor.models.task.config import NetworkMode, VerifierEnvironmentMode
from harbor.models.task.task import Task

from casuro_api import CasuroApi, Episode
from casuro_harbor import generate
from casuro_harbor.generate import Options
from fake_casuro import EPISODE, KEY, SLUG, VERSION, FakeCasuro

REPO = Path(__file__).resolve().parents[2]


def episode(**changes: Any) -> Episode:
    api = CasuroApi("https://casuro.example", KEY, transport=FakeCasuro().transport())
    return dataclasses.replace(api.episodes()[0], **changes)


@pytest.fixture
def task(tmp_path: Path) -> Path:
    return generate.generate(episode(), tmp_path)


def test_the_folder_is_a_harbor_task(task: Path) -> None:
    loaded = Task(task)
    config = loaded.config
    assert task.name == "first-hour-at-the-helpdesk"
    assert config.task is not None and config.task.name == "casuro/first-hour-at-the-helpdesk"
    assert config.schema_version == "1.4"
    assert config.verifier.environment_mode == VerifierEnvironmentMode.SHARED
    assert config.agent.timeout_sec == 20 * 60 + generate.AGENT_MARGIN_S
    assert config.verifier.timeout_sec == generate.HANDIN_GRACE_S + 900 + generate.VERIFIER_MARGIN_S
    [hook] = config.verifier.collect
    assert hook.service == "casuro"
    assert hook.command == "python /app/sidecar.py close"
    assert hook.timeout_sec == config.verifier.timeout_sec
    [artifact] = config.artifacts
    assert not isinstance(artifact, str)
    assert (artifact.source, artifact.service, artifact.destination) == ("/casuro/out", "casuro", "casuro")
    assert config.environment.network_mode == NetworkMode.PUBLIC
    assert config.metadata["casuro_episode"] == EPISODE
    assert config.metadata["casuro_version"] == VERSION
    assert config.metadata["casuro_criteria"] == ["tone", "accuracy"]


def test_the_instruction_names_the_address_and_the_goal(task: Path) -> None:
    instruction = (task / "instruction.md").read_text()
    assert "http://casuro:8080/" in instruction
    assert "Clear the morning queue\n- It is your first day\n- Dana wants a handover by 10:30" in instruction
    assert "20 minutes" in instruction


def test_only_the_sidecar_gets_the_key(task: Path) -> None:
    compose = yaml.safe_load((task / "environment" / "docker-compose.yaml").read_text())
    assert set(compose["services"]) == {"main", "casuro"}
    assert "environment" not in compose["services"]["main"]
    assert compose["services"]["main"]["depends_on"] == {"casuro": {"condition": "service_healthy"}}
    sidecar = compose["services"]["casuro"]
    assert sidecar["environment"]["CASURO_API_KEY"] == "${CASURO_API_KEY}"
    assert sidecar["environment"]["CASURO_EPISODE"] == EPISODE
    assert sidecar["environment"]["CASURO_VERSION"] == VERSION
    assert sidecar["networks"] == ["default"]
    config = tomllib.loads((task / "task.toml").read_text())
    assert "env" not in config.get("environment", {})
    assert "env" not in config.get("verifier", {})


def test_nothing_in_the_folder_holds_a_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CASURO_API_KEY", KEY)
    folder = generate.generate(episode(), tmp_path)
    for path in folder.rglob("*"):
        if path.is_file():
            assert KEY not in path.read_text(), path


def test_the_sidecar_ships_inside_the_task_with_the_shared_client(task: Path) -> None:
    sidecar = task / "environment" / "sidecar"
    assert sorted(p.name for p in sidecar.iterdir()) == ["Dockerfile", "casuro_api.py", "sidecar.py"]
    for name in ("casuro_api.py", "sidecar.py", "Dockerfile"):
        assert (sidecar / name).read_bytes() == (generate.SIDECAR / name).read_bytes()
    assert os.access(task / "tests" / "test.sh", os.X_OK)
    assert "curl" in (task / "tests" / "test.sh").read_text()


def test_the_desktop_image_carries_what_computer_1_drives(task: Path) -> None:
    dockerfile = (task / "environment" / "Dockerfile").read_text()
    for package in ("chromium", "xvfb", "xfwm4", "xdotool", "wmctrl", "imagemagick", "curl"):
        assert package in dockerfile


def test_without_a_browser_the_image_is_small(tmp_path: Path) -> None:
    folder = generate.generate(episode(), tmp_path, Options(browser="none"))
    dockerfile = (folder / "environment" / "Dockerfile").read_text()
    assert "chromium" not in dockerfile and "curl" in dockerfile
    assert Task(folder).config.environment.memory_mb == 512


def test_a_host_list_limits_the_agent_and_keeps_the_sidecar_reachable(tmp_path: Path) -> None:
    folder = generate.generate(episode(), tmp_path, Options(allowed_hosts=["app.example", "*.convex.cloud"]))
    environment = Task(folder).config.environment
    assert environment.network_mode == NetworkMode.ALLOWLIST
    assert environment.allowed_hosts == ["casuro", "app.example", "*.convex.cloud"]


def test_options_reach_the_sidecar(tmp_path: Path) -> None:
    folder = generate.generate(
        episode(), tmp_path, Options(org="acme", evaluators=["basic_checks"], label="Nightly", score_timeout_s=300)
    )
    sidecar = yaml.safe_load((folder / "environment" / "docker-compose.yaml").read_text())["services"]["casuro"]
    assert sidecar["environment"]["CASURO_EVALUATORS"] == "basic_checks"
    assert sidecar["environment"]["CASURO_RUN_LABEL"] == "Nightly"
    assert sidecar["environment"]["CASURO_SCORE_TIMEOUT_S"] == "300"
    config = Task(folder).config
    assert config.task is not None and config.task.name == "acme/first-hour-at-the-helpdesk"
    assert config.verifier.timeout_sec == generate.HANDIN_GRACE_S + 300 + generate.VERIFIER_MARGIN_S


def test_names_and_goals_with_quotes_stay_valid(tmp_path: Path) -> None:
    odd = episode(name='Dana\'s "urgent" day: Ünïcode {{goal}}', headline='Say "no" to {{minutes}}', facts=["a\\b"])
    folder = generate.generate(odd, tmp_path)
    assert folder.name == "dana-s-urgent-day-unicode-goal"
    config = Task(folder).config
    assert config.task is not None and "Ünïcode" in config.task.description
    assert 'Say "no" to {{minutes}}' in (folder / "instruction.md").read_text()
    yaml.safe_load((folder / "environment" / "docker-compose.yaml").read_text())


def test_an_existing_folder_is_kept_unless_forced(task: Path) -> None:
    with pytest.raises(FileExistsError):
        generate.generate(episode(), task.parent)
    (task / "stale").write_text("x")
    generate.generate(episode(), task.parent, force=True)
    assert not (task / "stale").exists()


def test_harbor_lint_reports_only_the_shared_verifier(task: Path) -> None:
    # The Compose rules run `docker compose config`; the others are static.
    findings = lint_task(task, selected_rules={str(rule) for rule in DEFAULT_RULES - COMPOSE_RULES})
    assert [finding.rule for finding in findings] == ["shared-verifier"]


def test_the_command_line_pins_the_launched_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CASURO_API_URL", "https://casuro.example")
    monkeypatch.setenv("CASURO_API_KEY", KEY)
    fake = FakeCasuro()
    out = tmp_path / "tasks"
    assert generate.main(["--episode", EPISODE, "--version", VERSION, "--out", str(out)], transport=fake.transport()) == 0
    assert Task(out / "first-hour-at-the-helpdesk").config.metadata["casuro_version"] == VERSION
    assert generate.main(["--episode", EPISODE, "--version", "hash-0", "--out", str(out)], transport=fake.transport()) == 1
    assert "runs at version hash-1, not hash-0" in capsys.readouterr().err
    assert generate.main(["--episode", "ep_other", "--out", str(out)], transport=fake.transport()) == 1
    assert [(method, path) for method, path, _ in fake.calls] == [("GET", "/episodes")] * 3


def test_the_command_line_needs_the_api_key(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("CASURO_API_KEY", raising=False)
    assert generate.main(["--episode", EPISODE]) == 1
    assert "CASURO_API_KEY" in capsys.readouterr().err


def test_the_api_client_is_the_openenv_adapter_s_own(task: Path) -> None:
    # One client in the repository, kept as a copy here so this package installs on its own.
    assert generate.API_CLIENT.read_bytes() == (REPO / "openenv" / "casuro_api.py").read_bytes(), (
        "harbor/casuro_harbor/sidecar/casuro_api.py differs from openenv/casuro_api.py: copy the OpenEnv one over"
    )


def test_without_a_version_the_command_line_pins_the_current_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CASURO_API_URL", "https://casuro.example")
    monkeypatch.setenv("CASURO_API_KEY", KEY)
    fake = FakeCasuro(launched_version="hash-7")
    out = tmp_path / "tasks"
    assert generate.main(["--episode", EPISODE, "--out", str(out)], transport=fake.transport()) == 0
    assert Task(out / "first-hour-at-the-helpdesk").config.metadata["casuro_version"] == "hash-7"
    compose = yaml.safe_load((out / "first-hour-at-the-helpdesk" / "environment" / "docker-compose.yaml").read_text())
    assert compose["services"]["casuro"]["environment"]["CASURO_VERSION"] == "hash-7"
    assert f"{out / 'first-hour-at-the-helpdesk'}  First hour at the helpdesk, version hash-7" in capsys.readouterr().out


def test_an_episode_named_by_its_public_slug_is_pinned_by_its_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CASURO_API_URL", "https://casuro.example")
    monkeypatch.setenv("CASURO_API_KEY", KEY)
    out = tmp_path / "tasks"
    assert generate.main(["--episode", SLUG, "--out", str(out)], transport=FakeCasuro().transport()) == 0
    folder = out / "first-hour-at-the-helpdesk"
    # The folder is named after the episode's name; the task holds its id, so a rename does not break it.
    assert Task(folder).config.metadata["casuro_episode"] == EPISODE
    compose = yaml.safe_load((folder / "environment" / "docker-compose.yaml").read_text())
    assert compose["services"]["casuro"]["environment"]["CASURO_EPISODE"] == EPISODE
    assert generate.main(["--episode", "unknown-slug", "--out", str(out)], transport=FakeCasuro().transport()) == 1


def test_a_refused_key_is_named_with_the_address(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("CASURO_API_URL", "https://casuro.example")
    monkeypatch.setenv("CASURO_API_KEY", "csr_wrong")
    assert generate.main(["--episode", EPISODE], transport=FakeCasuro().transport()) == 1
    err = capsys.readouterr().err
    assert "Casuro refused CASURO_API_KEY at https://casuro.example/api/env/v1" in err
    assert "csr_wrong" not in err


def test_a_slug_against_an_api_without_slugs_says_to_use_the_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Production lists no slugs until its slug release; the listed ids are printed instead.
    monkeypatch.setenv("CASURO_API_URL", "https://casuro.example")
    monkeypatch.setenv("CASURO_API_KEY", KEY)
    fake = FakeCasuro()
    fake.slugs = False
    assert generate.main(["--episode", SLUG, "--out", str(tmp_path)], transport=fake.transport()) == 1
    err = capsys.readouterr().err
    assert "lists no public slugs yet: name the episode by its id" in err
    assert f"{EPISODE}  First hour at the helpdesk" in err
    assert generate.main(["--episode", EPISODE, "--out", str(tmp_path)], transport=fake.transport()) == 0


def test_computer_1_can_drive_claude_once_installed() -> None:
    # Harbor's native Claude provider needs the computer-1 extra; without it a trial
    # with `-m anthropic/...` fails with an ImportError after the images are built.
    from harbor.agents.computer_1.providers.base import load_provider, resolve_provider_name

    for model in ("anthropic/claude-haiku-5-5", "anthropic/claude-sonnet-5-5", "openai/gpt-5.4-mini"):
        load_provider(resolve_provider_name(model))
