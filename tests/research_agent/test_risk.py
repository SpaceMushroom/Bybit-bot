from datetime import timedelta

import pytest

from research_agent.models import (
    EconomicEvent, EventCategory, ImpactLevel, InformationType, OnChainObservation, ResearchEvent, Sentiment,
    SourceType, VerificationStatus,
)
from research_agent.onchain import WhaleAlert
from research_agent.risk import (
    EventRiskAdvisor, EventRiskConfig, RiskAction, RiskAdvice, RiskRule, ShieldResearchHook, TradeIntent, base_asset,
)

from .conftest import NOW


def ev(category, impact=ImpactLevel.HIGH, assets=("BTC",), sentiment=Sentiment.NEGATIVE,
       verification=VerificationStatus.VERIFIED, minutes_ago=10, eid="e1"):
    return ResearchEvent(
        event_id=eid, assets=list(assets), category=category, source_url="https://src/1", source_name="s",
        source_type=SourceType.MAJOR_NEWS, source_reliability=0.8, published_at=NOW - timedelta(minutes=minutes_ago),
        detected_at=NOW, title="t", description="", sentiment=sentiment, impact=impact, impact_confidence=0.7,
        relevance_duration=timedelta(hours=24), verification=verification, information_type=InformationType.REPORTED)


def advise(events=(), macro=(), whales=(), abnormal=(), symbol="BTCUSDT", cfg=None):
    return EventRiskAdvisor(cfg or EventRiskConfig()).assess(symbol, NOW, events, macro, whales, abnormal, NOW)


def test_base_asset():
    assert base_asset("BTCUSDT") == "BTC" and base_asset("eth-usdc") == "ETH" and base_asset("SOL/USDT") == "SOL"


def test_no_events_allows():
    a = advise()
    assert a.action == RiskAction.ALLOW and a.size_multiplier == 1.0


def test_exchange_incident_blocks_globally():
    a = advise([ev(EventCategory.EXCHANGE_INCIDENT, ImpactLevel.VERY_HIGH, assets=())], symbol="DOGEUSDT")
    assert a.action == RiskAction.BLOCK_NEW_ENTRIES and a.size_multiplier == 0 and a.until is not None


def test_security_incident_blocks_only_affected_asset():
    e = ev(EventCategory.SECURITY_INCIDENT, assets=("SOL",))
    assert advise([e], symbol="SOLUSDT").action == RiskAction.BLOCK_NEW_ENTRIES
    assert advise([e], symbol="BTCUSDT").action == RiskAction.ALLOW


def test_unverified_events_only_warn():
    e = ev(EventCategory.SECURITY_INCIDENT, verification=VerificationStatus.UNVERIFIED)
    assert advise([e]).action == RiskAction.WARN


def test_likely_false_events_are_ignored():
    e = ev(EventCategory.SECURITY_INCIDENT, verification=VerificationStatus.LIKELY_FALSE)
    assert advise([e]).action == RiskAction.ALLOW


def test_window_expiry():
    e = ev(EventCategory.SECURITY_INCIDENT, minutes_ago=5 * 60)  # rule window is 4h
    assert advise([e]).action == RiskAction.ALLOW


def test_restrict_reduces_size():
    e = ev(EventCategory.STABLECOIN, assets=("USDT",))
    a = advise([e])
    assert a.action == RiskAction.RESTRICT and a.size_multiplier == 0.5


def test_macro_window_blocks_before_and_after():
    m = EconomicEvent("m1", "FOMC", "US", NOW + timedelta(minutes=10), ImpactLevel.VERY_HIGH, "https://fed", "Fed")
    assert advise(macro=[m]).action == RiskAction.BLOCK_NEW_ENTRIES
    later = EconomicEvent("m2", "FOMC", "US", NOW + timedelta(hours=3), ImpactLevel.VERY_HIGH, "https://fed", "Fed")
    assert advise(macro=[later]).action == RiskAction.ALLOW


def test_token_unlock_and_abnormal_volatility_warn():
    o = OnChainObservation("u1", "TOKEN_UNLOCK", "ARB", 1e8, 1e8, NOW, "https://x", "s", scheduled_for=NOW + timedelta(days=1))
    a = advise(whales=[WhaleAlert(o, ImpactLevel.HIGH, "unlock", "x")], symbol="ARBUSDT")
    assert a.action == RiskAction.WARN
    assert advise(abnormal=["BTC"]).action == RiskAction.WARN


def test_stale_research_warns_but_does_not_block():
    a = EventRiskAdvisor().assess("BTCUSDT", NOW, [], [], [], [], last_research_update=None)
    assert a.action == RiskAction.WARN and a.size_multiplier == 1.0


def test_rule_cannot_increase_size():
    with pytest.raises(ValueError):
        RiskRule("bad", RiskAction.RESTRICT, size_multiplier=1.5)


def test_disabled_controls():
    assert advise([ev(EventCategory.EXCHANGE_INCIDENT)], cfg=EventRiskConfig(enabled=False)).action == RiskAction.ALLOW


def test_shield_hook_recommends_reject_but_never_blocks_exits():
    adv = RiskAdvice("BTCUSDT", RiskAction.BLOCK_NEW_ENTRIES, 0.0, ["hack"], ["e1"], None, NOW)
    hook = ShieldResearchHook(lambda s: adv)
    assert hook.evaluate(TradeIntent("BTCUSDT", "Buy")).recommend_reject
    exit_ = hook.evaluate(TradeIntent("BTCUSDT", "Sell", reduce_only=True))
    assert not exit_.recommend_reject and exit_.size_multiplier == 1.0


def test_shield_hook_survives_research_errors():
    def boom(_):
        raise RuntimeError("down")

    r = ShieldResearchHook(boom).evaluate(TradeIntent("BTCUSDT", "Buy"))
    assert not r.recommend_reject and r.advice.action == RiskAction.WARN


def test_precautionary_rule_needs_a_reliable_origin():
    partial = ev(EventCategory.EXCHANGE_INCIDENT, ImpactLevel.VERY_HIGH, verification=VerificationStatus.PARTIALLY_VERIFIED)
    rumour = ev(EventCategory.EXCHANGE_INCIDENT, ImpactLevel.VERY_HIGH, verification=VerificationStatus.UNVERIFIED)
    assert advise([partial]).action == RiskAction.BLOCK_NEW_ENTRIES
    assert advise([rumour]).action == RiskAction.WARN  # a social rumour can't halt trading
