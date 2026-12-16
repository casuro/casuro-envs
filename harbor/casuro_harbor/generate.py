"""Writes a Harbor task folder for a Casuro episode, pinned to its current version.

    export CASURO_API_KEY=...   # CASURO_API_URL overrides https://app.casuro.ai/api/env/v1
    casuro-harbor-generate --episode <episode id or slug> --out tasks

reads GET /api/env/v1/episodes once and writes tasks/<the episode's name, slugified>/:

    instruction.md                 the address to open, and the episode's goal
    task.toml                      pins, timeouts, the collect hook, the sidecar's artifacts
    environment/Dockerfile         the agent's container (a desktop with Chromium by default)
    environment/docker-compose.yaml   main + the casuro sidecar, which alone gets the key
    environment/sidecar/           the sidecar's code and image
    tests/test.sh                  asks the sidecar for the reward

Nothing in the folder holds the key: the sidecar takes CASURO_API_KEY (and
CASURO_API_URL, if set) from the shell that runs `harbor run`.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "template"
#: The sidecar's image: its Dockerfile, its server and the API client, copied whole into each task.
SIDECAR = HERE / "sidecar"
SIDECAR_FILES = ("Dockerfile", "sidecar.py", "casuro_api.py")
#: The OpenEnv adapter's client, kept here as a copy so this package installs on its own.
#: The tests hold the two copies byte for byte the same.
API_CLIENT = SIDECAR / "casuro_api.py"


def _load_api_client() -> ModuleType:
    """The sidecar's API client as the module `casuro_api`, the name the sidecar imports it by."""
    if "casuro_api" not in sys.modules:
        spec = importlib.util.spec_from_file_location("casuro_api", API_CLIENT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules["casuro_api"] = module
        spec.loader.exec_module(module)
    return sys.modules["casuro_api"]


if TYPE_CHECKING:
    from casuro_api import CasuroApi, CasuroApiError, Episode, api_address, find_episode
else:
    _client = _load_api_client()
    CasuroApi = _client.CasuroApi
    api_address = _client.api_address
    CasuroApiError = _client.CasuroApiError
    Episode = _client.Episode
    find_episode = _client.find_episode

# The run's minutes are the episode's own clock; this covers the browser starting and the page loading.
AGENT_MARGIN_S = 300
HANDIN_GRACE_S = 10
VERIFIER_MARGIN_S = 120
BROWSERS = ("desktop", "none")
RESOURCES = {"desktop": (2, 4096), "none": (1, 512)}


@dataclass
class Options:
    #: The org part of the task's `org/name`, the owner it is published under.
    org: str = "casuro"
    #: `desktop`: Chromium and a desktop for computer-1; `none`: curl only.
    browser: str = "desktop"
    #: Hosts the agent's container may reach. Empty: no limit (network_mode public).
    allowed_hosts: list[str] = field(default_factory=list)
    evaluators: list[str] | None = None
    label: str = "Harbor"
    score_timeout_s: int = 900


def slugify(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    return slug or "episode"


def goal_text(episode: Episode) -> str:
    lines = [episode.headline] if episode.headline else []
    lines += [f"- {fact}" for fact in episode.facts]
    return "\n".join(lines) or "Do the work the page sets out."


def render(text: str, values: dict[str, str]) -> str:
    """Fills every {{key}} in one pass, so a value is never read as a placeholder."""
    missing = sorted(set(re.findall(r"\{\{(\w+)\}\}", text)) - set(values))
    if missing:
        raise KeyError(f"Template placeholders without a value: {missing}")
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], text)


def quoted(value: str) -> str:
    """A string as a TOML basic string or a YAML double-quoted scalar (both read JSON's escapes)."""
    return json.dumps(value, ensure_ascii=False)


def generate(episode: Episode, out: Path, options: Options | None = None, *, force: bool = False) -> Path:
    """Writes the task folder for `episode` at the version it carries; returns the folder.

    The task names the episode by its id, however the caller named it, so a rename does not break it."""
    options = options or Options()
    if options.browser not in BROWSERS:
        raise ValueError(f"browser must be one of {BROWSERS}")
    slug = slugify(episode.name)
    folder = out / slug
    if folder.exists():
        if not force:
            raise FileExistsError(f"{folder} exists; pass --force to replace it")
        shutil.rmtree(folder)

    minutes = max(episode.minutes, 0)
    agent_timeout_s = minutes * 60 + AGENT_MARGIN_S if minutes else 3600
    verifier_timeout_s = HANDIN_GRACE_S + options.score_timeout_s + VERIFIER_MARGIN_S
    cpus, memory_mb = RESOURCES[options.browser]
    hosts = list(dict.fromkeys(["casuro", *options.allowed_hosts])) if options.allowed_hosts else []
    criteria = ", ".join(quoted(str(c.get("id"))) for c in episode.criteria)
    values = {
        "name": episode.name,
        "minutes": str(minutes),
        "goal": goal_text(episode),
        "raw_episode": episode.id,
        "raw_version": episode.version,
        "episode": quoted(episode.id),
        "version": quoted(episode.version),
        "task_name": quoted(f"{options.org}/{slug}"),
        "description": quoted(f"Casuro episode: {episode.name}. Work in a simulated workplace in the browser and hand in."),
        "criteria": criteria,
        "agent_timeout_sec": f"{agent_timeout_s:.1f}",
        "verifier_timeout_sec": f"{verifier_timeout_s:.1f}",
        "verifier_wait_s": str(verifier_timeout_s - 30),
        "cpus": str(cpus),
        "memory_mb": str(memory_mb),
        "network_mode": quoted("allowlist" if hosts else "public"),
        "allowed_hosts": ("\nallowed_hosts = [" + ", ".join(quoted(h) for h in hosts) + "]") if hosts else "",
        "label": quoted(options.label),
        "evaluators": quoted(",".join(options.evaluators or [])),
        "score_timeout_s": quoted(str(options.score_timeout_s)),
    }

    (folder / "environment" / "sidecar").mkdir(parents=True)
    (folder / "tests").mkdir()
    for name in ("instruction.md", "task.toml", "environment/docker-compose.yaml", "tests/test.sh"):
        (folder / name).write_text(render((TEMPLATE / name).read_text(), values))
    (folder / "tests" / "test.sh").chmod(0o755)
    dockerfile = "Dockerfile.desktop" if options.browser == "desktop" else "Dockerfile.minimal"
    shutil.copyfile(TEMPLATE / "environment" / dockerfile, folder / "environment" / "Dockerfile")
    for name in SIDECAR_FILES:
        shutil.copyfile(SIDECAR / name, folder / "environment" / "sidecar" / name)
    return folder


def main(argv: list[str] | None = None, transport: Any = None) -> int:
    parser = argparse.ArgumentParser(
        prog="casuro-harbor-generate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--episode", action="append", required=True, help="an episode's id from GET /episodes, or its public slug; repeatable"
    )
    parser.add_argument("--version", help="refuse unless the episode's current version is this one (default: take it)")
    parser.add_argument("--out", type=Path, default=Path("tasks"))
    parser.add_argument("--org", default="casuro", help="the org of the task's org/name (default casuro)")
    parser.add_argument(
        "--browser",
        choices=BROWSERS,
        default="desktop",
        help="desktop: Chromium for computer-1; none: no browser in the agent's container",
    )
    parser.add_argument(
        "--allowed-host", action="append", default=[], help="limit the agent's network to these hosts; repeatable"
    )
    parser.add_argument("--evaluators", help="comma separated, e.g. basic_checks to skip the judge and its cost")
    parser.add_argument("--label", default="Harbor", help="each run's name on Casuro")
    parser.add_argument("--score-timeout", type=int, default=900, help="seconds to wait for a score")
    parser.add_argument("--force", action="store_true", help="replace a task folder that exists")
    args = parser.parse_args(argv)

    try:
        api = CasuroApi(
            os.environ.get("CASURO_API_URL", "").strip(), os.environ.get("CASURO_API_KEY", "").strip(), transport=transport
        )
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        listed = api.episodes()
    except CasuroApiError as error:
        address = api_address(os.environ.get("CASURO_API_URL", ""))
        if error.status == 401:
            print(f"Casuro refused CASURO_API_KEY at {address}: {error.message}", file=sys.stderr)
        else:
            print(f"Could not list episodes at {address}: {error}", file=sys.stderr)
        return 1
    finally:
        api.close()
    options = Options(
        org=args.org,
        browser=args.browser,
        allowed_hosts=args.allowed_host,
        evaluators=[e.strip() for e in args.evaluators.split(",") if e.strip()] if args.evaluators else None,
        label=args.label,
        score_timeout_s=args.score_timeout,
    )
    for pinned in args.episode:
        episode = find_episode(listed, pinned)
        if episode is None:
            print(f"Episode {pinned} is not launched for, or licensed to, this key's organization", file=sys.stderr)
            if listed and not any(e.slug for e in listed):
                # Casuro's API lists slugs only from the release that takes them.
                print("This Casuro lists no public slugs yet: name the episode by its id. Listed:", file=sys.stderr)
                for e in listed:
                    print(f"  {e.id}  {e.name}", file=sys.stderr)
            return 1
        if args.version and episode.version != args.version:
            print(f"Episode {pinned} runs at version {episode.version}, not {args.version}", file=sys.stderr)
            return 1
        folder = generate(episode, args.out, options, force=args.force)
        print(f"{folder}  {episode.name}, version {episode.version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
