"""Event classification (spec E).

The default classifier is deterministic and rule based, so the same input
always produces the same classification ("classifies events consistently").
An ML/LLM classifier can be plugged in through the ``Classifier`` protocol; its
output is still validated against the same enums, and the text it sees remains
untrusted data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Protocol

from .models import EventCategory, ImpactLevel, InformationType, RawItem, Sentiment, SourceType

# --- Asset detection --------------------------------------------------------

DEFAULT_ASSET_ALIASES: dict[str, list[str]] = {
    "BTC": ["bitcoin", "btc"],
    "ETH": ["ethereum", "ether", "eth"],
    "SOL": ["solana", "sol"],
    "XRP": ["xrp", "ripple"],
    "BNB": ["bnb", "binance coin"],
    "DOGE": ["dogecoin", "doge"],
    "ADA": ["cardano", "ada"],
    "AVAX": ["avalanche", "avax"],
    "LINK": ["chainlink"],
    "DOT": ["polkadot"],
    "TON": ["toncoin"],
    "TRX": ["tron", "trx"],
    "SUI": ["sui network", "sui"],
    "ARB": ["arbitrum"],
    "OP": ["optimism"],
    "USDT": ["tether", "usdt"],
    "USDC": ["usd coin", "usdc", "circle"],
}

# Short tickers that are also common English words only match in upper case.
_AMBIGUOUS = {"SOL", "OP", "TON", "ADA", "SUI", "LINK", "DOT"}


def detect_assets(text: str, aliases: dict[str, list[str]] | None = None, hints: list[str] | None = None) -> list[str]:
    aliases = aliases or DEFAULT_ASSET_ALIASES
    found: set[str] = {h.upper() for h in (hints or []) if h}
    lower = text.lower()
    for sym, names in aliases.items():
        if sym in _AMBIGUOUS:
            if re.search(rf"(?<![A-Za-z0-9$]){re.escape(sym)}(?![A-Za-z0-9])", text) or re.search(
                rf"\${re.escape(sym)}\b", text, re.IGNORECASE
            ):
                found.add(sym)
            names = [n for n in names if n.lower() != sym.lower()]
        for n in names:
            if re.search(rf"(?<![a-z0-9]){re.escape(n.lower())}(?![a-z0-9])", lower):
                found.add(sym)
                break
        if re.search(rf"\${re.escape(sym)}\b", text, re.IGNORECASE):
            found.add(sym)
    return sorted(found)


# --- Category ---------------------------------------------------------------

CATEGORY_KEYWORDS: list[tuple[EventCategory, list[str]]] = [
    (EventCategory.EXCHANGE_INCIDENT, ["withdrawals suspended", "withdrawal suspension", "suspend withdrawals",
                                        "suspends withdrawals", "suspended withdrawals", "pauses withdrawals",
                                        "withdrawals paused", "withdrawals halted", "halts withdrawals", "hot wallet", "exchange hacked", "exchange hack", "outage",
                                        "system maintenance", "insolvent", "insolvency"]),
    (EventCategory.SECURITY_INCIDENT, ["hack", "hacked", "exploit", "exploited", "drained", "breach",
                                        "vulnerability", "attack", "stolen", "rug pull", "compromised"]),
    (EventCategory.DELISTING, ["delist", "delisting", "will remove", "cease trading"]),
    (EventCategory.LISTING, ["will list", "lists ", "listing", "new listing", "launches spot trading",
                              "perpetual contract launch", "now available for trading"]),
    (EventCategory.ETF, ["etf", "exchange-traded fund", "spot etf"]),
    (EventCategory.REGULATORY, ["sec ", "s.e.c.", "cftc", "regulator", "regulation", "lawsuit", "ban ",
                                 "bans ", "sanction", "mica", "license", "licence", "court", "enforcement"]),
    (EventCategory.STABLECOIN, ["stablecoin", "depeg", "de-peg", "usdt", "usdc", "tether", "mint", "redemption"]),
    (EventCategory.TOKEN_UNLOCK, ["token unlock", "unlock", "vesting", "cliff"]),
    (EventCategory.NETWORK_UPGRADE, ["upgrade", "hard fork", "hardfork", "mainnet", "testnet", "network update",
                                      "protocol upgrade", "halving"]),
    (EventCategory.INSTITUTIONAL_ADOPTION, ["treasury", "institutional", "adds bitcoin", "buys bitcoin",
                                             "custody", "partnership", "adoption", "bank"]),
    (EventCategory.MACRO, ["federal reserve", "fed ", "fomc", "interest rate", "rate cut", "rate hike", "cpi",
                           "inflation", "nonfarm", "payrolls", "unemployment", "gdp", "dollar index", "dxy",
                           "ecb", "central bank"]),
    (EventCategory.WHALE_ACTIVITY, ["whale", "large transfer", "moved", "transferred"]),
]


EXCHANGE_SELF_MARKERS = ("wallet", "withdraw", "our platform", "unauthorized access", "user funds", "exchange")


def classify_category(text: str, hint: EventCategory | None = None) -> EventCategory:
    if hint is not None:
        return hint
    lower = f" {text.lower()} "
    for cat, kws in CATEGORY_KEYWORDS:
        if any(kw in lower for kw in kws):
            return cat
    return EventCategory.OTHER


# --- Sentiment --------------------------------------------------------------

POSITIVE_WORDS = {
    "approve", "approved", "approval", "list", "listing", "launch", "partnership", "adopt", "adoption",
    "bullish", "surge", "rally", "record", "upgrade", "inflow", "inflows", "gain", "gains", "integrate",
    "rate cut", "cuts rates", "buys", "accumulate", "growth", "wins", "dismissed",
}
NEGATIVE_WORDS = {
    "hack", "hacked", "exploit", "drained", "stolen", "delist", "delisting", "ban", "bans", "lawsuit",
    "sues", "charged", "fraud", "bearish", "crash", "plunge", "dump", "outflow", "outflows", "depeg",
    "suspend", "suspended", "halt", "halts", "rejected", "denied", "rate hike", "insolvent", "liquidation",
    "vulnerability", "outage", "breach", "sell-off", "selloff", "fine", "fined", "investigation",
}


def _count(words: set[str], lower: str) -> int:
    return sum(1 for w in words if re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", lower))


def classify_sentiment(text: str) -> tuple[Sentiment, float]:
    """Return sentiment and a score in [-1, 1]."""
    lower = text.lower()
    pos, neg = _count(POSITIVE_WORDS, lower), _count(NEGATIVE_WORDS, lower)
    if pos == 0 and neg == 0:
        return Sentiment.NEUTRAL, 0.0
    score = (pos - neg) / (pos + neg)
    if pos and neg and abs(score) < 0.34:
        return Sentiment.MIXED, score
    return (Sentiment.POSITIVE if score > 0 else Sentiment.NEGATIVE), score


# --- Information type -------------------------------------------------------

SPECULATION_MARKERS = [
    "rumor", "rumour", "reportedly considering", "could", "might", "may ", "speculat", "unconfirmed",
    "sources say", "according to sources", "insider", "leak", "allegedly", "possible", "potential",
    "expected to", "predict", "?",
]
REPORT_MARKERS = ["reported", "reports", "according to", "said in", "told", "per "]


def classify_information_type(text: str, source_type: SourceType) -> InformationType:
    lower = text.lower()
    if source_type.is_primary and not any(m in lower for m in ("rumor", "rumour", "unconfirmed")):
        return InformationType.CONFIRMED
    if any(m in lower for m in SPECULATION_MARKERS) or source_type == SourceType.SOCIAL:
        return InformationType.SPECULATION
    return InformationType.REPORTED


# --- Impact -----------------------------------------------------------------

CATEGORY_BASE_IMPACT: dict[EventCategory, ImpactLevel] = {
    EventCategory.EXCHANGE_INCIDENT: ImpactLevel.VERY_HIGH,
    EventCategory.SECURITY_INCIDENT: ImpactLevel.HIGH,
    EventCategory.ETF: ImpactLevel.HIGH,
    EventCategory.REGULATORY: ImpactLevel.HIGH,
    EventCategory.MACRO: ImpactLevel.HIGH,
    EventCategory.DELISTING: ImpactLevel.HIGH,
    EventCategory.LISTING: ImpactLevel.MEDIUM,
    EventCategory.STABLECOIN: ImpactLevel.MEDIUM,
    EventCategory.TOKEN_UNLOCK: ImpactLevel.MEDIUM,
    EventCategory.NETWORK_UPGRADE: ImpactLevel.MEDIUM,
    EventCategory.INSTITUTIONAL_ADOPTION: ImpactLevel.MEDIUM,
    EventCategory.WHALE_ACTIVITY: ImpactLevel.LOW,
    EventCategory.ONCHAIN: ImpactLevel.LOW,
    EventCategory.SOCIAL: ImpactLevel.LOW,
    EventCategory.PROJECT_ANNOUNCEMENT: ImpactLevel.LOW,
    EventCategory.MARKET: ImpactLevel.LOW,
    EventCategory.OTHER: ImpactLevel.UNKNOWN,
}

CATEGORY_DURATION: dict[EventCategory, timedelta] = {
    EventCategory.EXCHANGE_INCIDENT: timedelta(hours=24),
    EventCategory.SECURITY_INCIDENT: timedelta(hours=24),
    EventCategory.ETF: timedelta(hours=48),
    EventCategory.REGULATORY: timedelta(hours=48),
    EventCategory.MACRO: timedelta(hours=12),
    EventCategory.DELISTING: timedelta(days=7),
    EventCategory.LISTING: timedelta(hours=24),
    EventCategory.STABLECOIN: timedelta(hours=24),
    EventCategory.TOKEN_UNLOCK: timedelta(days=3),
    EventCategory.NETWORK_UPGRADE: timedelta(days=2),
    EventCategory.INSTITUTIONAL_ADOPTION: timedelta(hours=24),
    EventCategory.WHALE_ACTIVITY: timedelta(hours=6),
    EventCategory.ONCHAIN: timedelta(hours=6),
    EventCategory.SOCIAL: timedelta(hours=4),
    EventCategory.PROJECT_ANNOUNCEMENT: timedelta(hours=24),
    EventCategory.MARKET: timedelta(hours=4),
    EventCategory.OTHER: timedelta(hours=6),
}

MAJOR_ASSETS = {"BTC", "ETH", "USDT", "USDC"}
SEVERITY_ESCALATORS = ["billion", "$1b", "largest", "emergency", "all withdrawals", "bankrupt", "insolven",
                       "approves spot", "approved spot", "depeg"]


def _shift(level: ImpactLevel, steps: int) -> ImpactLevel:
    order = [ImpactLevel.LOW, ImpactLevel.MEDIUM, ImpactLevel.HIGH, ImpactLevel.VERY_HIGH]
    if level == ImpactLevel.UNKNOWN:
        return level
    idx = max(0, min(len(order) - 1, order.index(level) + steps))
    return order[idx]


def estimate_impact(
    category: EventCategory,
    text: str,
    assets: list[str],
    reliability: float,
    info_type: InformationType,
) -> tuple[ImpactLevel, float]:
    """Return an *estimated* impact level and confidence in [0, 1].

    Estimates are not predictions of outcomes; confidence reflects how sure we
    are of the classification, bounded by the source reliability.
    """
    level = CATEGORY_BASE_IMPACT.get(category, ImpactLevel.UNKNOWN)
    lower = text.lower()
    if any(k in lower for k in SEVERITY_ESCALATORS):
        level = _shift(level, +1)
    if assets and set(assets) & MAJOR_ASSETS and category in (
        EventCategory.ETF, EventCategory.REGULATORY, EventCategory.SECURITY_INCIDENT, EventCategory.STABLECOIN
    ):
        level = _shift(level, +1)
    if info_type == InformationType.SPECULATION:
        level = _shift(level, -1)
    conf = reliability
    if info_type == InformationType.SPECULATION:
        conf *= 0.5
    elif info_type == InformationType.REPORTED:
        conf *= 0.85
    if level == ImpactLevel.UNKNOWN:
        conf = min(conf, 0.2)
    return level, round(conf, 3)


@dataclass
class Classification:
    category: EventCategory
    assets: list[str]
    sentiment: Sentiment
    sentiment_score: float
    information_type: InformationType
    impact: ImpactLevel
    impact_confidence: float
    relevance_duration: timedelta
    flags: list[str] = field(default_factory=list)


class Classifier(Protocol):
    def classify(self, item: RawItem, title: str, body: str, reliability: float) -> Classification: ...


@dataclass
class RuleBasedClassifier:
    asset_aliases: dict[str, list[str]] = field(default_factory=lambda: dict(DEFAULT_ASSET_ALIASES))

    def classify(self, item: RawItem, title: str, body: str, reliability: float) -> Classification:
        text = f"{title}. {body}"
        category = classify_category(text, item.category_hint)
        if (category == EventCategory.SECURITY_INCIDENT and item.source_type == SourceType.OFFICIAL_EXCHANGE
                and any(k in text.lower() for k in EXCHANGE_SELF_MARKERS)):
            # An exchange reporting an incident affecting its own wallets/platform.
            category = EventCategory.EXCHANGE_INCIDENT
        assets = detect_assets(text, self.asset_aliases, item.assets_hint)
        sentiment, score = classify_sentiment(title or body)
        info = classify_information_type(text, item.source_type)
        impact, conf = estimate_impact(category, text, assets, reliability, info)
        return Classification(
            category=category,
            assets=assets,
            sentiment=sentiment,
            sentiment_score=score,
            information_type=info,
            impact=impact,
            impact_confidence=conf,
            relevance_duration=CATEGORY_DURATION.get(category, timedelta(hours=6)),
        )
