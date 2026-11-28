"""MCP server so Claude Code (or any MCP client) can hand work to the other agents.

Register with:  claude mcp add --scope user agent-hub -- uv run --quiet --project <repo> hub-mcp
"""

from __future__ import annotations

import time

from mcp.server.mcpserver import MCPServer

from . import config, jobs, queue, runner, usage

mcp = MCPServer("agent-hub")


def _summary(m: dict) -> dict:
    return {k: m.get(k) for k in ("id", "agent", "state", "branch", "cwd", "exit_code", "error", "commit")} | {
        "task": m["task"].splitlines()[0][:200]}


@mcp.tool()
def hub_agents() -> list[dict]:
    """List the worker agents and how many jobs each is running / has queued."""
    cfg = config.load()
    all_jobs = jobs.all_jobs()
    out = []
    for a in cfg.agents.values():
        out.append({
            "name": a.name, "mode": a.mode, "max_parallel": a.max_parallel,
            "running": sum(1 for m in all_jobs if m["agent"] == a.name and m["state"] == jobs.RUNNING),
            "queued": sum(1 for m in all_jobs if m["agent"] == a.name and m["state"] == jobs.QUEUED),
        })
    return out


@mcp.tool()
def hub_run(agent: str, task: str, repo: str | None = None, base: str | None = None) -> dict:
    """Start a background job on a worker agent. Returns immediately with the job id.

    agent: one of hub_agents() names (e.g. "grok-a", "grok-b", "opencode", "claude").
    task:  full, self-contained instructions; the worker sees nothing else.
    repo:  optional path to a git repo; the job runs in its own worktree on branch hub/<id>,
           so parallel jobs never touch the same files. Nothing is pushed or merged.
    base:  optional branch/commit to start the worktree from (default HEAD).
    """
    return _summary(queue.submit(agent, task, repo=repo, base=base, source="mcp"))


@mcp.tool()
def hub_status(job_id: str | None = None, include_finished: bool = False) -> list[dict]:
    """Status of one job, or of all active jobs (plus recent finished ones if include_finished)."""
    jobs.reap_lost()
    if job_id:
        return [_summary(jobs.read(job_id))]
    all_jobs = jobs.all_jobs()
    if not include_finished:
        all_jobs = [m for m in all_jobs if m["state"] in jobs.ACTIVE]
    return [_summary(m) for m in all_jobs[-50:]]


@mcp.tool()
def hub_wait(job_ids: list[str], timeout_secs: int = 300) -> list[dict]:
    """Block until all given jobs finish or timeout_secs (max 1800) passes. Returns their status."""
    deadline = time.time() + min(max(timeout_secs, 1), 1800)
    while True:
        jobs.reap_lost()
        metas = [jobs.read(j) for j in job_ids]
        if all(m["state"] in jobs.FINAL for m in metas) or time.time() >= deadline:
            return [_summary(m) for m in metas]
        queue.dispatch()
        time.sleep(3)


@mcp.tool()
def hub_result(job_id: str, tail_lines: int = 200) -> dict:
    """A job's status plus the last tail_lines of its output (0 = all). Use `git diff` on its
    branch (in the source repo) to review code changes."""
    m = jobs.read(job_id)
    return _summary(m) | {"output": jobs.log_tail(job_id, tail_lines)}


@mcp.tool()
def hub_cancel(job_id: str) -> dict:
    """Cancel a queued or running job."""
    ok = runner.cancel(job_id)
    return _summary(jobs.read(job_id)) | {"cancelled": ok}


@mcp.tool()
def hub_usage(only: str | None = None) -> list[dict]:
    """Plan limits (percent used, reset time) and recent token/cost totals per subscription,
    plus hub job counts. Use it to pick a worker with headroom. `only` = one agent name."""
    return usage.collect(only=only)


def main() -> None:
    config.ensure_dirs()
    mcp.run()


if __name__ == "__main__":
    main()
