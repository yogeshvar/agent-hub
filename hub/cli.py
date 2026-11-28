"""`hub` command line."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

from . import config, inbox, isolate, jobs, queue, runner, usage, web

HEADLESS_HINTS = re.compile(
    r"(-p\b|--prompt\b|--print\b|--headless\b|--non-interactive\b|--no-interactive\b|"
    r"--message\b|--query\b|--yes\b|\bexec\b|\brun\b)", re.I)


def _fmt_row(m: dict) -> str:
    age = int(time.time() - m["created"])
    age_s = f"{age}s" if age < 120 else f"{age // 60}m" if age < 7200 else f"{age // 3600}h"
    task = m["task"].splitlines()[0][:50]
    return f"{m['id']:<18} {m['agent']:<10} {m['state']:<10} {age_s:>5}  {task}"


def cmd_run(a: argparse.Namespace) -> int:
    task = a.task if a.task != "-" else sys.stdin.read()
    m = queue.submit(a.agent, task, repo=a.repo, base=a.base)
    print(m["id"] if a.quiet else f"{m['id']}  {m['agent']}  {m['state']}  {m.get('branch') or m['cwd']}")
    if a.wait:
        while jobs.read(m["id"])["state"] in jobs.ACTIVE:
            time.sleep(2)
            queue.dispatch()
        m = jobs.read(m["id"])
        print(jobs.log_tail(m["id"], 0))
        return 0 if m["state"] == jobs.DONE else 1
    return 0


def cmd_ls(a: argparse.Namespace) -> int:
    jobs.reap_lost()
    rows = jobs.all_jobs()
    if not a.all:
        rows = [m for m in rows if m["state"] in jobs.ACTIVE or time.time() - m["created"] < 86400]
    if a.json:
        print(json.dumps(rows, indent=2))
        return 0
    print(f"{'ID':<18} {'AGENT':<10} {'STATE':<10} {'AGE':>5}  TASK")
    for m in rows[-a.limit:]:
        print(_fmt_row(m))
    return 0


def cmd_show(a: argparse.Namespace) -> int:
    print(json.dumps(jobs.read(a.id), indent=2))
    return 0


def cmd_log(a: argparse.Namespace) -> int:
    path = jobs.job_dir(a.id) / "out.log"
    if not a.follow:
        print(jobs.log_tail(a.id, a.lines))
        return 0
    with open(path, errors="replace") as fh:
        while True:
            chunk = fh.read()
            if chunk:
                sys.stdout.write(chunk)
                sys.stdout.flush()
            elif jobs.read(a.id)["state"] not in jobs.ACTIVE:
                return 0
            else:
                time.sleep(1)


def cmd_result(a: argparse.Namespace) -> int:
    m = jobs.read(a.id)
    print(f"# {m['id']} {m['agent']} {m['state']} exit={m['exit_code']}")
    if m.get("branch"):
        print(f"# branch {m['branch']} in {m['repo']}  (review: git -C {m['repo']} diff HEAD...{m['branch']})")
    if m.get("error"):
        print(f"# error: {m['error']}")
    print(jobs.log_tail(a.id, a.lines))
    return 0


def cmd_attach(a: argparse.Namespace) -> int:
    m = jobs.read(a.id)
    if m.get("backend") != "tmux":
        print("job was not started in tmux; use `hub log -f`", file=sys.stderr)
        return 1
    agent = config.load().agents.get(m["agent"])
    sess = runner.tmux_session(a.id) + ("-agent" if agent and agent.mode == "tmux-keys" else "")
    os.execvp("tmux", ["tmux", "attach", "-t", sess])


def cmd_kill(a: argparse.Namespace) -> int:
    ok = runner.cancel(a.id)
    print("cancelled" if ok else f"not active ({jobs.read(a.id)['state']})")
    return 0 if ok else 1


def cmd_clean(a: argparse.Namespace) -> int:
    targets = [a.id] if a.id else [m["id"] for m in jobs.all_jobs() if m["state"] in jobs.FINAL]
    for j in targets:
        m = jobs.read(j)
        if m["state"] in jobs.ACTIVE:
            print(f"{j}: still {m['state']}, skipped")
            continue
        try:
            jobs.remove_worktree(j)
            print(f"{j}: worktree removed" + (f" (branch {m['branch']} kept)" if m.get("branch") else ""))
        except Exception as e:  # noqa: BLE001
            print(f"{j}: {e}")
    return 0


def cmd_agents(a: argparse.Namespace) -> int:
    cfg = config.load()
    print(f"# {cfg.path}")
    for ag in cfg.agents.values():
        iso = ag.isolate if not ag.config_env else f"{ag.config_env}"
        print(f"{ag.name:<10} {ag.mode:<10} max={ag.max_parallel}  isolate={iso:<8} {' '.join(ag.cmd)}")
    return 0


def cmd_usage(a: argparse.Namespace) -> int:
    rows = usage.collect(only=a.only)
    if a.json:
        print(json.dumps(rows, indent=2))
    else:
        usage.print_table(rows)
    return 0


def cmd_doctor(a: argparse.Namespace) -> int:
    cfg = config.load()
    print(f"config:  {cfg.path}")
    print(f"hub:     {config.hub_home()}   backend: {config.backend()}")
    for tool in ("git", "tmux", "notify-send", "tailscale"):
        print(f"{tool + ':':<9}{shutil.which(tool) or 'MISSING'}")
    problems = 0
    for ag in cfg.agents.values():
        print(f"\n== {ag.name} ({ag.mode}, isolate={ag.isolate}{', ' + ag.config_env if ag.config_env else ''})")
        exe = shutil.which(ag.cmd[0])
        if not exe:
            print(f"  ✗ '{ag.cmd[0]}' not on PATH")
            problems += 1
            continue
        print(f"  ✓ {exe}")
        env = isolate.env_for(ag)
        try:
            h = subprocess.run([exe, "--help"], capture_output=True, text=True, timeout=20, env=env, stdin=subprocess.DEVNULL)
            help_text = h.stdout + h.stderr
        except subprocess.TimeoutExpired:
            help_text = ""
            print("  ? `--help` timed out (CLI may be interactive-only)")
        hits = [ln.strip() for ln in help_text.splitlines() if HEADLESS_HINTS.search(ln)][:8]
        flags_in_cmd = [x for x in ag.cmd[1:] if x.startswith("-") or x in ("run", "exec")]
        missing = [f for f in flags_in_cmd if f not in help_text]
        if help_text and missing and ag.mode == "headless":
            problems += 1
            print(f"  ✗ cmd uses {missing} but `{ag.cmd[0]} --help` does not mention them")
        elif help_text:
            print("  ✓ cmd flags appear in --help")
        if hits:
            print("  help lines that look like non-interactive options:")
            for ln in hits:
                print(f"      {ln[:110]}")
        if ag.isolate == "home" or ag.config_env:
            d = isolate.agent_dir(ag)
            state = "has login state" if isolate.has_state(ag) else "EMPTY - run `hub login " + ag.name + "`"
            print(f"  {'✓' if isolate.has_state(ag) else '✗'} {d}: {state}")
            if not isolate.has_state(ag):
                problems += 1
    print(f"\n{problems} problem(s)" if problems else "\nall good")
    return 1 if problems else 0


def cmd_login(a: argparse.Namespace) -> int:
    ag = config.load().get(a.agent)
    argv = ag.login_cmd or [ag.cmd[0]]
    env = isolate.env_for(ag)
    if ag.isolate == "home":
        print(f"[hub] HOME={env['HOME']} - sign in with the account for '{ag.name}', then exit the CLI.")
    elif ag.config_env:
        print(f"[hub] {ag.config_env}={env[ag.config_env]}")
    exe = shutil.which(argv[0], path=env.get("PATH"))
    if not exe:
        print(f"'{argv[0]}' not on PATH", file=sys.stderr)
        return 127
    os.execvpe(exe, argv, env)


def cmd_daemon(a: argparse.Namespace) -> int:
    config.ensure_dirs()
    srv = web.serve(a.port, a.host) if a.port else None
    print(f"[hubd] watching {config.inbox_dir()}" + (f", status on http://{a.host}:{a.port}" if srv else ""), flush=True)
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__("flag", True))
    signal.signal(signal.SIGINT, lambda *_: stop.__setitem__("flag", True))
    while not stop["flag"]:
        try:
            for j in inbox.scan():
                print(f"[hubd] inbox -> {j}", flush=True)
            for j in queue.dispatch():
                print(f"[hubd] started {j}", flush=True)
        except Exception as e:  # noqa: BLE001 - keep the daemon alive
            print(f"[hubd] error: {e}", file=sys.stderr, flush=True)
        time.sleep(a.interval)
    if srv:
        srv.shutdown()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hub", description="Run CLI agents as parallel background workers.")
    s = p.add_subparsers(dest="cmd", required=True)

    r = s.add_parser("run", help="start a job")
    r.add_argument("agent")
    r.add_argument("task", help='task text, or "-" to read from stdin')
    r.add_argument("--repo", help="git repo: job runs in its own worktree on branch hub/<id>")
    r.add_argument("--base", help="branch/commit the worktree starts from (default HEAD)")
    r.add_argument("-w", "--wait", action="store_true", help="wait and print the output")
    r.add_argument("-q", "--quiet", action="store_true", help="print only the job id")
    r.set_defaults(fn=cmd_run)

    ls = s.add_parser("ls", help="list jobs (active + last 24h)")
    ls.add_argument("-a", "--all", action="store_true")
    ls.add_argument("-n", "--limit", type=int, default=50)
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(fn=cmd_ls)

    for name, fn, hlp in (("show", cmd_show, "job metadata"), ("attach", cmd_attach, "attach to a job's tmux session"),
                          ("kill", cmd_kill, "cancel a job")):
        x = s.add_parser(name, help=hlp)
        x.add_argument("id")
        x.set_defaults(fn=fn)

    lg = s.add_parser("log", help="job output")
    lg.add_argument("id")
    lg.add_argument("-f", "--follow", action="store_true")
    lg.add_argument("-n", "--lines", type=int, default=200)
    lg.set_defaults(fn=cmd_log)

    rs = s.add_parser("result", help="status, branch and output of a job")
    rs.add_argument("id")
    rs.add_argument("-n", "--lines", type=int, default=0)
    rs.set_defaults(fn=cmd_result)

    c = s.add_parser("clean", help="remove worktrees of finished jobs (branches are kept)")
    c.add_argument("id", nargs="?")
    c.set_defaults(fn=cmd_clean)

    s.add_parser("agents", help="list configured agents").set_defaults(fn=cmd_agents)
    s.add_parser("doctor", help="check CLIs, flags and logins").set_defaults(fn=cmd_doctor)

    u = s.add_parser("usage", help="plan limits and recent usage for every subscription")
    u.add_argument("--only", help="one agent name (e.g. claude, grok-a) or hermes / jobs")
    u.add_argument("--json", action="store_true")
    u.set_defaults(fn=cmd_usage)

    lo = s.add_parser("login", help="open an agent's CLI in its isolated home to sign in")
    lo.add_argument("agent")
    lo.set_defaults(fn=cmd_login)

    d = s.add_parser("daemon", help="dispatcher + inbox watcher + status page (run by systemd)")
    d.add_argument("--port", type=int, default=int(os.environ.get("HUB_PORT", "8787")), help="0 disables the page")
    d.add_argument("--host", default="127.0.0.1")
    d.add_argument("--interval", type=float, default=2.0)
    d.set_defaults(fn=cmd_daemon)
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return a.fn(a) or 0
    except (KeyError, ValueError, FileNotFoundError, RuntimeError) as e:
        msg = e.args[0] if isinstance(e, KeyError) and e.args else e
        print(f"hub: {msg}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
