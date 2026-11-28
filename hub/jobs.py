"""Job records on disk: ~/.hub/jobs/<id>/{meta.json,out.log,exit}."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import ensure_dirs, jobs_dir, worktrees_dir

QUEUED, RUNNING, DONE, FAILED, CANCELLED, LOST = "queued", "running", "done", "failed", "cancelled", "lost"
ACTIVE = (QUEUED, RUNNING)
FINAL = (DONE, FAILED, CANCELLED, LOST)


def new_id() -> str:
    return time.strftime("%m%d-%H%M%S-") + secrets.token_hex(2)


def job_dir(job_id: str) -> Path:
    if not job_id or "/" in job_id or job_id.startswith("."):
        raise ValueError(f"bad job id: {job_id!r}")
    return jobs_dir() / job_id


@contextmanager
def _locked(job_id: str) -> Iterator[None]:
    lock = job_dir(job_id) / ".lock"
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def read(job_id: str) -> dict[str, Any]:
    p = job_dir(job_id) / "meta.json"
    if not p.is_file():
        raise KeyError(f"no such job: {job_id}")
    return json.loads(p.read_text())


def _write(job_id: str, meta: dict[str, Any]) -> None:
    p = job_dir(job_id) / "meta.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=2))
    os.replace(tmp, p)


def update(job_id: str, **fields: Any) -> dict[str, Any]:
    with _locked(job_id):
        meta = read(job_id)
        meta.update(fields)
        _write(job_id, meta)
        return meta


def transition(job_id: str, frm: tuple[str, ...], **fields: Any) -> dict[str, Any] | None:
    """Update only if the current state is in `frm`. Returns new meta, or None if skipped."""
    with _locked(job_id):
        meta = read(job_id)
        if meta["state"] not in frm:
            return None
        meta.update(fields)
        _write(job_id, meta)
        return meta


def _git(*args: str, cwd: str | Path) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout.strip()


def create(agent: str, task: str, repo: str | None = None, base: str | None = None, source: str = "cli") -> dict[str, Any]:
    """Create a queued job. With `repo`, makes a git worktree on branch hub/<id>."""
    ensure_dirs()
    job_id = new_id()
    d = job_dir(job_id)
    d.mkdir(parents=True)
    branch = None
    repo_path = None
    if repo:
        repo_path = str(Path(repo).expanduser().resolve())
        top = _git("rev-parse", "--show-toplevel", cwd=repo_path)
        repo_path = top
        branch = f"hub/{job_id}"
        cwd = worktrees_dir() / job_id
        try:
            _git("worktree", "add", "-b", branch, str(cwd), base or "HEAD", cwd=repo_path)
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise
    else:
        cwd = d / "work"
        cwd.mkdir()
    meta = {
        "id": job_id,
        "agent": agent,
        "task": task,
        "repo": repo_path,
        "branch": branch,
        "cwd": str(cwd),
        "state": QUEUED,
        "source": source,
        "created": time.time(),
        "started": None,
        "finished": None,
        "exit_code": None,
        "pid": None,
        "backend": None,
        "error": None,
        "commit": None,
    }
    _write(job_id, meta)
    (d / "out.log").touch()
    return meta


def all_jobs() -> list[dict[str, Any]]:
    if not jobs_dir().is_dir():
        return []
    out = []
    for d in jobs_dir().iterdir():
        if (d / "meta.json").is_file():
            try:
                out.append(json.loads((d / "meta.json").read_text()))
            except json.JSONDecodeError:
                continue
    return sorted(out, key=lambda m: m["created"])


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reap_lost() -> list[str]:
    """Mark running jobs whose worker process vanished without writing an exit code."""
    lost = []
    for m in all_jobs():
        if m["state"] != RUNNING:
            continue
        # A worker that is still starting has no pid yet; give it a grace period.
        if not m.get("pid") and time.time() - (m.get("started") or 0) < 30:
            continue
        if not pid_alive(m.get("pid")):
            if transition(m["id"], (RUNNING,), state=LOST, finished=time.time(),
                          error="worker process exited without recording a result"):
                lost.append(m["id"])
    return lost


def log_tail(job_id: str, lines: int = 200) -> str:
    p = job_dir(job_id) / "out.log"
    if not p.is_file():
        return ""
    data = p.read_text(errors="replace").splitlines()
    return "\n".join(data[-lines:]) if lines > 0 else "\n".join(data)


def remove_worktree(job_id: str) -> None:
    """Remove the job's worktree directory. The hub/<id> branch is kept."""
    m = read(job_id)
    if m.get("repo") and m.get("cwd") and Path(m["cwd"]).exists():
        _git("worktree", "remove", "--force", m["cwd"], cwd=m["repo"])
