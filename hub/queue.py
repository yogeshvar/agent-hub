"""Start queued jobs while respecting each agent's max_parallel."""

from __future__ import annotations

import fcntl
import time
from collections import Counter

from . import config, jobs, runner


def dispatch() -> list[str]:
    """Start as many queued jobs as free slots allow. Safe to call from many processes."""
    config.ensure_dirs()
    lock = config.hub_home() / "dispatch.lock"
    started: list[str] = []
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            jobs.reap_lost()
            cfg = config.load()
            all_jobs = jobs.all_jobs()
            running = Counter(m["agent"] for m in all_jobs if m["state"] == jobs.RUNNING)
            for m in all_jobs:
                if m["state"] != jobs.QUEUED:
                    continue
                agent = cfg.agents.get(m["agent"])
                if agent is None:
                    jobs.transition(m["id"], (jobs.QUEUED,), state=jobs.FAILED, finished=time.time(),
                                    error=f"agent '{m['agent']}' is not in {cfg.path}")
                    continue
                if running[m["agent"]] >= agent.max_parallel:
                    continue
                if not jobs.transition(m["id"], (jobs.QUEUED,), state=jobs.RUNNING, started=time.time()):
                    continue
                try:
                    runner.launch(m["id"])
                except Exception as e:  # noqa: BLE001
                    jobs.update(m["id"], state=jobs.FAILED, finished=time.time(), error=str(e))
                    continue
                running[m["agent"]] += 1
                started.append(m["id"])
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
    return started


def submit(agent: str, task: str, repo: str | None = None, base: str | None = None, source: str = "cli") -> dict:
    """Validate, create, and try to start a job. Returns its meta."""
    cfg = config.load()
    cfg.get(agent)  # raises KeyError for unknown agents
    if not task.strip():
        raise ValueError("task is empty")
    meta = jobs.create(agent, task, repo=repo, base=base, source=source)
    dispatch()
    return jobs.read(meta["id"])
