from datetime import timedelta

import pytest

from research_agent.models import EventCategory, SourceType
from research_agent.providers.base import HealthState, ProviderError, RateLimitExceeded, ResilientProvider, TokenBucket
from research_agent.providers.macro import StaticCalendarProvider, parse_calendar
from research_agent.providers.market import (
    parse_bybit_klines, parse_cmc_quotes, parse_coingecko_simple_price, parse_fear_greed,
)
from research_agent.providers.news import (
    BybitAnnouncementsProvider, CryptoPanicProvider, RssFeedProvider, parse_bybit_announcements, parse_feed,
)
from research_agent.providers.onchain import parse_glassnode_netflow, parse_observations
from research_agent.providers.social import parse_reddit_listing, parse_x_search
from research_agent.providers.static import StaticNewsProvider

from .conftest import NOW, FakeHttp, load_fixture


def test_bybit_announcements_parse_and_since_filter():
    http = FakeHttp({"/v5/announcements/index": load_fixture("bybit_announcements.json")})
    items = BybitAnnouncementsProvider(http).fetch(since=NOW - timedelta(days=2))
    assert len(items) == 2  # old notice filtered out
    d = items[0]
    assert d.source_type == SourceType.OFFICIAL_EXCHANGE and d.category_hint == EventCategory.DELISTING
    assert d.url.startswith("https://announcements.bybit.com/") and d.published_at == NOW - timedelta(hours=1)
    assert items[1].category_hint == EventCategory.LISTING and "starts_at" in items[1].extra
    assert http.calls[0][1]["locale"] == "en-US"


def test_bybit_error_code_raises():
    with pytest.raises(ProviderError):
        parse_bybit_announcements({"retCode": 10001, "retMsg": "bad"}, None)


def test_cryptopanic_parse():
    http = FakeHttp({"cryptopanic.com/api": load_fixture("cryptopanic.json")})
    items = CryptoPanicProvider(http, "tok").fetch()
    assert [i.source_type for i in items] == [SourceType.MAJOR_NEWS, SourceType.NEWS_AGGREGATOR, SourceType.SOCIAL]
    assert items[0].original_url.startswith("https://www.coindesk.com/") and items[0].assets_hint == ["SOL"]


def test_cryptopanic_requires_token():
    with pytest.raises(ProviderError):
        CryptoPanicProvider(FakeHttp(), "").fetch()


def test_rss_and_atom():
    rss = RssFeedProvider(FakeHttp({"fed": load_fixture("feed_rss.xml")}), name="fed", feed_url="https://fed/feed",
                          source_name="Federal Reserve", source_type=SourceType.OFFICIAL_GOVERNMENT)
    items = rss.fetch(since=NOW - timedelta(days=1))
    assert len(items) == 1 and items[0].title == "Federal Reserve issues FOMC statement"
    assert rss.info.official
    atom = parse_feed(load_fixture("feed_atom.xml"))
    assert atom[0]["link"] == "https://blog.ethereum.org/2026/12/20/fusaka-mainnet"


def test_feed_rejects_entities():
    evil = '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
    with pytest.raises(ProviderError):
        parse_feed(evil)


def test_market_parsers():
    cg = parse_coingecko_simple_price({"bitcoin": {"usd": 100000, "usd_24h_change": -6.1, "usd_24h_vol": 1e9,
                                                   "last_updated_at": 1797768000}}, {"bitcoin": "BTC"})
    assert cg["BTC"].price == 100000 and cg["BTC"].change_24h_pct == -6.1
    cmc = parse_cmc_quotes({"data": {"ETH": [{"quote": {"USD": {"price": 4000, "percent_change_24h": 2}}}]}})
    assert cmc["ETH"].price == 4000
    fg = parse_fear_greed({"data": [{"value": "25", "value_classification": "Extreme Fear", "timestamp": "1797768000"}]})
    assert fg[0].value == 25
    k = parse_bybit_klines({"retCode": 0, "result": {"list": [["1797771600000", "2", "3", "1", "2.5", "10"],
                                                              ["1797768000000", "1", "2", "1", "2", "5"]]}})
    assert k[0].close == 2 and k[1].close == 2.5  # sorted oldest first


def test_calendar_requires_source_url():
    rows = [{"name": "FOMC rate decision", "scheduled_at": "2026-12-21T19:00:00Z", "expected_impact": "very_high",
             "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"},
            {"name": "No source", "scheduled_at": "2026-12-21T19:00:00Z"}]
    evs = parse_calendar(rows)
    assert len(evs) == 1 and evs[0].expected_impact.value == "VERY_HIGH"
    assert len(StaticCalendarProvider(rows).events(NOW, NOW + timedelta(days=2))) == 1


def test_onchain_parsers_keep_purpose_as_assumption():
    obs = parse_observations([{"asset": "btc", "amount": 5000, "amount_usd": 5e8, "observed_at": "2026-12-20T11:00:00Z",
                               "source_url": "https://explorer/tx/1", "tx_hash": "0x1", "inferred_purpose": "selling"},
                              {"asset": "eth", "observed_at": "2026-12-20T11:00:00Z", "source_url": "https://x"}], "test")
    assert obs[0].confirmed and obs[0].inference_is_assumption and obs[0].asset == "BTC"
    assert not obs[1].confirmed  # no tx hash -> not confirmed
    gn = parse_glassnode_netflow([{"t": 1797764400, "v": 8000}, {"t": 1797768000, "v": 10}], "BTC", 5000)
    assert len(gn) == 1 and gn[0].kind == "EXCHANGE_INFLOW"


def test_social_parsers():
    r = parse_reddit_listing({"data": {"children": [{"data": {"id": "a", "author": "u", "title": "BTC up",
                                                              "selftext": "", "created_utc": 1797768000, "permalink": "/r/x/a", "score": 5}}]}})
    assert r[0].url == "https://www.reddit.com/r/x/a"
    x = parse_x_search({"data": [{"id": "1", "text": "ETH", "created_at": "2026-12-20T11:00:00Z", "author_id": "9",
                                  "public_metrics": {"like_count": 3}}],
                        "includes": {"users": [{"id": "9", "username": "bob", "created_at": "2026-12-01T00:00:00Z",
                                                "public_metrics": {"followers_count": 3}}]}})
    assert x[0].author == "bob" and x[0].author_followers == 3


def test_resilient_provider_isolates_errors_and_opens_circuit():
    p = StaticNewsProvider("flaky", fail=True)
    rp = ResilientProvider(p, failure_threshold=2, base_cooldown=timedelta(minutes=5))
    assert rp.fetch(now=NOW) == [] and rp.health.state == HealthState.DEGRADED
    assert rp.fetch(now=NOW) == [] and rp.health.state == HealthState.DOWN
    calls = rp.health.total_calls
    rp.fetch(now=NOW + timedelta(minutes=1))  # circuit open: not called
    assert rp.health.total_calls == calls
    p.fail = False
    rp.fetch(now=NOW + timedelta(minutes=6))
    assert rp.health.state == HealthState.HEALTHY and rp.health.consecutive_failures == 0


def test_resilient_provider_handles_rate_limit_error():
    class P:
        info = StaticNewsProvider("x").info

        def fetch(self, since=None):
            raise RateLimitExceeded("429")

    rp = ResilientProvider(P())
    assert rp.fetch(now=NOW) == [] and "429" in rp.health.last_error


def test_token_bucket():
    t = [0.0]
    b = TokenBucket(rate_per_minute=2, clock=lambda: t[0])
    assert b.try_acquire() and b.try_acquire() and not b.try_acquire()
    t[0] = 30.0
    assert b.try_acquire()


def test_disabled_provider_returns_nothing():
    rp = ResilientProvider(StaticNewsProvider("x"), enabled=False)
    assert rp.fetch(now=NOW) == [] and rp.health.state == HealthState.DISABLED
