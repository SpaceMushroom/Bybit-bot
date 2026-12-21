from datetime import timedelta

from research_agent.models import ImpactLevel, OnChainObservation, SocialPost
from research_agent.onchain import EconomicCalendar, OnChainAnalyzer
from research_agent.models import EconomicEvent
from research_agent.social import SocialAnalyzer

from .conftest import NOW


def post(i, text, author=None, minutes_ago=5, acct_age_days=400, followers=500):
    return SocialPost(f"p{i}", "x", author or f"user{i}", text, NOW - timedelta(minutes=minutes_ago),
                      f"https://x.com/u/status/{i}", NOW - timedelta(days=acct_age_days), followers, engagement=i)


def test_spam_new_accounts_and_duplicates_flagged():
    posts = [post(1, "Free BTC giveaway, DM me now!"), post(2, "Bitcoin looks strong", acct_age_days=3),
             post(3, "Huge news: ETH upgrade approved, record inflows expected soon"),
             post(4, "Huge news: ETH upgrade approved, record inflows expected soon")]
    flags = SocialAnalyzer().flag_posts(posts)
    assert "spam_pattern" in flags["p1"]
    assert "new_account" in flags["p2"]
    assert "duplicate_content" in flags["p3"] and "duplicate_content" in flags["p4"]


def test_coordinated_promotion_detected():
    text = "$SOL is about to explode 100x, buy before it's too late, guaranteed gains"
    posts = [post(i, text, minutes_ago=i) for i in range(8)]
    rep = SocialAnalyzer().analyze(posts, NOW)
    s = rep.assets["SOL"]
    assert s.coordinated_promotion and s.suspicious_share == 1.0 and s.authentic_posts == 0
    assert rep.can_trigger_trade is False


def test_volume_spike_and_sentiment():
    a = SocialAnalyzer()
    a.history["BTC"] = [2, 3, 2, 3, 2, 3, 2]
    posts = [post(i, f"Bitcoin rally continues, record gains number {i} {'x' * i}") for i in range(30)]
    s = a.analyze(posts, NOW).assets["BTC"]
    assert s.volume_spike and s.avg_sentiment > 0


def test_whale_alert_separates_fact_from_assumption():
    o = OnChainObservation("o1", "EXCHANGE_INFLOW", "BTC", 3000, 3e8, NOW, "https://explorer/tx", "Explorer",
                           tx_hash="0xabc", to_label="Exchange", confirmed=True, inferred_purpose="likely selling")
    a = OnChainAnalyzer().assess(o, NOW)
    assert a.fact.startswith("Confirmed on-chain") and "purpose unknown" in a.interpretation
    assert "(assumption)" in a.interpretation and a.trade_signal is None and a.interpretation_is_assumption


def test_small_transfers_ignored_and_unlock_window():
    small = OnChainObservation("o2", "LARGE_TRANSFER", "ETH", 10, 30000, NOW, "https://x", "s")
    assert OnChainAnalyzer().assess(small, NOW) is None
    unlock = OnChainObservation("u", "TOKEN_UNLOCK", "ARB", 1e8, 9e7, NOW, "https://x", "s", scheduled_for=NOW + timedelta(days=2))
    far = OnChainObservation("u2", "TOKEN_UNLOCK", "ARB", 1e8, 9e7, NOW, "https://x", "s", scheduled_for=NOW + timedelta(days=30))
    a = OnChainAnalyzer().assess_all([unlock, far], NOW)
    assert len(a) == 1 and a[0].severity == ImpactLevel.HIGH


def test_economic_calendar():
    c = EconomicCalendar()
    c.update([EconomicEvent("a", "CPI", "US", NOW + timedelta(days=1), ImpactLevel.HIGH, "https://bls.gov", "BLS"),
              EconomicEvent("b", "Old", "US", NOW - timedelta(days=5), ImpactLevel.HIGH, "https://bls.gov", "BLS")])
    assert [e.name for e in c.upcoming(NOW)] == ["CPI"]
    c.prune(NOW)
    assert "b" not in c.events
