from datetime import datetime, timedelta, timezone

from backtest.macro_events import us_macro_events
from backtest.research_filter_backtest import Bar, run, stats
from research_agent.models import EconomicEvent, ImpactLevel
from research_agent.risk import EventRiskAdvisor, EventRiskConfig, MacroRule

T0 = datetime(2026, 3, 1, tzinfo=timezone.utc)


def bars(n=200):
    return [Bar(T0 + timedelta(minutes=15 * i), 100, 100.5, 99.5, 100) for i in range(n)]


def test_macro_calendar_is_utc_and_complete():
    ev = us_macro_events()
    assert {e.category for e in ev} == {"FOMC", "CPI", "NFP"}
    fomc = next(e for e in ev if e.event_id == "fomc202401-31")
    assert fomc.scheduled_at.hour == 19 and fomc.scheduled_at.tzinfo is not None  # 14:00 ET in winter


def test_research_filter_blocks_entry_inside_event_window_only():
    b = bars()
    ev = [EconomicEvent("x", "US CPI", "US", b[11].t + timedelta(minutes=5), ImpactLevel.HIGH, "https://www.bls.gov", "BLS", "CPI")]
    sig = {10: "LONG", 100: "LONG"}  # first entry at bar 11 (inside window), second far away
    adv = EventRiskAdvisor(EventRiskConfig(rules=[], macro=MacroRule()))
    without = run("BTCUSDT", b, sig, None, ev, hold_bars=4)
    with_r = run("BTCUSDT", b, sig, adv, ev, hold_bars=4)
    assert [t["t"] for t in without] == [b[11].t, b[101].t]
    assert [t["t"] for t in with_r] == [b[101].t]


def test_stop_loss_and_costs():
    b = bars()
    b[12] = Bar(b[12].t, 100, 100, 97, 98)  # 3% drop hits the 2% stop
    t = run("BTCUSDT", b, {10: "LONG"}, None, [], hold_bars=10)[0]
    assert round(t["ret"], 3) == round((-0.02 - 2 * (0.00055 + 0.0002)) * 100, 3)
    assert stats([t["ret"]])["stop_outs"] == 1
