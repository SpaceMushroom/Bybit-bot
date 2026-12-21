from datetime import timedelta

from research_agent.dedup import ClusterItem, Deduplicator, canonical_url
from research_agent.models import SourceType, VerificationStatus
from research_agent.verification import TimestampValidator, Verifier

from .conftest import NOW


def ci(title, url, *, stype=SourceType.MAJOR_NEWS, rel=0.75, minutes_ago=10, original_url=None, body="",
       denial=False, assets=("BTC",), source=None, sent=0.0):
    return ClusterItem(provider="t", source_name=source or url.split("/")[2], source_type=stype, url=url,
                       original_url=original_url, title=title, body=body,
                       published_at=NOW - timedelta(minutes=minutes_ago), reliability=rel, assets=list(assets),
                       sentiment_score=sent, denial=denial)


def test_canonical_url_strips_tracking():
    assert canonical_url("http://www.Example.com/a/?utm_source=x&id=2#frag") == "https://example.com/a?id=2"


def test_similar_titles_cluster_and_different_ones_dont():
    d = Deduplicator()
    c1, new1 = d.add(ci("Exchange XYZ hacked for $200 million in bitcoin", "https://a.com/1"), "SECURITY_INCIDENT", "e1")
    c2, new2 = d.add(ci("XYZ exchange hacked for $200 million bitcoin", "https://b.com/2"), "SECURITY_INCIDENT", "e2")
    c3, new3 = d.add(ci("Fed holds interest rates", "https://c.com/3"), "MACRO", "e3")
    assert new1 and not new2 and new3
    assert c1 is c2 and c3 is not c1


def test_same_url_is_duplicate():
    d = Deduplicator()
    d.add(ci("A totally different title", "https://a.com/1?utm_source=tw"), "", "e1")
    c, new = d.add(ci("Other words entirely", "https://www.a.com/1"), "", "e2")
    assert not new and len(c.items) == 1


def test_syndicated_copies_are_not_independent_confirmation():
    d = Deduplicator()
    orig = "https://www.coindesk.com/story"
    for i, dom in enumerate(["x.com", "y.com", "z.com"]):
        d.add(ci("Big fund buys 10000 bitcoin", f"https://{dom}/s", original_url=orig, minutes_ago=10 - i), "", f"e{i}")
    c = next(iter(d.clusters.values()))
    assert c.independent_origins() == 1
    assert Verifier().verify(c).status == VerificationStatus.PARTIALLY_VERIFIED


def test_near_identical_body_counts_once():
    body = "Big fund announced on Monday that it purchased ten thousand bitcoin for its treasury, according to a filing " * 2
    d = Deduplicator()
    d.add(ci("Big fund buys 10000 bitcoin", "https://x.com/s", body=body), "", "e1")
    d.add(ci("Big fund buys 10000 bitcoin today", "https://y.com/s", body=body), "", "e2")
    assert next(iter(d.clusters.values())).independent_origins() == 1


def test_original_publication_is_earliest_and_primary_preferred():
    d = Deduplicator()
    d.add(ci("Bybit will list FOO token", "https://news.com/a", minutes_ago=5), "", "e1")
    d.add(ci("Bybit will list FOO token", "https://announcements.bybit.com/x", stype=SourceType.OFFICIAL_EXCHANGE,
             rel=0.95, minutes_ago=30), "", "e2")
    c = next(iter(d.clusters.values()))
    assert c.original().url == "https://announcements.bybit.com/x"


def test_verified_by_two_independent_origins():
    d = Deduplicator()
    d.add(ci("Fund buys 10000 bitcoin for treasury", "https://reuters.com/a"), "", "e1")
    d.add(ci("Fund buys 10000 bitcoin for its treasury", "https://bloomberg.com/b"), "", "e2")
    r = Verifier().verify(next(iter(d.clusters.values())))
    assert r.status == VerificationStatus.VERIFIED and r.independent_origins == 2


def test_social_never_confirms():
    d = Deduplicator()
    for i in range(5):
        d.add(ci("Exchange ABC hacked bitcoin drained", f"https://x{i}.com/p", stype=SourceType.SOCIAL, rel=0.25), "", f"e{i}")
    assert Verifier().verify(next(iter(d.clusters.values()))).status == VerificationStatus.UNVERIFIED


def test_primary_denial_marks_likely_false():
    d = Deduplicator()
    d.add(ci("Binance hacked bitcoin wallets drained", "https://blog.xyz/a", rel=0.55, stype=SourceType.NEWS_AGGREGATOR), "", "e1")
    c, new = d.add(ci("Binance denies rumors: wallets not hacked, funds safe", "https://binance.com/en/support/announcement/x",
                      stype=SourceType.OFFICIAL_EXCHANGE, rel=0.95, denial=True, minutes_ago=2), "", "e2")
    assert not new
    assert Verifier().verify(c).status == VerificationStatus.LIKELY_FALSE


def test_reliable_dispute_is_conflicting():
    d = Deduplicator()
    d.add(ci("Fund buys 10000 bitcoin for treasury", "https://reuters.com/a"), "", "e1")
    c, _ = d.add(ci("Fund denies it buys 10000 bitcoin, report false", "https://bloomberg.com/b", denial=True), "", "e2")
    assert Verifier().verify(c).status == VerificationStatus.CONFLICTING


def test_timestamp_validation():
    v = TimestampValidator()
    assert v.validate(None, NOW).flags == ["missing_publication_time"]
    fut = v.validate(NOW + timedelta(hours=2), NOW)
    assert fut.published_at == NOW and "future_publication_time" in fut.flags
    assert v.validate(NOW - timedelta(days=30), NOW).reject
    assert v.validate(NOW - timedelta(minutes=3), NOW).flags == []
