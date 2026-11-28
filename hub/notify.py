"""Desktop notification when a job finishes (notify-send -> mako on Omarchy)."""

from __future__ import annotations

import os
import shutil
import subprocess


def job_finished(meta: dict) -> None:
    if os.environ.get("HUB_NO_NOTIFY"):
        return
    exe = shutil.which("notify-send")
    if not exe:
        return
    icon = {"done": "✅", "failed": "❌", "cancelled": "⏹"}.get(meta.get("state"), "•")
    title = f"{icon} hub {meta['agent']}: {meta['state']}"
    body = meta["task"].splitlines()[0][:120] + f"\n{meta['id']}"
    if meta.get("branch"):
        body += f" · {meta['branch']}"
    try:
        subprocess.run([exe, "-a", "agent-hub", title, body], timeout=5, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        pass
