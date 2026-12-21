"""News-based risk protection (spec I).

The Research Agent produces *advice*. SHIELD remains the only component that
can reject a trade; ``ShieldResearchHook`` is the adapter SHIELD calls. The
research side can only ever make trading *more conservative*: it can recommend
blocking new entries or reducing size, never enlarging positions, relaxing
limits or blocking risk-reducing exits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Iterable

from .models import EconomicEvent, EventCategory, ImpactLevel, ResearchEvent, VerificationStatus
from .onchain import WhaleAlert


class RiskAction(str, Enum):
    ALLOW = "ALLOW"
    WARN = "WARN"
    RESTRICT = "RESTRICT"  # allow new entries at reduced size
    BLOCK_NEW_ENTRIES = "BLOCK_NEW_ENTRIES"

    @property
    def rank(self) -> int:
        return ["ALLOW", "WARN", "RESTRICT", "BLOCK_NEW_ENTRIES"].index(self.value)


@dataclass
class RiskRule:
    name: str
    action: RiskAction
    categories: set[EventCategory] = field(default_factory=set)  # empty = any category
    min_impact: ImpactLevel = ImpactLevel.HIGH
    window_after: timedelta = timedelta(hours=1)
    scope: str = "ASSET"  # ASSET: only affected assets; GLOBAL: all symbols
    size_multiplier: float = 1.0  # used with RESTRICT; must be <= 1
    # Only VERIFIED events can cause a block/restriction. With this flag a rule may
    # also act on PARTIALLY_VERIFIED events (one reliable origin, e.g. a precautionary
    # pause on a major outlet's exchange-hack report). UNVERIFIED never blocks.
    allow_on_unverified: bool = False
    negative_only: bool = True

    def __post_init__(self) -> None:
        if not 0.0 <= self.size_multiplier <= 1.0:
            raise ValueError("size_multiplier must be within [0, 1]; research can only reduce risk")


@dataclass
class MacroRule:
    name: str = "macro_event_window"
    action: RiskAction = RiskAction.BLOCK_NEW_ENTRIES
    min_impact: ImpactLevel = ImpactLevel.HIGH
    window_before: timedelta = timedelta(minutes=15)
    window_after: timedelta = timedelta(minutes=30)


@dataclass
class EventRiskConfig:
    enabled: bool = True
    rules: list[RiskRule] = field(default_factory=lambda: default_rules())
    macro: MacroRule | None = field(default_factory=MacroRule)
    token_unlock_action: RiskAction = RiskAction.WARN
    abnormal_volatility_action: RiskAction = RiskAction.WARN
    # When research data is stale/unavailable: WARN keeps trading running under SHIELD's normal limits.
    research_unavailable_action: RiskAction = RiskAction.WARN
    max_research_staleness: timedelta = timedelta(minutes=30)


def default_rules() -> list[RiskRule]:
    return [
        RiskRule("exchange_security_incident", RiskAction.BLOCK_NEW_ENTRIES, {EventCategory.EXCHANGE_INCIDENT},
                 ImpactLevel.HIGH, timedelta(hours=6), scope="GLOBAL", allow_on_unverified=True),
        RiskRule("critical_security_incident", RiskAction.BLOCK_NEW_ENTRIES, {EventCategory.SECURITY_INCIDENT},
                 ImpactLevel.HIGH, timedelta(hours=4)),
        RiskRule("delisting", RiskAction.BLOCK_NEW_ENTRIES, {EventCategory.DELISTING}, ImpactLevel.MEDIUM,
                 timedelta(days=7)),
        RiskRule("stablecoin_stress", RiskAction.RESTRICT, {EventCategory.STABLECOIN}, ImpactLevel.HIGH,
                 timedelta(hours=12), scope="GLOBAL", size_multiplier=0.5),
        RiskRule("very_high_negative_event", RiskAction.BLOCK_NEW_ENTRIES, set(), ImpactLevel.VERY_HIGH,
                 timedelta(hours=2), scope="GLOBAL"),
        RiskRule("high_regulatory_event", RiskAction.RESTRICT, {EventCategory.REGULATORY, EventCategory.ETF},
                 ImpactLevel.HIGH, timedelta(hours=2), size_multiplier=0.5),
    ]


def base_asset(symbol: str, quotes: Iterable[str] = ("USDT", "USDC", "USD", "PERP")) -> str:
    s = symbol.upper().replace("-", "").replace("/", "")
    for q in quotes:
        if s.endswith(q) and len(s) > len(q):
            return s[: -len(q)]
    return s


@dataclass
class RiskAdvice:
    symbol: str
    action: RiskAction
    size_multiplier: float
    reasons: list[str]
    event_ids: list[str]
    until: datetime | None
    generated_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {"symbol": self.symbol, "action": self.action.value, "size_multiplier": self.size_multiplier,
                "reasons": self.reasons, "event_ids": self.event_ids,
                "until": self.until.isoformat() if self.until else None, "generated_at": self.generated_at.isoformat()}


@dataclass
class EventRiskAdvisor:
    config: EventRiskConfig = field(default_factory=EventRiskConfig)

    def assess(
        self,
        symbol: str,
        now: datetime,
        events: Iterable[ResearchEvent],
        macro_events: Iterable[EconomicEvent] = (),
        whale_alerts: Iterable[WhaleAlert] = (),
        abnormal_assets: Iterable[str] = (),
        last_research_update: datetime | None = None,
    ) -> RiskAdvice:
        asset = base_asset(symbol)
        action, mult, reasons, ids, until = RiskAction.ALLOW, 1.0, [], [], None

        def apply(a: RiskAction, reason: str, eid: str | None = None, m: float = 1.0, end: datetime | None = None):
            nonlocal action, mult, until
            if a.rank > action.rank:
                action = a
            if a == RiskAction.RESTRICT:
                mult = min(mult, m)
            if a == RiskAction.BLOCK_NEW_ENTRIES:
                mult = 0.0
            reasons.append(reason)
            if eid:
                ids.append(eid)
            if end and a.rank >= RiskAction.RESTRICT.rank:
                until = max(until, end) if until else end

        if not self.config.enabled:
            return RiskAdvice(symbol, RiskAction.ALLOW, 1.0, ["event-risk controls disabled"], [], None, now)

        if last_research_update is None or now - last_research_update > self.config.max_research_staleness:
            a = self.config.research_unavailable_action
            apply(a, "research data stale or unavailable; relying on SHIELD's standard limits",
                  m=0.5 if a == RiskAction.RESTRICT else 1.0)

        for ev in events:
            if ev.verification in (VerificationStatus.LIKELY_FALSE, VerificationStatus.EXPIRED):
                continue
            t0 = ev.published_at or ev.detected_at
            for r in self.config.rules:
                if r.categories and ev.category not in r.categories:
                    continue
                if not ev.impact.at_least(r.min_impact):
                    continue
                if r.negative_only and ev.sentiment.value not in ("NEGATIVE", "MIXED"):
                    continue
                if r.scope == "ASSET" and asset not in ev.assets:
                    continue
                end = t0 + r.window_after
                if not (t0 <= now <= end):
                    continue
                act = r.action
                confirmed = ev.verification == VerificationStatus.VERIFIED
                # A precautionary rule may act on a single *reliable* origin, but never on
                # unverified/conflicting reports (e.g. a rumour on social media).
                precaution_ok = r.allow_on_unverified and ev.verification == VerificationStatus.PARTIALLY_VERIFIED
                if not confirmed and not precaution_ok and act.rank > RiskAction.WARN.rank:
                    act = RiskAction.WARN
                status = ev.verification.value.lower()
                apply(act, f"{r.name}: {ev.title[:120]} ({status}, impact {ev.impact.value})", ev.event_id,
                      r.size_multiplier, end)

        if self.config.macro:
            m = self.config.macro
            for me in macro_events:
                if not me.expected_impact.at_least(m.min_impact):
                    continue
                if me.scheduled_at - m.window_before <= now <= me.scheduled_at + m.window_after:
                    apply(m.action, f"{m.name}: {me.name} at {me.scheduled_at.isoformat()}", me.event_id,
                          end=me.scheduled_at + m.window_after)

        for wa in whale_alerts:
            o = wa.observation
            if o.kind == "TOKEN_UNLOCK" and o.asset == asset:
                apply(self.config.token_unlock_action, f"token unlock: {wa.fact}", o.observation_id)

        if asset in set(abnormal_assets):
            apply(self.config.abnormal_volatility_action, f"abnormal volatility in {asset} after breaking news")

        return RiskAdvice(symbol, action, round(mult, 3), reasons, ids, until, now)


@dataclass
class TradeIntent:
    """What SHIELD passes to the research hook. The hook never sees credentials or order clients."""

    symbol: str
    side: str  # "Buy" / "Sell"
    reduce_only: bool = False


@dataclass
class ShieldDecisionInput:
    """Research input to SHIELD. SHIELD makes the final decision."""

    recommend_reject: bool
    size_multiplier: float
    reasons: list[str]
    advice: RiskAdvice


class ShieldResearchHook:
    """Adapter that SHIELD calls before approving a trade.

    Exits / reduce-only orders are never recommended for rejection: blocking a
    risk-reducing order would make the account less safe.
    """

    def __init__(self, advice_fn):
        # advice_fn(symbol) -> RiskAdvice ; typically ResearchAgent.risk_advice
        self._advice_fn = advice_fn

    def evaluate(self, intent: TradeIntent) -> ShieldDecisionInput:
        try:
            advice = self._advice_fn(intent.symbol)
        except Exception as e:  # noqa: BLE001 - research failure must not break SHIELD
            from .models import utcnow

            advice = RiskAdvice(intent.symbol, RiskAction.WARN, 1.0, [f"research hook error: {type(e).__name__}"], [], None, utcnow())
        if intent.reduce_only:
            return ShieldDecisionInput(False, 1.0, ["reduce-only order: research never blocks risk reduction"], advice)
        reject = advice.action == RiskAction.BLOCK_NEW_ENTRIES
        return ShieldDecisionInput(reject, advice.size_multiplier, advice.reasons, advice)
