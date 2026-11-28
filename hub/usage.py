"""`hub usage`: plan limits and recent usage for every subscription, read from each official CLI.

Nothing here reads or copies credentials: every number comes from a command the CLI itself offers
(`claude -p /usage`, `grok usage`, `opencode stats`, `hermes auth list`) or from hub's own job records.
Each probe returns a row dict; a probe that fails or times out becomes an "error" row instead of
breaking the table.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import config, isolate, jobs

WARN_AT = 80.0
FIVE_H = 5 * 3600
SEVEN_D = 7 * 86400
GROK_SESSION_CAP = 40  # newest sessions per Grok account to total up
GROK_ROUTE_MISSING = "can't show your plan's usage here"

Row = dict[str, Any]


def _row(name: str, kind: str, status: str = "ok", limits: list | None = None,
         spend: dict | None = None, note: str = "") -> Row:
    return {"name": name, "kind": kind, "status": status, "limits": limits or [],
            "spend": spend or {}, "note": note}


def _run(argv: list[str], env: dict | None = None, timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout,
                          cwd=str(Path.home()), stdin=subprocess.DEVNULL)


def _iso_epoch(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value) / (1000 if value > 1e12 else 1)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _status_for(limits: list[dict]) -> str:
    worst = max((lim["percent"] for lim in limits if lim.get("percent") is not None), default=None)
    if worst is None:
        return "ok"
    return "limited" if worst >= 100 else "warn" if worst >= WARN_AT else "ok"


# ── Claude Code ─────────────────────────────────────────────────────────────

CLAUDE_LABELS = {"session": "session (5h)", "weekly_all": "weekly (all models)"}


def parse_claude(stdout: str) -> tuple[list[dict], str]:
    """Limits from the `usage_report` that `claude -p /usage --output-format stream-json` attaches."""
    report, text = None, ""
    for line in stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        found = (msg.get("message") or {}).get("usage_report") or msg.get("usage_report")
        if found:
            report = found
        if msg.get("type") == "result" and isinstance(msg.get("result"), str):
            text = msg["result"]
    if not report:
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        raise RuntimeError(first or "no usage report (API-key login, or this Claude Code is too old)")
    rl = report.get("rate_limits") or {}
    limits = [{"label": CLAUDE_LABELS.get(lim.get("kind"), str(lim.get("kind", "limit")).replace("_", " ")),
               "percent": float(lim["percent"]) if lim.get("percent") is not None else None,
               "resets_at": _iso_epoch(lim.get("resets_at"))}
              for lim in rl.get("limits") or []]
    extra = rl.get("extra_usage") or {}
    note = ""
    if extra:
        util = extra.get("utilization")
        state = "on" if extra.get("is_enabled") else "off"
        note = f"extra usage {state}" + (f", {util:.1f}% of monthly cap used" if isinstance(util, (int, float)) else "")
    return limits, note


def probe_claude(name: str, agent: config.Agent) -> Row:
    argv = [agent.cmd[0], "-p", "/usage", "--output-format", "stream-json", "--verbose",
            "--no-session-persistence"]
    p = _run(argv, isolate.env_for(agent), timeout=60)
    limits, note = parse_claude(p.stdout)
    return _row(name, "claude", _status_for(limits), limits, note=note)


# ── Grok ────────────────────────────────────────────────────────────────────

def parse_grok_plan(data: Any) -> list[dict]:
    """Best-effort reading of `grok usage --json` (its shape is not documented yet)."""
    limits: list[dict] = []

    def walk(obj: Any, label: str) -> None:
        if isinstance(obj, list):
            for i, item in enumerate(obj):
                walk(item, label or str(i))
            return
        if not isinstance(obj, dict):
            return
        pct = next((obj[k] for k in ("percent", "usedPercent", "used_percentage", "percentUsed", "utilization")
                    if isinstance(obj.get(k), (int, float))), None)
        if pct is None and isinstance(obj.get("used"), (int, float)) and obj.get("limit"):
            pct = 100.0 * obj["used"] / obj["limit"]
        if pct is not None:
            reset = next((obj[k] for k in ("resetsAt", "resets_at", "resetAt", "reset_at") if k in obj), None)
            lab = str(obj.get("label") or obj.get("name") or obj.get("kind") or obj.get("window") or label or "plan")
            limits.append({"label": lab, "percent": float(pct) * (100 if 0 < pct <= 1 and "utilization" in obj else 1),
                           "resets_at": _iso_epoch(reset)})
            return
        for k, v in obj.items():
            walk(v, k)

    walk(data, "")
    return limits


def grok_sessions(grok_home: Path, since: float) -> list[str]:
    """IDs of sessions updated after `since`, newest first (from each session's summary.json)."""
    found = []
    for summary in grok_home.glob("sessions/*/*/summary.json"):
        try:
            updated = _iso_epoch(json.loads(summary.read_text()).get("updated_at")) or summary.stat().st_mtime
        except (OSError, ValueError):
            continue
        if updated >= since:
            found.append((updated, summary.parent.name))
    return [sid for _, sid in sorted(found, reverse=True)[:GROK_SESSION_CAP]]


def sum_grok_turns(reports: list[dict], now: float) -> dict:
    out = {"5h": {"tokens": 0, "usd": 0.0}, "7d": {"tokens": 0, "usd": 0.0}}
    for rep in reports:
        for turn in rep.get("turns") or []:
            ended = _iso_epoch(turn.get("endedAt")) or 0
            for key, window in (("5h", FIVE_H), ("7d", SEVEN_D)):
                if ended >= now - window:
                    out[key]["tokens"] += int(turn.get("totalTokens") or 0)
                    out[key]["usd"] += (turn.get("costUsdTicks") or 0) / 1e10
    return out


def probe_grok(name: str, agent: config.Agent) -> Row:
    env = isolate.env_for(agent)
    bin_ = agent.cmd[0]
    p = _run([bin_, "usage", "--json"], env, timeout=20)
    if p.returncode == 0:
        try:
            limits = parse_grok_plan(json.loads(p.stdout))
        except ValueError:
            return _row(name, "grok", note=p.stdout.strip().splitlines()[0] if p.stdout.strip() else "")
        if limits:
            return _row(name, "grok", _status_for(limits), limits)
    err = (p.stderr or p.stdout).strip()
    if p.returncode != 0 and GROK_ROUTE_MISSING not in err:
        raise RuntimeError(err.splitlines()[-1] if err else f"grok usage exited {p.returncode}")

    # Plan % isn't available from the shell on this Grok build; total recent sessions instead.
    grok_home = Path(env.get("GROK_HOME") or Path(env["HOME"]) / ".grok")
    now = time.time()
    ids = grok_sessions(grok_home, now - SEVEN_D)

    def one(sid: str) -> dict:
        r = _run([bin_, "usage", sid], env, timeout=20)
        try:
            return json.loads(r.stdout) if r.returncode == 0 else {}
        except ValueError:
            return {}

    with ThreadPoolExecutor(max_workers=6) as pool:
        reports = list(pool.map(one, ids))
    return _row(name, "grok", "ok", spend=sum_grok_turns(reports, now),
                note="plan % only inside grok (/usage) on this build")


# ── OpenCode ────────────────────────────────────────────────────────────────

def parse_opencode_cost(text: str) -> dict:
    vals: dict[str, float] = {}
    for key in ("cost", "input", "output", "reasoning", "cache read", "cache write"):
        m = re.search(rf"^\s*{key}\s+\$?([\d.,]+)\s*([kKmM]?)\s*$", text, re.M)
        if m:
            n = float(m.group(1).replace(",", ""))
            vals[key] = n * {"k": 1e3, "m": 1e6}.get(m.group(2).lower(), 1)
    tokens = sum(vals.get(k, 0) for k in ("input", "output", "reasoning", "cache read", "cache write"))
    return {"tokens": int(tokens), "usd": vals.get("cost", 0.0)}


def probe_opencode(name: str, agent: config.Agent) -> Row:
    env = isolate.env_for(agent)
    spend = {}
    for key, days in (("today", "0"), ("7d", "7")):
        p = _run([agent.cmd[0], "stats", "--days", days, "--cost"], env, timeout=30)
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout).strip().splitlines()[-1:] or ["opencode stats failed"])
        spend[key] = parse_opencode_cost(p.stdout)
    auth = _run([agent.cmd[0], "auth", "list"], env, timeout=20)
    note = "no paid login (free models)" if "No authenticated" in auth.stdout else "has provider logins (see opencode auth list)"
    return _row(name, "opencode", "ok", spend=spend, note=note)


# ── Hermes ──────────────────────────────────────────────────────────────────

LIMITED_WORDS = ("exhausted", "rate-limited", "rate limited", "quota", "billing", "auth-failed")


def parse_hermes_auth(text: str) -> list[dict]:
    """One entry per credential from `hermes auth list`."""
    out, provider = [], None
    for line in text.splitlines():
        head = re.match(r"^(\S+) \((\d+) credentials?\):", line)
        if head:
            provider = head.group(1)
            continue
        cred = re.match(r"^\s+#(\d+)\s+(.*)$", line)
        if cred and provider:
            body = cred.group(2)
            active = body.rstrip().endswith("←")
            left = re.search(r"\(([^()]*left)\)", body)
            limited = any(w in body.lower() for w in LIMITED_WORDS)
            out.append({"provider": provider, "index": int(cred.group(1)), "active": active,
                        "limited": limited, "wait": left.group(1) if left else None})
    return out


def probe_hermes() -> Row:
    p = _run(["hermes", "auth", "list"], timeout=30)
    creds = parse_hermes_auth(p.stdout)
    if not creds:
        return _row("hermes", "hermes", "error", note="no provider logins (run: hermes model)")
    active = [c for c in creds if c["active"]] or creds
    parts = []
    for c in active:
        state = f"limited ({c['wait']})" if c["limited"] and c["wait"] else "limited" if c["limited"] else "ok"
        parts.append(f"{c['provider']} #{c['index']}: {state}")
    status = "limited" if all(c["limited"] for c in active) else "ok"
    return _row("hermes", "hermes", status, note="; ".join(parts))


# ── hub's own job counts ────────────────────────────────────────────────────

def probe_jobs(agent_names: list[str]) -> Row:
    now = time.time()
    rows = jobs.all_jobs()
    per = {}
    for n in agent_names:
        mine = [m for m in rows if m["agent"] == n]
        per[n] = {"running": sum(1 for m in mine if m["state"] == jobs.RUNNING),
                  "5h": sum(1 for m in mine if m["created"] >= now - FIVE_H),
                  "7d": sum(1 for m in mine if m["created"] >= now - SEVEN_D)}
    return _row("jobs", "jobs", "ok", spend=per)


# ── collection ──────────────────────────────────────────────────────────────

PROBES: dict[str, Callable[[str, config.Agent], Row]] = {
    "claude": probe_claude, "grok": probe_grok, "opencode": probe_opencode}


def plan(cfg: config.Config | None = None) -> list[tuple[str, Callable[[], Row]]]:
    """(name, thunk) for every probe this machine needs; agents sharing one login are probed once."""
    cfg = cfg or config.load()
    groups: dict[tuple, list[config.Agent]] = {}
    for a in cfg.agents.values():
        kind = Path(a.cmd[0]).name
        if kind not in PROBES:
            continue
        ident = str(isolate.agent_dir(a)) if a.isolate == "home" or a.config_env else "default"
        groups.setdefault((kind, ident), []).append(a)
    out = []
    for (kind, _), agents in groups.items():
        name = ",".join(a.name for a in agents)
        out.append((name, lambda k=kind, n=name, a=agents[0]: PROBES[k](n, a)))
    if os.environ.get("HUB_USAGE_HERMES", "1") != "0" and shutil.which("hermes"):
        out.append(("hermes", probe_hermes))
    names = list(cfg.agents)
    out.append(("jobs", lambda: probe_jobs(names)))
    return out


def collect(only: str | None = None, cfg: config.Config | None = None) -> list[Row]:
    probes = plan(cfg)
    if only:
        probes = [(n, f) for n, f in probes if only in n.split(",") or only == n]
        if not probes:
            raise ValueError(f"nothing to check for {only!r}")

    def safe(name: str, fn: Callable[[], Row]) -> Row:
        try:
            return fn()
        except subprocess.TimeoutExpired:
            return _row(name, "?", "error", note="timed out")
        except FileNotFoundError as e:
            return _row(name, "?", "error", note=f"not installed: {e.filename}")
        except Exception as e:  # one broken CLI must not hide the others
            return _row(name, "?", "error", note=str(e)[:200])

    with ThreadPoolExecutor(max_workers=max(1, len(probes))) as pool:
        return list(pool.map(lambda p: safe(*p), probes))


# ── formatting ──────────────────────────────────────────────────────────────

def _bar(pct: float, width: int = 10) -> str:
    filled = max(0, min(width, round(pct / 100 * width)))
    return "█" * filled + "░" * (width - filled)


def _when(ts: float | None, now: float) -> str:
    if not ts:
        return ""
    left = ts - now
    if left <= 0:
        return "now"
    if left < 86400:
        h, m = divmod(int(left // 60), 60)
        return f"in {h}h{m:02d}m" if h else f"in {m}m"
    return datetime.fromtimestamp(ts).strftime("%a %-I%p").replace("AM", "am").replace("PM", "pm")


def _tok(n: float) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(int(n))


def format_table(rows: list[Row], color: bool = False) -> str:
    now = time.time()
    paint = {"ok": "32", "warn": "33", "limited": "31", "error": "31"}

    def c(text: str, status: str) -> str:
        return f"\033[{paint[status]}m{text}\033[0m" if color and status in paint else text

    lines = [f"{'AGENT':<16} {'LIMIT':<20} {'USED':<16} RESETS"]
    for r in rows:
        name = r["name"]
        if r["kind"] == "jobs":
            parts = [f"{a} {v['7d']}" + (f" ({v['running']} running)" if v["running"] else "")
                     for a, v in r["spend"].items() if v["7d"] or v["running"]]
            lines.append(f"{'jobs (7d)':<16} " + (" · ".join(parts) or "none"))
            continue
        if r["status"] == "error":
            lines.append(f"{name:<16} {c('error: ' + r['note'], 'error')}")
            continue
        for lim in r["limits"]:
            pct = lim.get("percent")
            used = f"{_bar(pct)} {pct:3.0f}%" if pct is not None else "?"
            lines.append(f"{name:<16} {lim['label']:<20} {c(used, _status_for([lim])):<16} {_when(lim.get('resets_at'), now)}")
            name = ""
        for key, s in r["spend"].items():
            lines.append(f"{name:<16} {key + ' usage':<20} {_tok(s['tokens'])} tok · ${s['usd']:.2f}")
            name = ""
        if r["note"]:
            note = c(r["note"], r["status"]) if r["kind"] == "hermes" else r["note"]
            lines.append(f"{name:<16} {note}")
    return "\n".join(lines)


def print_table(rows: list[Row]) -> None:
    print(format_table(rows, color=sys.stdout.isatty() and not os.environ.get("NO_COLOR")))
