"""Bot dashboard with a dedicated Research section (spec K).

``bot_snapshot`` returns JSON for the whole bot; ``render_html`` renders the trading overview and then
the Research Agent's own section (every event links to its original source). ``serve`` is GET-only and
binds to 127.0.0.1 by default.
"""

from __future__ import annotations

import html
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from research_agent.dashboard import dashboard_snapshot, render_html as render_research_html
from research_agent.models import utcnow

from .coordinator import Coordinator


def bot_snapshot(coord: Coordinator, research: Any | None = None, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    ex = coord.executor
    return {
        "generated_at": now.isoformat(),
        "mode": coord.mode,
        "equity_usd": round(ex.equity_usd, 2),
        "open_positions": [{"symbol": p.symbol, "direction": p.direction, "qty": p.qty, "entry": p.entry,
                            "opened_at": p.opened_at.isoformat()} for p in ex.positions.values()],
        "closed_trades": len(ex.closed),
        "recent_decisions": coord.shield.decisions[-20:],
        "research_shield_warning": coord.shield.research_warning,
        "conflicting_information": coord.conflicting_information(),
        "research": dashboard_snapshot(research, now) if research is not None else None,
    }


def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def render_html(snap: dict[str, Any]) -> str:
    rows = "".join(
        f"<tr><td>{_e(d['at'][:16].replace('T', ' '))}</td><td>{_e(d['symbol'])}</td><td>{_e(d['side'])}</td>"
        f"<td>{'yes' if d['approved'] else 'no'}</td><td>{_e(d['research_action'])}</td><td>{_e('; '.join(d['reasons']))}</td></tr>"
        for d in reversed(snap["recent_decisions"])) or "<tr><td colspan=6>No decisions yet</td></tr>"
    pos = ", ".join(f"{_e(p['symbol'])} {'long' if p['direction'] == 1 else 'short'} @ {p['entry']}"
                    for p in snap["open_positions"]) or "none"
    bot = (f"<h1>Bybit-bot</h1><div class='card'>Mode: <b>{_e(snap['mode'])}</b> · Equity: {snap['equity_usd']} USD · "
           f"Open positions: {pos} · Closed trades: {snap['closed_trades']}</div>"
           "<h2>SHIELD decisions</h2><table><tr><th>Time (UTC)</th><th>Symbol</th><th>Side</th><th>Approved</th>"
           f"<th>Research advice</th><th>Reasons</th></tr>{rows}</table>")
    if snap.get("research") is None:
        return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>Bybit-bot</title></head><body>"
                f"{bot}<h2>Research</h2><p>Research Agent not running.</p></body></html>")
    research = render_research_html(snap["research"])
    return research.replace("<title>Research</title>", "<title>Bybit-bot</title>", 1).replace(
        "<body>\n<h1>Research</h1>", f"<body>\n{bot}\n<h1 id='research'>Research</h1>", 1)


def serve(coord: Coordinator, research: Any | None = None, host: str = "127.0.0.1", port: int = 8788) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            snap = bot_snapshot(coord, research)
            if self.path.startswith("/api"):
                body, ctype = json.dumps(snap, default=str).encode(), "application/json"
            elif self.path in ("/", "/research"):
                body, ctype = render_html(snap).encode(), "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
