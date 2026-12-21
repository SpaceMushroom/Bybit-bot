"""Research Agent wired into SCOUT, STRATEGIST, COORDINATOR, SHIELD and the dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest

from bot import MessageBus, OrderRequest, Shield, ShieldLimits, Signal
from bot.app import build_bot
from bot.dashboard import bot_snapshot, render_html
from research_agent import ResearchAgent
from research_agent.models import RawItem, SourceType
from research_agent.providers.macro import StaticCalendarProvider
from research_agent.providers.static import StaticNewsProvider
from research_agent.safety import FORBIDDEN_METHODS, assert_no_trading_capability

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


@dataclass
class C:
    c: float


def news_item(title, url, source, stype, minutes_ago=10, assets=()):
    return RawItem("test", source, stype, url, title, NOW - timedelta(minutes=minutes_ago), assets_hint=list(assets))


def make(news=(), macro=(), strategy=None, cfg=None, clock=NOW):
    bus = MessageBus()
    agent = ResearchAgent([StaticNewsProvider("news", list(news))],
                          calendar_providers=[StaticCalendarProvider(list(macro))], bus=bus, clock=lambda: clock)
    b = build_bot(cfg or {}, research=agent, bus=bus, strategy=strategy)
    agent.run_cycle(clock)
    return b


def always(direction="LONG"):
    return lambda symbol, candles, now: Signal(symbol, direction, 1.0, "test", now)


HACK = [
    news_item("Bybit suspends withdrawals after hot wallet hack", "https://announcements.bybit.com/x", "Bybit",
              SourceType.OFFICIAL_EXCHANGE, 12),
    news_item("Bybit suspends withdrawals after hot wallet hack, funds moved", "https://www.coindesk.com/y", "CoinDesk",
              SourceType.MAJOR_NEWS, 8),
]
CPI_SOON = [{"name": "US CPI", "scheduled_at": (NOW + timedelta(minutes=5)).isoformat(), "expected_impact": "HIGH",
             "source_url": "https://www.bls.gov/schedule/news_release/cpi.htm", "source_name": "BLS"}]


def test_agents_receive_research_briefs():
    b = make(macro=CPI_SOON)
    assert b.scout.brief and b.scout.brief["type"] == "SCOUT_BRIEF"
    assert b.strategist.brief and b.strategist.brief["type"] == "STRATEGIST_BRIEF"
    assert b.coordinator.report and b.coordinator.report["type"] == "COORDINATOR_REPORT"
    assert b.shield.research_warning and b.shield.research_warning["active_macro_windows"]
    assert all(m.get("advisory_only") for m in (b.scout.brief, b.strategist.brief, b.coordinator.report))
    assert b.scout.market_context("BTCUSDT")["upcoming_events"]


def test_shield_blocks_new_entry_in_macro_window_and_logs_reason():
    b = make(macro=CPI_SOON, strategy=always())
    r = b.coordinator.on_bar("BTCUSDT", [C(1)], 100.0, NOW)
    assert r and not r["approved"] and r["research_action"] == "BLOCK_NEW_ENTRIES"
    assert any(x.startswith("research:") for x in r["reasons"])
    assert not b.executor.positions


def test_entry_allowed_without_events():
    b = make(strategy=always())
    r = b.coordinator.on_bar("BTCUSDT", [C(1)], 100.0, NOW)
    assert r["approved"] and "BTCUSDT" in b.executor.positions


def test_exchange_hack_blocks_all_symbols_but_never_blocks_exits():
    b = make(strategy=always())
    b.coordinator.on_bar("ETHUSDT", [C(1)], 100.0, NOW)          # opened before the incident
    assert "ETHUSDT" in b.executor.positions
    b.research.news[0].provider.items.extend(HACK)
    b.research.run_cycle(NOW)
    r = b.coordinator.on_bar("SOLUSDT", [C(1)], 50.0, NOW)
    assert not r["approved"] and r["research_action"] == "BLOCK_NEW_ENTRIES"
    closed = b.coordinator.close("ETHUSDT", 101.0, NOW, "exit")
    assert closed is not None and "ETHUSDT" not in b.executor.positions


def test_closed_trades_feed_research_evaluation():
    b = make(strategy=always())
    b.coordinator.on_bar("BTCUSDT", [C(1)], 100.0, NOW)
    b.coordinator.close("BTCUSDT", 102.0, NOW + timedelta(hours=1))
    t = b.research.tracker.trades[-1]
    assert t.mode == "paper" and t.symbol == "BTCUSDT" and t.return_pct > 0


def test_research_outage_does_not_stop_trading():
    b = make(strategy=always())

    def boom(*a, **k):
        raise RuntimeError("provider down")

    b.research.risk_advice = boom
    b.research.confirm_signal = boom
    b.shield.research_hook = b.research.shield_hook()
    r = b.coordinator.on_bar("BTCUSDT", [C(1)], 100.0, NOW)
    assert r["approved"] and r["research_confirmation"] == "UNAVAILABLE"


def test_stale_research_keeps_trading_under_shield_limits():
    later = NOW + timedelta(hours=3)  # research last updated at NOW -> stale
    b = make(strategy=always())
    b.research.clock = lambda: later
    r = b.coordinator.on_bar("BTCUSDT", [C(1)], 100.0, later)
    assert r["approved"]  # default WARN: SHIELD's own limits keep applying


def test_shield_limits_apply_before_research_and_are_read_only():
    b = make(strategy=always(), cfg={"shield": {"max_open_positions": 1}})
    b.coordinator.on_bar("BTCUSDT", [C(1)], 100.0, NOW)
    r = b.coordinator.on_bar("ETHUSDT", [C(1)], 100.0, NOW)
    assert not r["approved"] and "max open positions reached" in r["reasons"]
    with pytest.raises(Exception):
        b.shield.limits.max_open_positions = 99  # frozen
    assert not hasattr(b.research, "shield")


def test_research_size_multiplier_can_only_shrink():
    class Hook:
        def evaluate(self, intent):
            from research_agent.risk import RiskAction, RiskAdvice, ShieldDecisionInput
            adv = RiskAdvice(intent.symbol, RiskAction.ALLOW, 5.0, [], [], None, NOW)
            return ShieldDecisionInput(False, 5.0, [], adv)

    s = Shield(ShieldLimits(max_position_usd=1e9), research_hook=Hook())
    d = s.check(OrderRequest("BTCUSDT", "Buy", 1.0, 100.0, NOW), {}, 0.0, 10_000)
    assert d.approved and d.qty == 1.0


def test_strategist_drops_signal_contradicted_by_verified_news():
    class R:
        def confirm_signal(self, asset, direction):
            return {"verdict": "CONTRADICTS", "weighted_score": -2.0}

    from bot.strategist import Strategist
    st = Strategist(always(), MessageBus(), R())
    assert st.evaluate("BTCUSDT", [], NOW) is None and st.dropped


def test_strategist_never_creates_signals_from_research():
    class R:
        def confirm_signal(self, asset, direction):
            return {"verdict": "SUPPORTS", "weighted_score": 9.0}

    from bot.strategist import Strategist
    st = Strategist(lambda *a: None, MessageBus(), R())
    assert st.evaluate("BTCUSDT", [], NOW) is None
    st2 = Strategist(always(), MessageBus(), R())
    assert st2.evaluate("BTCUSDT", [], NOW).confidence == 1.0  # capped at 1


def test_research_agent_holds_no_path_to_executor():
    b = make()
    assert_no_trading_capability(b.research)
    # The shared bus carries messages only.
    assert not (set(dir(b.bus)) & FORBIDDEN_METHODS)
    with pytest.raises(PermissionError):
        b.research.bus.publish("orders.create", {"symbol": "BTCUSDT"})
    for attr in vars(b.research).values():
        assert attr is not b.executor and attr is not b.coordinator


def test_dashboard_has_research_section_with_source_links():
    b = make(news=HACK, strategy=always())
    b.coordinator.on_bar("BTCUSDT", [C(1)], 100.0, NOW)
    snap = bot_snapshot(b.coordinator, b.research, NOW)
    assert snap["research"]["events"] and snap["recent_decisions"]
    page = render_html(snap)
    assert "<h1>Bybit-bot</h1>" in page and "id='research'" in page
    assert 'href="https://announcements.bybit.com/x"' in page or "href='https://announcements.bybit.com/x'" in page


def test_bot_runs_without_research():
    b = build_bot({"research_enabled": False}, strategy=always())
    assert b.research is None
    r = b.coordinator.on_bar("BTCUSDT", [C(1)], 100.0, NOW)
    assert r["approved"]
    assert "Research Agent not running" in render_html(bot_snapshot(b.coordinator, None, NOW))
