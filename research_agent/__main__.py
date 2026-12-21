"""Command line entry point.

    python -m research_agent --demo out.html          # offline demo with sample data
    python -m research_agent --config cfg.json --once # one live cycle, print summary
    python -m research_agent --config cfg.json        # run continuously + dashboard on 127.0.0.1:8787
"""

from __future__ import annotations

import argparse
import json
import signal
import threading
from datetime import timedelta
from pathlib import Path

from .agent import ResearchAgent
from .config import build_agent
from .dashboard import dashboard_snapshot, render_html, serve
from .models import RawItem, SocialPost, SourceType, utcnow
from .providers.macro import StaticCalendarProvider
from .providers.social import StaticSocialProvider
from .providers.static import StaticNewsProvider


def _demo_agent() -> ResearchAgent:
    """Offline demo. All items are clearly fictional samples on example.* domains."""
    now = utcnow()

    def it(title, url, src, st, mins, **kw):
        return RawItem("demo", src, st, url, title, now - timedelta(minutes=mins), **kw)

    news = StaticNewsProvider("demo_news", [
        it("[SAMPLE] Exchange Example suspends withdrawals after hot wallet hack", "https://exchange.example/notice/1",
           "Exchange Example", SourceType.OFFICIAL_EXCHANGE, 12),
        it("[SAMPLE] Exchange Example suspends withdrawals after hot wallet hack, bitcoin moved",
           "https://news.example/a", "News Example", SourceType.MAJOR_NEWS, 8),
        it("[SAMPLE] Rumor: SOL ETF could be approved next week", "https://blog.example/b", "Blog Example",
           SourceType.NEWS_AGGREGATOR, 30),
        it("[SAMPLE] Ethereum network upgrade scheduled on mainnet", "https://project.example/eth", "Project Example",
           SourceType.OFFICIAL_PROJECT, 60, assets_hint=["ETH"]),
    ])
    cal = StaticCalendarProvider([{
        "name": "[SAMPLE] US CPI release", "scheduled_at": (now + timedelta(hours=20)).isoformat(),
        "expected_impact": "HIGH", "source_url": "https://www.bls.gov/schedule/news_release/cpi.htm",
        "source_name": "BLS"}])
    social = StaticSocialProvider([
        SocialPost(f"s{i}", "x", f"user{i}", "[SAMPLE] Bitcoin holding up well, nice gains", now - timedelta(minutes=i),
                   f"https://social.example/{i}") for i in range(4)])
    agent = ResearchAgent([news], calendar_providers=[cal], social_providers=[social])
    agent.run_cycle(now)
    return agent


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="research_agent")
    ap.add_argument("--demo", metavar="OUT_HTML", help="write an offline demo dashboard")
    ap.add_argument("--config", type=Path)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--port", type=int, default=8787)
    a = ap.parse_args(argv)

    if a.demo:
        agent = _demo_agent()
        Path(a.demo).write_text(render_html(dashboard_snapshot(agent)), encoding="utf-8")
        print(f"wrote {a.demo}")
        return 0
    if not a.config:
        ap.error("--config or --demo required")
    agent, skipped = build_agent(json.loads(a.config.read_text(encoding="utf-8")))
    if skipped:
        print(f"providers skipped (missing keys): {', '.join(skipped)}")
    if a.once:
        r = agent.run_cycle()
        print(json.dumps({"cycle": r.__dict__, "status": agent.status()["state"]}, default=str, indent=2))
        return 0
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    srv = serve(agent, port=a.port)
    print(f"Research dashboard: http://127.0.0.1:{a.port}/research")
    agent.run_forever(stop)
    srv.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
