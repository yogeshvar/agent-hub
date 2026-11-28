import json
import os
import subprocess
import time

import pytest

from conftest import wait_final
from hub import config, inbox, jobs, queue, runner, web


def test_config_loads_and_validates(tmp_path):
    cfg = config.load()
    assert {"fake", "slow", "failing", "iso", "missing"} <= set(cfg.agents)
    assert cfg.get("slow").env == {"FAKE_SLEEP": "3"}
    bad = tmp_path / "bad.toml"
    bad.write_text('[agents.x]\ncmd = "not a list"\n')
    with pytest.raises(ValueError):
        config.load(bad)
    with pytest.raises(KeyError):
        cfg.get("nope")


def test_repo_agents_toml_is_valid():
    cfg = config.load(config.REPO_DIR / "agents.toml")
    assert {"claude", "opencode", "grok-a", "grok-b"} <= set(cfg.agents)
    assert cfg.get("grok-b").isolate == "home"
    assert "--dangerously-skip-permissions" not in " ".join(cfg.get("claude").cmd)


def test_job_lifecycle_records_output_and_exit():
    m = queue.submit("fake", "hello world")
    m = wait_final(m["id"])
    assert m["state"] == "done" and m["exit_code"] == 0
    out = jobs.log_tail(m["id"], 0)
    assert "PROMPT=[(none)] hello world" in out  # preamble was applied
    assert (jobs.job_dir(m["id"]) / "exit").read_text() == "0"


def test_failing_job_is_failed():
    m = wait_final(queue.submit("failing", "x")["id"])
    assert m["state"] == "failed" and m["exit_code"] == 3


def test_missing_binary_reports_error():
    m = wait_final(queue.submit("missing", "x")["id"])
    assert m["state"] == "failed" and "command not found" in m["error"]


def test_unknown_agent_and_empty_task_rejected():
    with pytest.raises(KeyError):
        queue.submit("nope", "x")
    with pytest.raises(ValueError):
        queue.submit("fake", "   ")


def test_worktree_branch_and_auto_commit(git_repo):
    m = queue.submit("fake", "make a file", repo=str(git_repo))
    assert m["branch"] == f"hub/{m['id']}"
    m = wait_final(m["id"])
    assert m["state"] == "done" and m["commit"]
    files = subprocess.run(["git", "show", "--name-only", "--format=", m["branch"]], cwd=git_repo,
                           capture_output=True, text=True).stdout.split()
    assert files == ["made-by-agent.txt"]
    # main checkout is untouched
    assert not (git_repo / "made-by-agent.txt").exists()
    jobs.remove_worktree(m["id"])
    assert not os.path.exists(m["cwd"])
    assert subprocess.run(["git", "rev-parse", "--verify", m["branch"]], cwd=git_repo,
                          capture_output=True).returncode == 0  # branch kept


def test_bad_repo_leaves_no_job(tmp_path):
    notrepo = tmp_path / "plain"
    notrepo.mkdir()
    with pytest.raises(RuntimeError):
        queue.submit("fake", "x", repo=str(notrepo))
    assert jobs.all_jobs() == []


def test_queue_respects_max_parallel():
    ids = [queue.submit("slow", f"t{i}")["id"] for i in range(3)]
    states = [jobs.read(i)["state"] for i in ids]
    assert states.count("running") == 2 and states.count("queued") == 1
    # the third starts on its own when a slot frees (worker calls dispatch on exit)
    for i in ids:
        assert wait_final(i, timeout=30)["state"] == "done"


def test_isolated_home(hub_env):
    m = wait_final(queue.submit("iso", "who am i")["id"])
    expected = hub_env / "agents" / "iso"
    assert f"HOME={expected}" in jobs.log_tail(m["id"], 0)
    assert expected.is_dir()


def test_cancel_running_job():
    m = queue.submit("slow", "long")
    for _ in range(50):
        if jobs.read(m["id"]).get("agent_pid"):
            break
        time.sleep(0.1)
    assert runner.cancel(m["id"]) is True
    m = wait_final(m["id"])
    assert m["state"] == "cancelled"
    time.sleep(0.5)
    assert not jobs.pid_alive(jobs.read(m["id"]).get("agent_pid"))
    assert runner.cancel(m["id"]) is False


def test_reap_lost_marks_dead_worker():
    m = jobs.create("fake", "x")
    jobs.update(m["id"], state="running", started=time.time() - 60, pid=999999)
    assert jobs.reap_lost() == [m["id"]]
    assert jobs.read(m["id"])["state"] == "lost"


def test_inbox_parse():
    meta, body = inbox.parse("---\nagent: grok-a  # comment\nrepo: '~/x'\n---\nDo it\n")
    assert meta == {"agent": "grok-a", "repo": "~/x"} and body == "Do it"
    assert inbox.parse("just text") == ({}, "just text")
    with pytest.raises(ValueError):
        inbox.parse("---\nagent: x\n")


def test_inbox_scan_creates_jobs_and_moves_files():
    config.ensure_dirs()
    d = config.inbox_dir()
    (d / "good.md").write_text("---\nagent: fake\n---\nfrom inbox\n")
    (d / "bad.md").write_text("no front matter\n")
    (d / "fresh.md").write_text("---\nagent: fake\n---\nnot yet\n")
    old = time.time() - 10
    for n in ("good.md", "bad.md"):
        os.utime(d / n, (old, old))
    created = inbox.scan()
    assert len(created) == 1
    assert wait_final(created[0])["source"] == "inbox:good.md"
    assert (d / "fresh.md").exists()  # too new, left for next scan
    assert list((d / ".done").glob("good.*.md"))
    assert (d / ".failed" / "bad.md.err").read_text().startswith("ValueError")


def test_web_pages_escape_and_render():
    m = wait_final(queue.submit("fake", "<script>alert(1)</script>")["id"])
    page = web.render_index()
    assert m["id"] in page and "<script>alert" not in page
    assert "&lt;script&gt;" in web.render_job(m["id"])


def test_mcp_tools():
    import asyncio

    from hub import mcp_server

    names = {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}
    assert names == {"hub_agents", "hub_run", "hub_status", "hub_wait", "hub_result", "hub_cancel", "hub_usage"}

    started = mcp_server.hub_run("fake", "via mcp")
    done = mcp_server.hub_wait([started["id"]], timeout_secs=20)
    assert done[0]["state"] == "done"
    assert "via mcp" in mcp_server.hub_result(started["id"])["output"]
    assert any(a["name"] == "fake" for a in mcp_server.hub_agents())
    assert mcp_server.hub_status(started["id"])[0]["id"] == started["id"]
    assert mcp_server.hub_cancel(started["id"])["cancelled"] is False


def test_cli_run_wait_and_ls(capsys):
    from hub import cli

    assert cli.main(["run", "fake", "cli task", "--wait"]) == 0
    assert "PROMPT=" in capsys.readouterr().out
    assert cli.main(["ls"]) == 0
    assert "cli task" in capsys.readouterr().out
    assert cli.main(["run", "nope", "x"]) == 1


# ── hub usage ───────────────────────────────────────────────────────────────

CLAUDE_STREAM = "\n".join([
    '{"type":"system","subtype":"init"}',
    '{"type":"assistant","message":{"usage_report":{"rate_limits":{"limits":['
    '{"kind":"session","group":"session","percent":23,"resets_at":"2026-11-28T07:40:00+00:00"},'
    '{"kind":"weekly_all","group":"weekly","percent":91,"resets_at":"2026-11-29T00:00:00+00:00"}],'
    '"extra_usage":{"is_enabled":false,"utilization":4.6}}}}}',
    '{"type":"result","subtype":"success","result":"Current session: 23% used"}',
])

HERMES_AUTH = """xai-oauth (2 credentials):
  #1  device_code          oauth   id=4387a3 priority=0 device_code ←
  #2  spare                oauth   id=99aa00 priority=1 device_code rate-limited (1h 5m left)

"""

OPENCODE_COST = """last 7 days · all projects

COST & TOKENS
  cost                $1.25
  input               12.5k
  output              800
  reasoning           0
  cache read          0
  cache write         0
"""


def test_usage_parse_claude():
    from hub import usage

    limits, note = usage.parse_claude(CLAUDE_STREAM)
    assert [lim["label"] for lim in limits] == ["session (5h)", "weekly (all models)"]
    assert limits[0]["percent"] == 23 and limits[0]["resets_at"] > 1.7e9
    assert usage._status_for(limits) == "warn"
    assert "extra usage off" in note
    with pytest.raises(RuntimeError, match="nope"):
        usage.parse_claude('{"type":"result","result":"nope"}')


def test_usage_parse_hermes_opencode_grok(tmp_path):
    from hub import usage

    creds = usage.parse_hermes_auth(HERMES_AUTH)
    assert creds[0] == {"provider": "xai-oauth", "index": 1, "active": True, "limited": False, "wait": None}
    assert creds[1]["limited"] and creds[1]["wait"] == "1h 5m left"
    assert usage.parse_opencode_cost(OPENCODE_COST) == {"tokens": 13300, "usd": 1.25}

    assert usage.parse_grok_plan({"limits": [{"label": "weekly", "usedPercent": 40, "resetsAt": 1800000000}]}) == [
        {"label": "weekly", "percent": 40.0, "resets_at": 1800000000.0}]
    now = time.time()
    recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 60))
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3 * 86400))
    rep = {"turns": [{"endedAt": recent, "totalTokens": 100, "costUsdTicks": 2e10},
                     {"endedAt": old, "totalTokens": 50, "costUsdTicks": 1e10}]}
    assert usage.sum_grok_turns([rep], now) == {"5h": {"tokens": 100, "usd": 2.0}, "7d": {"tokens": 150, "usd": 3.0}}

    s = tmp_path / ".grok" / "sessions" / "%2Fx" / "abc"
    s.mkdir(parents=True)
    (s / "summary.json").write_text(json.dumps({"updated_at": recent}))
    assert usage.grok_sessions(tmp_path / ".grok", now - 3600) == ["abc"]
    assert usage.grok_sessions(tmp_path / ".grok", now + 60) == []


def test_usage_collect_isolates_failures(monkeypatch, capsys):
    from hub import cli, usage

    monkeypatch.setenv("HUB_USAGE_HERMES", "0")
    calls = []

    def boom(name, agent):
        calls.append(name)
        raise RuntimeError("cli broke")

    def ok(name, agent):
        return usage._row(name, "claude", limits=[{"label": "session (5h)", "percent": 10.0, "resets_at": None}])

    monkeypatch.setitem(usage.PROBES, "claude", ok)
    monkeypatch.setitem(usage.PROBES, "grok", boom)
    cfg_path = config.config_path()
    cfg_path.write_text(cfg_path.read_text() + '\n[agents.claude]\ncmd = ["claude", "-p", "{prompt}"]\n'
                        '[agents.grok-a]\ncmd = ["grok", "-p", "{prompt}"]\nisolate = "home"\n'
                        '[agents.grok-b]\ncmd = ["grok", "-p", "{prompt}"]\nisolate = "home"\n')
    rows = {r["name"]: r for r in usage.collect()}
    assert rows["claude"]["status"] == "ok"
    assert rows["grok-a"]["status"] == "error" and "cli broke" in rows["grok-a"]["note"]
    assert sorted(calls) == ["grok-a", "grok-b"]  # separate homes are separate accounts
    assert "fake" in rows["jobs"]["spend"]

    assert cli.main(["usage", "--json"]) == 0
    assert {r["name"] for r in json.loads(capsys.readouterr().out)} >= {"claude", "grok-a", "jobs"}
    assert cli.main(["usage"]) == 0
    out = capsys.readouterr().out
    assert "session (5h)" in out and "error: cli broke" in out
    assert cli.main(["usage", "--only", "nobody"]) == 1
