from datetime import timedelta

from research_agent.evaluation import InfluenceController, PerformanceTracker, TradeOutcome
from research_agent.impact import HistoricalReactionStore, MarketImpactAnalyzer
from research_agent.models import (
    EventCategory, ImpactLevel, InformationType, ResearchEvent, Sentiment, SourceType, VerificationStatus,
)
from research_agent.providers.market import Candle

from .conftest import NOW


def ev(eid="e1", category=EventCategory.ETF, sentiment=Sentiment.POSITIVE, impact=ImpactLevel.HIGH,
       verification=VerificationStatus.VERIFIED, assets=("BTC",), lag_s=30, at=NOW):
    return ResearchEvent(eid, list(assets), category, "https://s", "s", SourceType.MAJOR_NEWS, 0.8,
                         at, at + timedelta(seconds=lag_s), "t", "", sentiment, impact, 0.7, timedelta(hours=24),
                         verification, InformationType.REPORTED)


def test_tracker_metrics():
    t = PerformanceTracker()
    t.record_event(ev("a", lag_s=10))
    t.record_event(ev("b", verification=VerificationStatus.UNVERIFIED, lag_s=50))
    t.record_event(ev("a"))  # same event again: not double counted
    t.mark_false_positive("a")
    s = t.summary()
    assert s["events_detected"] == 2
    assert s["verification_rate"] == 0.0 and s["false_positive_rate"] == 0.5
    assert s["detection_latency_s"]["median"] == 30.0


def _trades(n, sup_ret, other_ret, mode="paper"):
    out = []
    for i in range(n):
        sup = i % 2 == 0
        jitter = (i % 5) * 0.01
        out.append(TradeOutcome(f"t{i}", "BTCUSDT", NOW, (sup_ret if sup else other_ret) + jitter, mode,
                                research_confirmation="SUPPORTS" if sup else "NONE"))
    return out


def test_influence_increases_with_measurable_benefit():
    t = PerformanceTracker()
    for x in _trades(40, 1.0, -0.5):
        t.record_trade(x)
    c = InfluenceController(weight=0.5)
    assert c.update(t, NOW) == 0.6
    assert t.signal_contribution("paper")["confirmation_t_stat"] > 1


def test_influence_reduced_then_disabled_without_benefit():
    t = PerformanceTracker()
    for x in _trades(40, 0.1, 0.1):
        t.record_trade(x)
    c = InfluenceController(weight=0.5)
    for _ in range(5):
        c.update(t, NOW)
    assert c.disabled and c.history[-1]["reason"].startswith("no measurable benefit")


def test_influence_ignores_live_and_needs_samples():
    t = PerformanceTracker()
    for x in _trades(40, 1.0, -0.5, mode="live"):
        t.record_trade(x)  # live results are not used to tune influence
    c = InfluenceController(weight=0.5)
    assert c.update(t, NOW) == 0.5 and c.history[-1]["reason"] == "insufficient samples"


def test_filter_contribution():
    t = PerformanceTracker()
    for i in range(10):
        t.record_trade(TradeOutcome(f"a{i}", "BTCUSDT", NOW, 0.5 + i * 0.01, "backtest_oos"))
        t.record_trade(TradeOutcome(f"b{i}", "BTCUSDT", NOW, -2 - i * 0.01, "backtest_oos", research_action="BLOCK_NEW_ENTRIES"))
    c = t.signal_contribution("backtest_oos")
    assert c["blocked_trades"] == 10 and c["filtered_mean_return_pct"] > c["baseline_mean_return_pct"]


def candles(start, closes):
    return [Candle(start + timedelta(hours=i), c, c * 1.01, c * 0.99, c, 1) for i, c in enumerate(closes)]


def test_historical_reaction_measurement_and_stats():
    store = HistoricalReactionStore(min_samples=3)
    for k in range(3):
        t0 = NOW - timedelta(days=10 + k)
        s = store.measure(ev(f"e{k}", at=t0), "BTC", candles(t0 - timedelta(hours=1), [100] * 2 + [102] * 4 + [105] * 20))
        assert s and s.returns["24h"] == 5.0
    st = store.stats(EventCategory.ETF, "BTC")
    assert st["sufficient_data"] and st["sentiment_hit_rate_24h"] == 1.0
    assert not store.stats(EventCategory.MACRO)["sufficient_data"]


def test_impact_analysis_is_an_estimate():
    a = MarketImpactAnalyzer(tradable_pairs={"BTCUSDT", "ETHUSDT"})
    r = a.analyze(ev(category=EventCategory.EXCHANGE_INCIDENT, sentiment=Sentiment.NEGATIVE, impact=ImpactLevel.VERY_HIGH, assets=()))
    assert r["relevant_pairs"] == ["BTCUSDT", "ETHUSDT"]
    assert r["liquidity"] == "MAY_DETERIORATE" and r["possible_regime_change"] == "POSSIBLE_RISK_OFF"
    assert "not a prediction" in r["disclaimer"]
    u = a.analyze(ev(verification=VerificationStatus.UNVERIFIED))
    assert u["potential_price_impact"]["direction_bias"].endswith("_UNCONFIRMED")


def test_stablecoin_pairs():
    r = MarketImpactAnalyzer().analyze(ev(category=EventCategory.STABLECOIN, assets=("USDT",)))
    assert r["relevant_pairs"] == ["BTCUSDT", "ETHUSDT"]


def test_measure_matured_with_candle_provider():
    class CP:
        def candles(self, symbol, start, end, interval_minutes=60):
            return candles(start, [100] * 3 + [110] * 30)

    a = MarketImpactAnalyzer(candle_provider=CP())
    e = ev(at=NOW - timedelta(days=2))
    a.track(e)
    out = a.measure_matured(NOW)
    assert len(out) == 1 and out[0].returns["1h"] > 0 and not a._pending
