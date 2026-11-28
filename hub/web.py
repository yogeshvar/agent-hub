"""Read-only status page. Binds to 127.0.0.1; expose on your tailnet with `tailscale serve`."""

from __future__ import annotations

import html
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import jobs

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>agent-hub</title>{refresh}
<style>
:root{{--bg:#fff;--fg:#1a1a1a;--mut:#666;--line:#e5e5e5;--ok:#1a7f37;--bad:#c62828;--run:#0b62d6}}
@media (prefers-color-scheme:dark){{:root{{--bg:#111;--fg:#eee;--mut:#999;--line:#2a2a2a;--ok:#4ac26b;--bad:#ff6b6b;--run:#5aa0ff}}}}
body{{background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif;margin:0;padding:16px;max-width:1100px}}
h1{{font-size:18px;margin:0 0 12px}} a{{color:inherit}} .mut{{color:var(--mut)}}
table{{border-collapse:collapse;width:100%}} td,th{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}}
.done{{color:var(--ok)}} .failed,.lost{{color:var(--bad)}} .running{{color:var(--run)}}
pre{{white-space:pre-wrap;word-break:break-word;background:rgba(127,127,127,.08);padding:12px;border-radius:6px}}
.wrap{{overflow-x:auto}}
</style></head><body>{body}</body></html>"""


def _ago(ts: float | None) -> str:
    if not ts:
        return ""
    s = int(time.time() - ts)
    return f"{s}s" if s < 120 else f"{s // 60}m" if s < 7200 else f"{s // 3600}h"


def render_index() -> str:
    rows = []
    for m in reversed(jobs.all_jobs()[-200:]):
        e = html.escape
        rows.append(
            f"<tr><td><a href='/job/{e(m['id'])}'>{e(m['id'])}</a></td><td>{e(m['agent'])}</td>"
            f"<td class='{e(m['state'])}'>{e(m['state'])}</td>"
            f"<td>{e(m['task'].splitlines()[0][:90])}</td><td class='mut'>{e(m.get('branch') or '')}</td>"
            f"<td class='mut'>{_ago(m['created'])}</td></tr>"
        )
    body = ("<h1>agent-hub</h1><div class='wrap'><table><tr><th>id</th><th>agent</th><th>state</th>"
            "<th>task</th><th>branch</th><th>age</th></tr>" + "".join(rows) + "</table></div>")
    if not rows:
        body += "<p class='mut'>No jobs yet. Try <code>hub run claude \"...\"</code>.</p>"
    return PAGE.format(refresh="<meta http-equiv='refresh' content='5'>", body=body)


def render_job(job_id: str) -> str:
    m = jobs.read(job_id)
    e = html.escape
    active = m["state"] in jobs.ACTIVE
    body = (f"<p><a href='/'>← all jobs</a></p><h1>{e(m['id'])} · {e(m['agent'])} · "
            f"<span class='{e(m['state'])}'>{e(m['state'])}</span></h1>"
            f"<p class='mut'>{e(m.get('branch') or m['cwd'])}{' · error: ' + e(m['error']) if m.get('error') else ''}</p>"
            f"<h2>Task</h2><pre>{e(m['task'])}</pre><h2>Output (tail)</h2><pre>{e(jobs.log_tail(job_id, 400))}</pre>")
    return PAGE.format(refresh="<meta http-equiv='refresh' content='5'>" if active else "", body=body)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, ctype: str, data: str) -> None:
        b = data.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self) -> None:  # noqa: N802
        try:
            if self.path in ("/", "/index.html"):
                self._send(200, "text/html; charset=utf-8", render_index())
            elif self.path == "/api/jobs":
                self._send(200, "application/json", json.dumps(jobs.all_jobs()))
            elif self.path.startswith("/job/"):
                self._send(200, "text/html; charset=utf-8", render_job(self.path[5:].strip("/")))
            else:
                self._send(404, "text/plain", "not found")
        except (KeyError, ValueError):
            self._send(404, "text/plain", "no such job")

    def log_message(self, *_args) -> None:
        pass


def serve(port: int, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
