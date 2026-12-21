"""Research dashboard section (spec K).

``dashboard_snapshot`` returns a JSON-serialisable dict that the bot's existing
dashboard can render; ``render_html`` produces a standalone "Research" page;
``serve`` runs a tiny read-only HTTP server (GET only) for local use.

Every event row links to its original source. All external text is HTML-escaped
and only http(s) links are rendered.
"""

from __future__ import annotations

import html
import json
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

from .integration import event_priority
from .models import utcnow
from .sanitize import safe_url

if TYPE_CHECKING:
    from .agent import ResearchAgent


def dashboard_snapshot(agent: "ResearchAgent", now: datetime | None = None, limit: int = 50) -> dict[str, Any]:
    now = now or utcnow()
    events = sorted(agent.active_events(), key=lambda e: -event_priority(e, now))[:limit]
    assets: dict[str, int] = {}
    for e in agent.active_events():
        for a in e.assets:
            assets[a] = assets.get(a, 0) + 1
    whale = [w.to_dict() for w in agent.whale_alerts if w.observation.kind != "TOKEN_UNLOCK"]
    unlocks = [w.to_dict() for w in agent.whale_alerts if w.observation.kind == "TOKEN_UNLOCK"]
    return {
        "generated_at": now.isoformat(),
        "status": agent.status(now),
        "events": [{**e.to_dict(), "priority": event_priority(e, now)} for e in events],
        "affected_assets": dict(sorted(assets.items(), key=lambda kv: -kv[1])),
        "sentiment": {
            "social": agent.social_summary(),
            "social_history": agent.social_history[-48:],
            "fear_greed": [{"value": r.value, "classification": r.classification, "as_of": r.as_of.isoformat(),
                            "source_url": r.source_url} for r in agent.fear_greed],
        },
        "upcoming_economic_events": [e.to_dict() for e in agent.calendar.upcoming(now, timedelta(days=7))],
        "whale_alerts": whale,
        "token_unlock_alerts": unlocks,
        "metrics": agent.tracker.summary(),
        "attributions": sorted({p.info.attribution for p in agent.all_providers() if p.info.attribution}),
    }


_IMPACT_COLORS = {"VERY_HIGH": "#b91c1c", "HIGH": "#ea580c", "MEDIUM": "#ca8a04", "LOW": "#4b5563", "UNKNOWN": "#6b7280"}


def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _link(url: str, text: str) -> str:
    u = safe_url(url)
    if not u:
        return _e(text)
    return f'<a href="{html.escape(u, quote=True)}" target="_blank" rel="noopener noreferrer nofollow">{_e(text)}</a>'


def render_html(snapshot: dict[str, Any]) -> str:
    st = snapshot["status"]
    rows = []
    for e in snapshot["events"]:
        color = _IMPACT_COLORS.get(e["impact"], "#6b7280")
        rows.append(
            "<tr>"
            f"<td>{_e((e.get('published_at') or '')[:16].replace('T', ' '))}</td>"
            f"<td>{_link(e['source_url'], e['title'])}<div class='muted'>{_e(e['source_name'])} · {_e(e['information_type'])}</div></td>"
            f"<td>{_e(', '.join(e['assets']) or '-')}</td>"
            f"<td>{_e(e['category'])}</td>"
            f"<td><span class='pill' style='background:{color}'>{_e(e['impact'])}</span>"
            f"<div class='muted'>conf {e['impact_confidence']:.2f}</div></td>"
            f"<td>{_e(e['sentiment'])}</td>"
            f"<td>{e['source_reliability']:.2f}</td>"
            f"<td>{_e(e['verification'])}<div class='muted'>{e['independent_origins']} origin(s)</div></td>"
            "</tr>"
        )
    prov = "".join(
        f"<tr><td>{_e(p['name'])}</td><td>{_e(p['kind'])}</td><td>{_e(p['state'])}</td>"
        f"<td>{_e(p['last_success'] or '-')}</td><td>{_e(p['last_error'] or '')}</td></tr>"
        for p in st["providers"])
    macro = "".join(
        f"<tr><td>{_e(m['scheduled_at'][:16].replace('T', ' '))}</td><td>{_link(m['source_url'], m['name'])}</td>"
        f"<td>{_e(m['country'])}</td><td>{_e(m['expected_impact'])}</td></tr>"
        for m in snapshot["upcoming_economic_events"]) or "<tr><td colspan=4>No upcoming events</td></tr>"

    def alerts(items: list[dict[str, Any]]) -> str:
        return "".join(
            f"<li>{_link(a['source_url'], a['fact'])} <span class='muted'>({_e(a['severity'])}; "
            f"{'confirmed' if a['confirmed'] else 'not confirmed'})</span><div class='muted'>Interpretation (assumption): "
            f"{_e(a['interpretation'])}</div></li>" for a in items) or "<li class='muted'>None</li>"

    social = snapshot["sentiment"]["social"]
    soc_rows = ""
    if social.get("available"):
        for a, s in social["assets"].items():
            soc_rows += (f"<tr><td>{_e(a)}</td><td>{s['avg_sentiment']:+.2f}</td><td>{s['posts']}</td>"
                         f"<td>{s['suspicious_share']:.0%}</td><td>{'yes' if s['volume_spike'] else 'no'}</td>"
                         f"<td>{'yes' if s['coordinated_promotion'] else 'no'}</td></tr>")
    fg = snapshot["sentiment"]["fear_greed"]
    fg_html = (f"Fear &amp; Greed: <b>{fg[0]['value']}</b> ({_e(fg[0]['classification'])}) · "
               f"{_link(fg[0]['source_url'], 'source')}") if fg else "Fear &amp; Greed: unavailable"
    m = snapshot["metrics"]
    assets = ", ".join(f"{_e(a)} ({n})" for a, n in snapshot["affected_assets"].items()) or "-"
    attributions = " · ".join(_e(a) for a in snapshot["attributions"])
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Research</title>
<style>
body{{font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;margin:24px;color:#111827;background:#f9fafb}}
h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:16px;margin:28px 0 8px}}
table{{border-collapse:collapse;width:100%;background:#fff}} th,td{{padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:left;vertical-align:top}}
th{{font-weight:600;color:#374151;background:#f3f4f6}} .muted{{color:#6b7280;font-size:12px}}
.pill{{color:#fff;border-radius:10px;padding:1px 8px;font-size:12px}} .card{{background:#fff;padding:12px;border:1px solid #e5e7eb;border-radius:8px}}
a{{color:#1d4ed8}}
</style></head><body>
<h1>Research</h1>
<div class="muted">Advisory intelligence only. The Research Agent cannot place orders; SHIELD makes all risk decisions.
Estimated impacts are not guaranteed outcomes.</div>
<h2>Research Agent status</h2>
<div class="card">State: <b>{_e(st['state'])}</b> · Active events: {st['active_events']} ·
Last update: {_e(st['last_research_update'] or 'never')} · Signal influence weight: {st['influence_weight']:.2f} · Can trade: no</div>
<h2>Latest important events</h2>
<table><tr><th>Published (UTC)</th><th>Event</th><th>Assets</th><th>Category</th><th>Impact</th><th>Sentiment</th><th>Reliability</th><th>Verification</th></tr>
{''.join(rows) or '<tr><td colspan=8>No active events</td></tr>'}</table>
<h2>Affected assets</h2><div class="card">{assets}</div>
<h2>Sentiment trends</h2><div class="card">{fg_html}</div>
<table><tr><th>Asset</th><th>Avg sentiment</th><th>Posts</th><th>Suspicious</th><th>Volume spike</th><th>Coordinated promotion</th></tr>
{soc_rows or '<tr><td colspan=6>Social data unavailable</td></tr>'}</table>
<div class="muted">Social sentiment is context only and never triggers trades.</div>
<h2>Upcoming economic events</h2>
<table><tr><th>Scheduled (UTC)</th><th>Event</th><th>Country</th><th>Expected impact</th></tr>{macro}</table>
<h2>Whale activity alerts</h2><ul>{alerts(snapshot['whale_alerts'])}</ul>
<h2>Token unlock alerts</h2><ul>{alerts(snapshot['token_unlock_alerts'])}</ul>
<h2>Performance</h2>
<div class="card">Detected: {m['events_detected']} · Verification rate: {_e(m['verification_rate'])} ·
False positive rate: {_e(m['false_positive_rate'])} · Median detection latency: {_e(m['detection_latency_s']['median'])} s ·
Market reactions measured: {m['market_reactions_measured']}</div>
<h2>Providers</h2>
<table><tr><th>Provider</th><th>Kind</th><th>State</th><th>Last success</th><th>Last error</th></tr>{prov}</table>
<p class="muted">{attributions}</p>
</body></html>"""


def serve(agent: "ResearchAgent", host: str = "127.0.0.1", port: int = 8787) -> ThreadingHTTPServer:
    """Start a read-only dashboard server in a background thread. Binds to localhost by default."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            snap = dashboard_snapshot(agent)
            if self.path.startswith("/api/research"):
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

        def log_message(self, *args):  # silence
            pass

    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
