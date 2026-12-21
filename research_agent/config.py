"""Build a ResearchAgent from a plain config dict (e.g. loaded from JSON/YAML).

API keys are never stored in config: config names the *environment variable*
holding each key. A provider whose key is missing is skipped (logged), so the
agent runs with whatever free/official sources are available.

Example::

    {
      "tracked_assets": ["BTC", "ETH", "SOL"],
      "cycle_interval_seconds": 120,
      "log_dir": "research_logs",
      "providers": {
        "bybit_announcements": {"enabled": true},
        "rss": [
          {"name": "fed_press", "url": "https://www.federalreserve.gov/feeds/press_all.xml",
           "source_name": "Federal Reserve", "source_type": "OFFICIAL_GOVERNMENT", "kind": "MACRO"}
        ],
        "cryptopanic": {"enabled": false, "token_env": "CRYPTOPANIC_TOKEN"},
        "coingecko": {"enabled": true, "key_env": "COINGECKO_DEMO_KEY"},
        "alternative_me": {"enabled": true},
        "macro_calendar": {"path": "config/macro_calendar.json"},
        "token_unlocks": {"path": "config/token_unlocks.json"}
      },
      "risk": {"macro_window_before_minutes": 15, "macro_window_after_minutes": 30}
    }
"""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path
from typing import Any

from .agent import AgentSettings, ResearchAgent
from .impact import MarketImpactAnalyzer
from .logbook import ResearchLog
from .models import EventCategory, ProviderKind, SourceType
from .providers.base import HttpClient, UrllibHttpClient
from .providers.macro import JsonCalendarProvider
from .providers.market import AlternativeMeFearGreedProvider, BybitKlineProvider, CoinGeckoProvider, CoinMarketCapProvider
from .providers.news import BybitAnnouncementsProvider, CryptoPanicProvider, RssFeedProvider
from .providers.onchain import GlassnodeExchangeFlowProvider, JsonFileOnChainProvider, TokenUnlockFileProvider
from .providers.social import RedditProvider, XRecentSearchProvider
from .risk import EventRiskConfig, MacroRule, RiskAction


def _env(name: str | None, env: dict[str, str]) -> str:
    return env.get(name, "") if name else ""


def build_agent(cfg: dict[str, Any], http: HttpClient | None = None, env: dict[str, str] | None = None,
                bus: Any = None) -> tuple[ResearchAgent, list[str]]:
    """Return (agent, skipped) where ``skipped`` lists providers not enabled for missing keys."""
    http = http or UrllibHttpClient()
    env = dict(os.environ) if env is None else env
    p = cfg.get("providers", {})
    skipped: list[str] = []
    news: list[Any] = []

    if p.get("bybit_announcements", {}).get("enabled", True):
        news.append(BybitAnnouncementsProvider(http))
    for r in p.get("rss", []):
        news.append(RssFeedProvider(
            http, name=r["name"], feed_url=r["url"], source_name=r["source_name"],
            source_type=SourceType(r.get("source_type", "MAJOR_NEWS")), kind=ProviderKind(r.get("kind", "NEWS")),
            category_hint=EventCategory(r["category"]) if r.get("category") else None,
            assets_hint=r.get("assets", []), terms_url=r.get("terms_url", "")))
    cp = p.get("cryptopanic", {})
    if cp.get("enabled"):
        tok = _env(cp.get("token_env", "CRYPTOPANIC_TOKEN"), env)
        if tok:
            news.append(CryptoPanicProvider(http, tok))
        else:
            skipped.append("cryptopanic")

    market = None
    cg, cmc = p.get("coingecko", {}), p.get("coinmarketcap", {})
    if cg.get("enabled"):
        market = CoinGeckoProvider(http, api_key=_env(cg.get("key_env", "COINGECKO_DEMO_KEY"), env), pro=cg.get("pro", False))
    elif cmc.get("enabled"):
        key = _env(cmc.get("key_env", "CMC_API_KEY"), env)
        market = CoinMarketCapProvider(http, key) if key else None
        if not key:
            skipped.append("coinmarketcap")

    fng = AlternativeMeFearGreedProvider(http) if p.get("alternative_me", {}).get("enabled") else None

    calendars = [JsonCalendarProvider(Path(p["macro_calendar"]["path"]))] if p.get("macro_calendar") else []

    onchain: list[Any] = []
    if p.get("token_unlocks"):
        onchain.append(TokenUnlockFileProvider(Path(p["token_unlocks"]["path"])))
    if p.get("onchain_file"):
        onchain.append(JsonFileOnChainProvider(Path(p["onchain_file"]["path"])))
    gn = p.get("glassnode", {})
    if gn.get("enabled"):
        key = _env(gn.get("key_env", "GLASSNODE_API_KEY"), env)
        onchain.append(GlassnodeExchangeFlowProvider(http, key)) if key else skipped.append("glassnode")

    social: list[Any] = []
    rd = p.get("reddit", {})
    if rd.get("enabled"):
        tok = _env(rd.get("token_env", "REDDIT_OAUTH_TOKEN"), env)
        social.append(RedditProvider(http, subreddits=rd.get("subreddits", ["CryptoCurrency"]), oauth_token=tok)) if tok else skipped.append("reddit")
    xx = p.get("x", {})
    if xx.get("enabled"):
        tok = _env(xx.get("token_env", "X_BEARER_TOKEN"), env)
        social.append(XRecentSearchProvider(http, tok)) if tok else skipped.append("x")

    r = cfg.get("risk", {})
    risk = EventRiskConfig(
        enabled=r.get("enabled", True),
        macro=MacroRule(window_before=timedelta(minutes=r.get("macro_window_before_minutes", 15)),
                        window_after=timedelta(minutes=r.get("macro_window_after_minutes", 30)),
                        action=RiskAction(r.get("macro_action", "BLOCK_NEW_ENTRIES"))),
        token_unlock_action=RiskAction(r.get("token_unlock_action", "WARN")),
        research_unavailable_action=RiskAction(r.get("research_unavailable_action", "WARN")),
    )
    settings = AgentSettings(
        tracked_assets=cfg.get("tracked_assets", AgentSettings().tracked_assets),
        cycle_interval=timedelta(seconds=cfg.get("cycle_interval_seconds", 120)),
    )
    impact = MarketImpactAnalyzer(
        tradable_pairs=set(cfg["tradable_pairs"]) if cfg.get("tradable_pairs") else None,
        candle_provider=BybitKlineProvider(http) if cfg.get("measure_reactions", True) else None,
    )
    agent = ResearchAgent(
        news, calendar_providers=calendars, onchain_providers=onchain, social_providers=social,
        market_provider=market, sentiment_index_provider=fng, settings=settings, risk_config=risk,
        impact=impact, log=ResearchLog(Path(cfg["log_dir"]) if cfg.get("log_dir") else None), bus=bus,
    )
    if skipped:
        agent.log.log("providers_skipped_missing_keys", providers=skipped)
    return agent, skipped
