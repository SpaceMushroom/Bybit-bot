import json
import urllib.request
from datetime import timedelta

from research_agent import ResearchAgent
from research_agent.config import build_agent
from research_agent.dashboard import dashboard_snapshot, render_html, serve
from research_agent.models import OnChainObservation
from research_agent.providers.macro import StaticCalendarProvider
from research_agent.providers.static import StaticNewsProvider

from .conftest import NOW, FakeHttp, item, load_fixture


class Unlocks:
    from research_agent.providers.base import ProviderInfo
    from research_agent.models import ProviderKind
    info = ProviderInfo("unlocks", ProviderKind.ONCHAIN)

    def observations(self, since=None):
        return [OnChainObservation("u1", "TOKEN_UNLOCK", "ARB", 9e7, 7e7, NOW, "https://arbitrum.foundation/tokenomics", "ARB",
                                   scheduled_for=NOW + timedelta(days=2)),
                OnChainObservation("w1", "EXCHANGE_INFLOW", "BTC", 2000, 2e8, NOW, "https://mempool.space/tx/abc", "mempool",
                                   tx_hash="abc", confirmed=True)]


def make():
    cal = StaticCalendarProvider([{"name": "FOMC rate decision", "scheduled_at": (NOW + timedelta(days=1)).isoformat(),
                                   "expected_impact": "VERY_HIGH", "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"}])
    a = ResearchAgent([StaticNewsProvider("n", [
        item("<b>Exchange</b> ABC hacked, withdrawals suspended", "https://coindesk.com/x?a=1&b=<2>"),
        item("Evil <script>alert(1)</script> news about BTC", "https://evil.example/\"onmouseover=\"x"),
    ])], calendar_providers=[cal], onchain_providers=[Unlocks()], clock=lambda: NOW)
    a.run_cycle(NOW)
    return a


def test_snapshot_contains_all_dashboard_sections():
    s = dashboard_snapshot(make(), NOW)
    for k in ("status", "events", "affected_assets", "sentiment", "upcoming_economic_events", "whale_alerts",
              "token_unlock_alerts", "metrics"):
        assert k in s
    assert s["events"] and all(e["source_url"].startswith("https://") for e in s["events"])
    assert s["token_unlock_alerts"][0]["asset"] == "ARB" and s["whale_alerts"][0]["asset"] == "BTC"
    assert s["upcoming_economic_events"][0]["name"] == "FOMC rate decision"
    json.dumps(s, default=str)


def test_html_links_every_event_and_escapes_content():
    snap = dashboard_snapshot(make(), NOW)
    page = render_html(snap)
    assert "<script" not in page.split("<body>")[1]
    for e in snap["events"]:
        assert 'target="_blank" rel="noopener noreferrer nofollow"' in page
    assert 'onmouseover="x' not in page
    assert "Research Agent status" in page and "Token unlock alerts" in page and "Upcoming economic events" in page


def test_server_serves_html_and_json():
    srv = serve(make(), port=0)
    try:
        port = srv.server_address[1]
        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/research").read().decode()
        assert "<h1>Research</h1>" in html
        data = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/research").read())
        assert data["status"]["can_trade"] is False
    finally:
        srv.shutdown()


def test_build_agent_from_config_skips_missing_keys(tmp_path):
    http = FakeHttp({"/v5/announcements/index": load_fixture("bybit_announcements.json"),
                     "federalreserve": load_fixture("feed_rss.xml")})
    cfg = {"providers": {
        "bybit_announcements": {"enabled": True},
        "rss": [{"name": "fed", "url": "https://www.federalreserve.gov/feeds/press_all.xml",
                 "source_name": "Federal Reserve", "source_type": "OFFICIAL_GOVERNMENT", "kind": "MACRO"}],
        "cryptopanic": {"enabled": True, "token_env": "CP"},
        "glassnode": {"enabled": True},
        "x": {"enabled": True}},
        "measure_reactions": False, "log_dir": str(tmp_path)}
    agent, skipped = build_agent(cfg, http=http, env={})
    assert set(skipped) == {"cryptopanic", "glassnode", "x"}
    agent.run_cycle(NOW)
    assert {p for e in agent.active_events() for p in e.providers} == {"bybit_announcements", "fed"}
