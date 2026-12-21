"""Core data model for the Research Agent.

Everything produced by the Research Agent is *advisory intelligence*. Nothing in
this module (or package) represents an order or an instruction to trade.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


class ImpactLevel(str, Enum):
    VERY_HIGH = "VERY_HIGH"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNKNOWN = "UNKNOWN"

    @property
    def rank(self) -> int:
        return {"UNKNOWN": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "VERY_HIGH": 4}[self.value]

    def at_least(self, other: "ImpactLevel") -> bool:
        return self.rank >= other.rank


class Sentiment(str, Enum):
    POSITIVE = "POSITIVE"
    NEGATIVE = "NEGATIVE"
    NEUTRAL = "NEUTRAL"
    MIXED = "MIXED"
    UNKNOWN = "UNKNOWN"


class InformationType(str, Enum):
    """How certain the *content* is, independent of verification."""

    CONFIRMED = "CONFIRMED"  # stated by the primary/official source itself
    REPORTED = "REPORTED"  # reported by a third party (news outlet, aggregator)
    SPECULATION = "SPECULATION"  # rumours, "could", "may", social chatter


class VerificationStatus(str, Enum):
    VERIFIED = "VERIFIED"  # primary source, or >=2 independent reliable origins
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"  # one reliable non-primary origin
    UNVERIFIED = "UNVERIFIED"
    CONFLICTING = "CONFLICTING"  # sources disagree
    LIKELY_FALSE = "LIKELY_FALSE"  # denied by primary source / failed checks
    EXPIRED = "EXPIRED"


class EventCategory(str, Enum):
    LISTING = "LISTING"
    DELISTING = "DELISTING"
    NETWORK_UPGRADE = "NETWORK_UPGRADE"
    SECURITY_INCIDENT = "SECURITY_INCIDENT"  # hacks, exploits, breaches
    EXCHANGE_INCIDENT = "EXCHANGE_INCIDENT"  # outages, withdrawal halts, exchange hacks
    REGULATORY = "REGULATORY"
    INSTITUTIONAL_ADOPTION = "INSTITUTIONAL_ADOPTION"
    ETF = "ETF"
    STABLECOIN = "STABLECOIN"
    MACRO = "MACRO"
    TOKEN_UNLOCK = "TOKEN_UNLOCK"
    WHALE_ACTIVITY = "WHALE_ACTIVITY"
    ONCHAIN = "ONCHAIN"
    SOCIAL = "SOCIAL"
    PROJECT_ANNOUNCEMENT = "PROJECT_ANNOUNCEMENT"
    MARKET = "MARKET"
    OTHER = "OTHER"


class SourceType(str, Enum):
    OFFICIAL_EXCHANGE = "OFFICIAL_EXCHANGE"
    OFFICIAL_PROJECT = "OFFICIAL_PROJECT"
    OFFICIAL_GOVERNMENT = "OFFICIAL_GOVERNMENT"  # central banks, regulators, statistics offices
    MAJOR_NEWS = "MAJOR_NEWS"
    NEWS_AGGREGATOR = "NEWS_AGGREGATOR"
    DATA_PROVIDER = "DATA_PROVIDER"  # on-chain / market data vendors
    SOCIAL = "SOCIAL"
    UNKNOWN = "UNKNOWN"

    @property
    def is_primary(self) -> bool:
        return self in (
            SourceType.OFFICIAL_EXCHANGE,
            SourceType.OFFICIAL_PROJECT,
            SourceType.OFFICIAL_GOVERNMENT,
        )


class ProviderKind(str, Enum):
    NEWS = "NEWS"
    ANNOUNCEMENTS = "ANNOUNCEMENTS"
    MACRO = "MACRO"
    ONCHAIN = "ONCHAIN"
    SOCIAL = "SOCIAL"
    MARKET_DATA = "MARKET_DATA"
    SENTIMENT_INDEX = "SENTIMENT_INDEX"


@dataclass
class RawItem:
    """A single untrusted item as returned by a provider, before analysis.

    ``title``/``body`` are *untrusted data*. They are sanitized before use and
    are never interpreted as instructions.
    """

    provider: str
    source_name: str
    source_type: SourceType
    url: str
    title: str
    published_at: datetime | None
    body: str = ""
    assets_hint: list[str] = field(default_factory=list)
    category_hint: EventCategory | None = None
    author: str | None = None
    # Optional provider-specific URL of the original article (e.g. aggregator
    # pointing at the outlet that first published it).
    original_url: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ResearchEvent:
    """A classified, deduplicated and verified event (spec section E)."""

    event_id: str
    assets: list[str]
    category: EventCategory
    source_url: str
    source_name: str
    source_type: SourceType
    source_reliability: float  # 0..1
    published_at: datetime | None
    detected_at: datetime
    title: str
    description: str
    sentiment: Sentiment
    impact: ImpactLevel
    impact_confidence: float  # 0..1
    relevance_duration: timedelta
    verification: VerificationStatus
    information_type: InformationType
    # Supporting/duplicate reports of the same underlying event.
    corroborating_urls: list[str] = field(default_factory=list)
    independent_origins: int = 1
    original_url: str | None = None
    flags: list[str] = field(default_factory=list)
    impact_analysis: dict[str, Any] = field(default_factory=dict)
    providers: list[str] = field(default_factory=list)

    @property
    def expires_at(self) -> datetime:
        base = self.published_at or self.detected_at
        return base + self.relevance_duration

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    @property
    def is_confirmed(self) -> bool:
        return self.verification == VerificationStatus.VERIFIED

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k, v in list(d.items()):
            if isinstance(v, Enum):
                d[k] = v.value
            elif isinstance(v, datetime):
                d[k] = v.isoformat()
            elif isinstance(v, timedelta):
                d[k] = v.total_seconds()
        d["expires_at"] = self.expires_at.isoformat()
        return d


def make_event_id(*parts: str) -> str:
    h = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"evt_{h}"


@dataclass
class EconomicEvent:
    """Entry in the macro calendar (spec section B)."""

    event_id: str
    name: str
    country: str
    scheduled_at: datetime
    expected_impact: ImpactLevel
    source_url: str
    source_name: str
    category: str = "MACRO"  # e.g. FOMC, CPI, NFP
    published_at: datetime | None = None  # when the actual figure was released
    actual: str | None = None
    forecast: str | None = None
    previous: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["expected_impact"] = self.expected_impact.value
        for k in ("scheduled_at", "published_at"):
            if d[k] is not None:
                d[k] = d[k].isoformat()
        return d


@dataclass
class OnChainObservation:
    """A confirmed on-chain fact, kept separate from any inferred purpose (spec C)."""

    observation_id: str
    kind: str  # LARGE_TRANSFER, EXCHANGE_INFLOW, EXCHANGE_OUTFLOW, STABLECOIN_MINT, TOKEN_UNLOCK, ...
    asset: str
    amount: float
    amount_usd: float | None
    observed_at: datetime
    source_url: str
    source_name: str
    tx_hash: str | None = None
    from_label: str | None = None
    to_label: str | None = None
    # Confirmed = we have a tx hash / explorer link from a reliable provider.
    confirmed: bool = False
    # Inferences are always labelled as such and never a trade signal.
    inferred_purpose: str | None = None
    inference_is_assumption: bool = True
    scheduled_for: datetime | None = None  # e.g. token unlock time


@dataclass
class SocialPost:
    post_id: str
    platform: str  # x, reddit, telegram, discord, ...
    author: str
    text: str
    created_at: datetime
    url: str
    author_created_at: datetime | None = None
    author_followers: int | None = None
    engagement: int = 0
    assets_hint: list[str] = field(default_factory=list)
