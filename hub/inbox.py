"""Task inbox: drop ~/.hub/inbox/<anything>.md and the daemon turns it into a job.

File format:

    ---
    agent: grok-a
    repo: ~/code/myproject      # optional: run in a git worktree of this repo
    base: main                  # optional: branch/commit to start from
    ---
    Fix the flaky test in tests/test_api.py and explain the cause.

Processed files move to inbox/.done/ (renamed with the job id) or inbox/.failed/
(with an .err file next to them).
"""

from __future__ import annotations

import time
from pathlib import Path

from . import config, queue

MIN_AGE_SECS = 2.0  # skip files that may still be being written / synced


def parse(text: str) -> tuple[dict[str, str], str]:
    meta: dict[str, str] = {}
    body = text
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                body = "\n".join(lines[i + 1:])
                break
            if ":" in line:
                k, v = line.split(":", 1)
                v = v.split(" #", 1)[0].strip().strip("'\"")
                meta[k.strip().lower()] = v
        else:
            raise ValueError("front matter started with --- but was never closed")
    return meta, body.strip()


def scan(now: float | None = None) -> list[str]:
    """Process ready inbox files. Returns created job ids."""
    config.ensure_dirs()
    inbox = config.inbox_dir()
    now = now or time.time()
    created: list[str] = []
    for f in sorted(inbox.glob("*.md")):
        if now - f.stat().st_mtime < MIN_AGE_SECS:
            continue
        try:
            meta, body = parse(f.read_text())
            agent = meta.get("agent")
            if not agent:
                raise ValueError("missing 'agent:' in front matter")
            job = queue.submit(agent, body, repo=meta.get("repo") or None,
                               base=meta.get("base") or None, source=f"inbox:{f.name}")
            f.rename(inbox / ".done" / f"{f.stem}.{job['id']}.md")
            created.append(job["id"])
        except Exception as e:  # noqa: BLE001
            dst = inbox / ".failed" / f.name
            f.rename(dst)
            Path(str(dst) + ".err").write_text(f"{type(e).__name__}: {e}\n")
    return created
