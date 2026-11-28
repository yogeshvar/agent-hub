"""Launch a job's worker process, in tmux (attachable) or as a plain detached subprocess."""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys

from . import jobs
from .config import backend


def tmux_session(job_id: str) -> str:
    return f"hub-{job_id}"


def worker_argv(job_id: str) -> list[str]:
    return [sys.executable, "-m", "hub.worker", job_id]


def _env() -> dict[str, str]:
    env = dict(os.environ)
    # Make sure the worker can import this package even when not installed.
    pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env["PYTHONPATH"] = pkg_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def launch(job_id: str) -> None:
    meta = jobs.read(job_id)
    b = backend()
    argv = worker_argv(job_id)
    if b == "tmux":
        cmd = " ".join(shlex.quote(a) for a in argv)
        # Keep the pane open briefly after exit so `hub attach` can see the end.
        shell = f"{cmd}; echo; echo '[hub] job finished - press enter'; read -t 600 _"
        env_args: list[str] = []
        # A tmux server keeps the environment it started with, so pass what workers need.
        for k in ("PATH", "PYTHONPATH", "HUB_HOME", "HUB_CONFIG", "HUB_AGENTS_HOME", "HUB_BACKEND"):
            v = _env().get(k)
            if v:
                env_args += ["-e", f"{k}={v}"]
        r = subprocess.run(
            ["tmux", "new-session", "-d", "-s", tmux_session(job_id), "-c", meta["cwd"],
             *env_args, "sh", "-c", shell],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise RuntimeError(f"tmux failed: {r.stderr.strip()}")
    else:
        subprocess.Popen(
            argv, cwd=meta["cwd"], env=_env(), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    jobs.update(job_id, backend=b)


def cancel(job_id: str) -> bool:
    """Ask a job to stop. Returns True if it was active."""
    meta = jobs.transition(job_id, jobs.ACTIVE, state=jobs.CANCELLED)
    if meta is None:
        return False
    pid = meta.get("pid")
    if pid and jobs.pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)  # worker forwards to the agent's process group
        except ProcessLookupError:
            pass
    if meta.get("backend") == "tmux":
        subprocess.run(["tmux", "kill-session", "-t", tmux_session(job_id) + "-agent"], capture_output=True)
    return True
