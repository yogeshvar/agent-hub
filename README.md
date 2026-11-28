# agent-hub

One always-on Linux box (Omarchy) that runs your subscription CLIs as **parallel background
workers**, reachable from anywhere over **Tailscale**, and orchestrated by **Claude Code** through MCP.

```
 phone / laptop ── tailscale ssh hub / status page ──┐
                                                     ▼
 ┌───────────────────────── hub (Omarchy) ──────────────────────────┐
 │ claude (orchestrator) ──MCP──► agent-hub ──► job queue           │
 │                                   │   ├─ grok-a   (HOME=~/.agents/grok-a)
 │ ~/.hub/inbox/*.md ──► hubd ───────┘   ├─ grok-b   (HOME=~/.agents/grok-b)
 │                                       ├─ opencode                 │
 │                                       └─ claude                   │
 │ each job: own tmux session + own git worktree (branch hub/<id>)   │
 └──────────────────────────────────────────────────────────────────┘
```

No API keys: the hub runs the official CLIs exactly as you would, in headless mode, under
your own logins. It never extracts tokens or pushes/merges anything.

## Install (on the hub)

```bash
git clone <this repo> ~/agent-hub && cd ~/agent-hub
./install.sh
hub doctor            # checks every CLI; tells you what to fix in agents.toml
hub login grok-a      # sign in Grok account A
hub login grok-b      # sign in Grok account B
```

Edit workers in `~/.config/agent-hub/agents.toml` (copied from [agents.toml](agents.toml)).

> **grok flags:** the default `grok -p "{prompt}"` uses grok's `-p/--single` flag
> (checked against `grok --help` on macOS). `hub doctor` prints the non-interactive
> options it finds on the hub, in case the Linux build differs.

## Use

```bash
hub run grok-a  "write unit tests for utils.py"  --repo ~/code/app
hub run grok-b  "refactor the db layer"          --repo ~/code/app
hub run opencode "update the README"             --repo ~/code/app
hub ls                    # what's running / queued
hub log -f <id>           # follow output
hub attach <id>           # jump into its tmux session (Ctrl-b d to leave)
hub result <id>           # output + branch to review
git -C ~/code/app diff HEAD...hub/<id>
hub kill <id>  |  hub clean     # cancel  |  remove finished worktrees (branches kept)
hub usage                 # plan limits + recent usage per subscription (--json, --only grok-a)
```

### Let Claude orchestrate

`install.sh` registers the MCP server, so in `claude` you can say:

> Split "add dark mode to ~/code/app" into 3 independent tasks. Run them in parallel with
> hub_run on grok-a, grok-b and opencode, hub_wait for them, then review each branch and
> tell me which to merge.

Tools: `hub_agents`, `hub_run`, `hub_status`, `hub_wait`, `hub_result`, `hub_cancel`, `hub_usage`.

### Hand off work for later ("work on things for me")

Drop a file in `~/.hub/inbox/` (over `tailscale ssh`, Syncthing, or anything that writes files):

```markdown
---
agent: grok-a
repo: ~/code/app
---
Fix the flaky test in tests/test_api.py and explain the cause.
```

`hubd` (systemd user service, survives logout/reboot) starts it, and you get a desktop
notification when it finishes. Processed files move to `inbox/.done/` or `inbox/.failed/`.

### From anywhere

```bash
tailscale ssh hub hub ls
tailscale ssh hub -t hub attach <id>
```

Status page: `tailscale serve --bg 8787` on the hub, then open the URL it prints (tailnet only).

## Grok Bot, open-jev

- **Grok Bot** has no Linux app, CLI or API, so it stays outside the hub: see [docs/grok-bot.md](docs/grok-bot.md).
- **[open-jev-mcp](https://github.com/yogeshvar/open-jev-mcp)** is optional and enriches Claude's prompts.
  It needs an NVIDIA GPU with about 10 GB of VRAM. Follow its README; it sits alongside agent-hub with no conflicts.

## Layout

| Path | Role |
|---|---|
| `hub/config.py` | agents.toml + `~/.hub` paths |
| `hub/isolate.py` | per-account homes in `~/.agents/<name>` |
| `hub/jobs.py` | job records, worktrees |
| `hub/queue.py` | per-agent `max_parallel` dispatch |
| `hub/runner.py` / `hub/worker.py` | launch (tmux/subprocess) and run one job |
| `hub/inbox.py` | inbox files → jobs |
| `hub/mcp_server.py` | MCP tools for Claude |
| `hub/web.py` | read-only status page |
| `hub/cli.py` | `hub` command |

Env overrides: `HUB_HOME` (`~/.hub`), `HUB_CONFIG`, `HUB_AGENTS_HOME` (`~/.agents`),
`HUB_BACKEND` (`tmux`/`subprocess`), `HUB_PORT` (8787), `HUB_NO_NOTIFY=1`.

## Tests

```bash
uv run pytest
```
