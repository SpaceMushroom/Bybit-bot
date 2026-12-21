from datetime import timedelta

from research_agent.classify import (
    RuleBasedClassifier, classify_category, classify_information_type, classify_sentiment, detect_assets,
    estimate_impact,
)
from research_agent.models import EventCategory, ImpactLevel, InformationType, Sentiment, SourceType

from .conftest import item


def test_detect_assets_handles_ambiguous_tickers():
    assert detect_assets("Bitcoin and Ethereum rally") == ["BTC", "ETH"]
    assert "SOL" not in detect_assets("the sol of the matter, link me")
    assert "SOL" in detect_assets("SOL jumps 10%")
    assert "LINK" in detect_assets("$link breaks out")
    assert detect_assets("no assets here", hints=["arb"]) == ["ARB"]


def test_categories():
    assert classify_category("Protocol X exploited for $20M") == EventCategory.SECURITY_INCIDENT
    assert classify_category("Exchange halts withdrawals after hack") == EventCategory.EXCHANGE_INCIDENT
    assert classify_category("Bybit will delist ABC") == EventCategory.DELISTING
    assert classify_category("SEC approves spot ETF") == EventCategory.ETF
    assert classify_category("FOMC holds interest rate steady") == EventCategory.MACRO
    assert classify_category("Ethereum hard fork scheduled") == EventCategory.NETWORK_UPGRADE
    assert classify_category("Cat pictures") == EventCategory.OTHER
    assert classify_category("anything", EventCategory.LISTING) == EventCategory.LISTING


def test_sentiment():
    assert classify_sentiment("DeFi protocol hacked, funds stolen")[0] == Sentiment.NEGATIVE
    assert classify_sentiment("ETF approved, record inflows")[0] == Sentiment.POSITIVE
    assert classify_sentiment("Weekly market wrap")[0] == Sentiment.NEUTRAL


def test_information_type():
    assert classify_information_type("Bybit will list X", SourceType.OFFICIAL_EXCHANGE) == InformationType.CONFIRMED
    assert classify_information_type("Exchange could list X, sources say", SourceType.MAJOR_NEWS) == InformationType.SPECULATION
    assert classify_information_type("Exchange lists X", SourceType.MAJOR_NEWS) == InformationType.REPORTED
    assert classify_information_type("X lists Y", SourceType.SOCIAL) == InformationType.SPECULATION


def test_impact_levels_and_speculation_downgrade():
    lvl, conf = estimate_impact(EventCategory.ETF, "SEC approves spot bitcoin ETF", ["BTC"], 0.75, InformationType.REPORTED)
    assert lvl == ImpactLevel.VERY_HIGH
    spec, sconf = estimate_impact(EventCategory.ETF, "SEC might approve ETF", ["BTC"], 0.75, InformationType.SPECULATION)
    assert spec.rank < lvl.rank and sconf < conf
    assert estimate_impact(EventCategory.OTHER, "x", [], 0.9, InformationType.REPORTED)[0] == ImpactLevel.UNKNOWN


def test_classification_is_deterministic():
    c = RuleBasedClassifier()
    it = item("Major exchange hacked, withdrawals suspended", "https://x.com/a")
    a = c.classify(it, it.title, "", 0.75)
    b = c.classify(it, it.title, "", 0.75)
    assert a == b
    assert a.category == EventCategory.EXCHANGE_INCIDENT
    assert a.impact == ImpactLevel.VERY_HIGH
    assert a.relevance_duration == timedelta(hours=24)


def test_exchange_reporting_own_incident():
    c = RuleBasedClassifier()
    it = item("Exchange suspends withdrawals after hot wallet hack", "https://ex.example/1", stype=SourceType.OFFICIAL_EXCHANGE)
    assert c.classify(it, it.title, "", 0.95).category == EventCategory.EXCHANGE_INCIDENT
    it2 = item("Protocol exploited for $5M", "https://ex.example/2", stype=SourceType.OFFICIAL_EXCHANGE)
    # An exchange announcing a third-party protocol exploit is not an incident at the exchange itself.
    assert c.classify(it2, it2.title, "", 0.95).category == EventCategory.SECURITY_INCIDENT
