"""Paths and agents.toml loading."""

from __future__ import annotations

import os
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent

MODES = ("headless", "tmux-keys")
ISOLATE = ("none", "home")


def hub_home() -> Path:
    return Path(os.environ.get("HUB_HOME", Path.home() / ".hub")).expanduser()


def agents_home() -> Path:
    return Path(os.environ.get("HUB_AGENTS_HOME", Path.home() / ".agents")).expanduser()


def jobs_dir() -> Path:
    return hub_home() / "jobs"


def worktrees_dir() -> Path:
    return hub_home() / "worktrees"


def inbox_dir() -> Path:
    return hub_home() / "inbox"


def ensure_dirs() -> None:
    for d in (jobs_dir(), worktrees_dir(), inbox_dir(), inbox_dir() / ".done", inbox_dir() / ".failed"):
        d.mkdir(parents=True, exist_ok=True)


def config_path() -> Path:
    """First existing of: $HUB_CONFIG, ~/.config/agent-hub/agents.toml, <repo>/agents.toml."""
    candidates = []
    if os.environ.get("HUB_CONFIG"):
        candidates.append(Path(os.environ["HUB_CONFIG"]).expanduser())
    candidates.append(Path.home() / ".config" / "agent-hub" / "agents.toml")
    candidates.append(REPO_DIR / "agents.toml")
    for c in candidates:
        if c.is_file():
            return c
    raise FileNotFoundError("no agents.toml found (looked in: " + ", ".join(map(str, candidates)) + ")")


def backend() -> str:
    """How job workers are launched: 'tmux' (attachable) or 'subprocess'."""
    b = os.environ.get("HUB_BACKEND")
    if b:
        return b
    return "tmux" if shutil.which("tmux") else "subprocess"


@dataclass
class Agent:
    name: str
    cmd: list[str]
    mode: str = "headless"
    isolate: str = "none"
    config_env: str | None = None
    login_cmd: list[str] | None = None
    max_parallel: int = 2
    auto_commit: bool = True
    preamble: str = ""
    startup_secs: float = 8.0
    idle_secs: float = 90.0
    env: dict[str, str] = field(default_factory=dict)

    def argv(self, prompt: str, cwd: str) -> list[str]:
        return [a.replace("{prompt}", prompt).replace("{cwd}", cwd) for a in self.cmd]


@dataclass
class Config:
    path: Path
    agents: dict[str, Agent]

    def get(self, name: str) -> Agent:
        if name not in self.agents:
            raise KeyError(f"unknown agent '{name}' (known: {', '.join(self.agents)})")
        return self.agents[name]


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    data = tomllib.loads(path.read_text())
    defaults = data.get("defaults", {})
    agents: dict[str, Agent] = {}
    for name, raw in data.get("agents", {}).items():
        merged = {**defaults, **raw}
        cmd = merged.get("cmd")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) for a in cmd):
            raise ValueError(f"agents.{name}.cmd must be a non-empty list of strings")
        mode = merged.get("mode", "headless")
        if mode not in MODES:
            raise ValueError(f"agents.{name}.mode must be one of {MODES}")
        isolate = merged.get("isolate", "none")
        if isolate not in ISOLATE:
            raise ValueError(f"agents.{name}.isolate must be one of {ISOLATE}")
        agents[name] = Agent(
            name=name,
            cmd=cmd,
            mode=mode,
            isolate=isolate,
            config_env=merged.get("config_env"),
            login_cmd=merged.get("login_cmd"),
            max_parallel=int(merged.get("max_parallel", 2)),
            auto_commit=bool(merged.get("auto_commit", True)),
            preamble=merged.get("preamble", ""),
            startup_secs=float(merged.get("startup_secs", 8.0)),
            idle_secs=float(merged.get("idle_secs", 90.0)),
            env={k: str(v) for k, v in merged.get("env", {}).items()},
        )
    if not agents:
        raise ValueError(f"{path}: no [agents.*] defined")
    return Config(path=path, agents=agents)
