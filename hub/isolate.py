"""Per-account isolation so two logins of the same CLI don't overwrite each other."""

from __future__ import annotations

import os
from pathlib import Path

from .config import Agent, agents_home

# Things from your real home that every isolated worker still needs.
SHARED = [".gitconfig", ".ssh", ".config/git", ".local/bin", ".npmrc", ".bun", ".nvm", ".cargo"]


def agent_dir(agent: Agent) -> Path:
    return agents_home() / agent.name


def prepare_home(agent: Agent) -> Path:
    """Create ~/.agents/<name> and link shared dotfiles in. Never overwrites existing entries."""
    real = Path.home()
    home = agent_dir(agent)
    home.mkdir(parents=True, exist_ok=True)
    for rel in SHARED:
        src = real / rel
        dst = home / rel
        if src.exists() and not dst.exists() and not dst.is_symlink():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(src)
    return home


def env_for(agent: Agent) -> dict[str, str]:
    """Environment for running this agent (a copy of os.environ plus isolation overrides)."""
    env = dict(os.environ)
    env.update(agent.env)
    if agent.isolate == "home":
        home = prepare_home(agent)
        env["HOME"] = str(home)
        env["XDG_CONFIG_HOME"] = str(home / ".config")
        env["XDG_DATA_HOME"] = str(home / ".local" / "share")
        env["XDG_STATE_HOME"] = str(home / ".local" / "state")
        env["XDG_CACHE_HOME"] = str(home / ".cache")
    elif agent.config_env:
        d = agent_dir(agent)
        d.mkdir(parents=True, exist_ok=True)
        env[agent.config_env] = str(d)
    return env


def has_state(agent: Agent) -> bool:
    """True if the isolated dir holds anything besides our shared links (a hint it's logged in)."""
    if agent.isolate == "none" and not agent.config_env:
        return True
    d = agent_dir(agent)
    if not d.is_dir():
        return False
    # os.walk does not descend into symlinked dirs; skip symlinked files too.
    for root, _dirs, files in os.walk(d, followlinks=False):
        for f in files:
            if not os.path.islink(os.path.join(root, f)):
                return True
    return False
