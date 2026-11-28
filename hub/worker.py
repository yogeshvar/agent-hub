"""Runs one job: `python -m hub.worker <id>`. Launched by runner.launch, never by hand.

Writes output to out.log (and stdout, so `hub attach` shows it live), records the exit
code, auto-commits leftover changes on the job branch, notifies, and frees the slot.
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config, isolate, jobs, notify, queue


def _prompt(agent: config.Agent, meta: dict) -> str:
    pre = agent.preamble.replace("{cwd}", meta["cwd"]).replace("{branch}", meta.get("branch") or "(none)")
    return pre + meta["task"]


def _run_headless(agent: config.Agent, meta: dict, log: Path) -> int:
    argv = agent.argv(_prompt(agent, meta), meta["cwd"])
    env = isolate.env_for(agent)
    with open(log, "ab", buffering=0) as out:
        out.write(f"[hub] $ {shlex.join(argv[:1])} ... ({agent.name}, {meta['cwd']})\n".encode())
        proc = subprocess.Popen(
            argv, cwd=meta["cwd"], env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
        )
        jobs.update(meta["id"], agent_pid=proc.pid)

        def _term(_sig, _frm):
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

        signal.signal(signal.SIGTERM, _term)
        signal.signal(signal.SIGHUP, _term)
        assert proc.stdout is not None
        for chunk in iter(lambda: proc.stdout.read1(4096), b""):
            out.write(chunk)
            try:
                sys.stdout.buffer.write(chunk)
                sys.stdout.flush()
            except (BrokenPipeError, ValueError):
                pass
        return proc.wait()


def _tmux(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["tmux", *args], capture_output=True, text=True)


def _run_tmux_keys(agent: config.Agent, meta: dict, log: Path) -> int:
    """Interactive fallback: start the CLI in its own tmux session, type the task, and
    finish once the screen has not changed for `idle_secs`. Heuristic by nature."""
    sess = f"hub-{meta['id']}-agent"
    env = isolate.env_for(agent)
    env_args = []
    for k in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "PATH",
              *(agent.env.keys()), *([agent.config_env] if agent.config_env else [])):
        if env.get(k):
            env_args += ["-e", f"{k}={env[k]}"]
    argv = [a for a in agent.argv("", meta["cwd"]) if a != ""]
    r = _tmux("new-session", "-d", "-s", sess, "-x", "220", "-y", "60", "-c", meta["cwd"], *env_args, *argv)
    if r.returncode != 0:
        log.write_text(f"[hub] tmux failed: {r.stderr}\n")
        return 127
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__("flag", True))
    time.sleep(agent.startup_secs)
    _tmux("send-keys", "-t", sess, "-l", _prompt(agent, meta).replace("\n", " "))
    _tmux("send-keys", "-t", sess, "Enter")
    last, last_change = "", time.time()
    while not stop["flag"]:
        time.sleep(5)
        cap = _tmux("capture-pane", "-p", "-t", sess, "-S", "-5000")
        if cap.returncode != 0:  # the CLI exited and the session closed
            break
        if cap.stdout != last:
            last, last_change = cap.stdout, time.time()
            log.write_text(last)
        elif time.time() - last_change > agent.idle_secs:
            break
    _tmux("kill-session", "-t", sess)
    return 143 if stop["flag"] else 0


def _auto_commit(meta: dict) -> str | None:
    if not meta.get("branch"):
        return None
    cwd = meta["cwd"]
    st = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, capture_output=True, text=True)
    if st.returncode != 0 or not st.stdout.strip():
        return None
    subprocess.run(["git", "add", "-A"], cwd=cwd, capture_output=True)
    msg = f"hub {meta['id']} ({meta['agent']}): {meta['task'].splitlines()[0][:60]}"
    c = subprocess.run(["git", "commit", "-m", msg, "--no-verify"], cwd=cwd, capture_output=True, text=True)
    if c.returncode != 0:
        return None
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True).stdout.strip()


def main(job_id: str) -> int:
    meta = jobs.update(job_id, pid=os.getpid())
    if meta["state"] != jobs.RUNNING:  # cancelled before we got here
        return 0
    log = jobs.job_dir(job_id) / "out.log"
    cfg = config.load()
    try:
        agent = cfg.get(meta["agent"])
        runner = _run_tmux_keys if agent.mode == "tmux-keys" else _run_headless
        code = runner(agent, meta, log)
        error = None
    except FileNotFoundError as e:
        code, error = 127, f"command not found: {e.filename}"
    except Exception as e:  # noqa: BLE001 - record anything as the job's error
        code, error = 1, f"{type(e).__name__}: {e}"
    if error:
        with open(log, "a") as fh:
            fh.write(f"\n[hub] error: {error}\n")

    commit = None
    try:
        if cfg.agents.get(meta["agent"]) and cfg.agents[meta["agent"]].auto_commit:
            commit = _auto_commit(meta)
    except Exception:  # noqa: BLE001
        pass

    (jobs.job_dir(job_id) / "exit").write_text(str(code))
    state = jobs.DONE if code == 0 else jobs.FAILED
    final = jobs.transition(job_id, (jobs.RUNNING,), state=state, exit_code=code,
                            finished=time.time(), error=error, commit=commit)
    if final is None:  # cancelled meanwhile: keep CANCELLED but record the details
        final = jobs.update(job_id, exit_code=code, finished=time.time(), commit=commit)
    notify.job_finished(final)
    try:
        queue.dispatch()  # our slot is free now
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
