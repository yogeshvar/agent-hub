# Grok Bot and the hub

Grok Bot (xAI's "team of always-on agents") runs on its **own cloud computer** and is
used from the macOS desktop app or iOS. Its launch page lists no Linux app, CLI, API or MCP
interface, so the hub cannot start Grok Bot jobs or read its results directly.

Treat it as a **teammate that shares your repos and inbox**, not a hub worker.

## Pattern 1: shared git repo (best)

1. Push the repo you want worked on to GitHub (or wherever Grok Bot can sign in).
2. Ask Grok Bot, from your phone or Mac, to do the task and **open a PR**.
3. On the hub, fan the review out to the CLI workers:

   ```bash
   git -C ~/code/app fetch origin pull/42/head:pr-42
   hub run claude "Review the diff of branch pr-42 against main and list bugs" --repo ~/code/app --base pr-42
   ```

## Pattern 2: Grok Bot drops tasks into the hub inbox

If you sync `~/.hub/inbox/` to a place Grok Bot can write (a synced folder or repo that
the hub pulls), Grok Bot can hand work *to* the hub by writing a task file:

```markdown
---
agent: opencode
repo: ~/code/app
---
Implement the endpoint described in docs/spec.md and add tests.
```

`hubd` picks it up within a few seconds. Results land on branch `hub/<id>`.

## Pattern 3: you are the bridge

Use Grok Bot for jobs that need a real browser or GUI apps (logins, dashboards, forms),
and the hub for code. Paste results between them as needed.

## If xAI adds an API or MCP later

Add it as a normal worker in `agents.toml` once it has a non-interactive command. Nothing
else in the hub needs to change.
