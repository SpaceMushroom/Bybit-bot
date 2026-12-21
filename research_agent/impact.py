"""Market impact analysis (spec G).

Produces *estimates* with explicit uncertainty. Every analysis carries
``disclaimer`` and is never presented as a guaranteed outcome.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .models import EventCategory, ImpactLevel, ResearchEvent, Sentiment
from .providers.market import Candle, CandleProvider, MarketSnapshot

DISCLAIMER = "Estimate based on event classification and limited history; not a prediction or guaranteed outcome."

STABLECOINS = {"USDT", "USDC", "DAI", "FDUSD", "USDE"}


@dataclass
class ReactionSample:
    event_id: str
    category: EventCategory
    asset: str
    sentiment: Sentiment
    impact: ImpactLevel
    at: datetime
    returns: dict[str, float]  # horizon label -> % return
    max_abs_move_pct: float


@dataclass
class HistoricalReactionStore:
    """Measures and remembers how markets moved after past events."""

    horizons: dict[str, timedelta] = field(default_factory=lambda: {
        "1h": timedelta(hours=1), "4h": timedelta(hours=4), "24h": timedelta(hours=24)})
    samples: list[ReactionSample] = field(default_factory=list)
    min_samples: int = 5

    def measure(self, event: ResearchEvent, asset: str, candles: list[Candle]) -> ReactionSample | None:
        t0 = event.published_at or event.detected_at
        before = [c for c in candles if c.start <= t0]
        if not before:
            return None
        p0 = before[-1].close
        if p0 <= 0:
            return None
        rets: dict[str, float] = {}
        for label, h in self.horizons.items():
            after = [c for c in candles if c.start <= t0 + h and c.start > t0]
            if after:
                rets[label] = round((after[-1].close / p0 - 1) * 100, 3)
        window = [c for c in candles if t0 < c.start <= t0 + max(self.horizons.values())]
        if not rets or not window:
            return None
        mx = max(max(abs(c.high / p0 - 1), abs(c.low / p0 - 1)) for c in window) * 100
        s = ReactionSample(event.event_id, event.category, asset, event.sentiment, event.impact, t0, rets, round(mx, 3))
        self.samples.append(s)
        return s

    def stats(self, category: EventCategory, asset: str | None = None) -> dict[str, Any]:
        rel = [s for s in self.samples if s.category == category and (asset is None or s.asset == asset)]
        if len(rel) < self.min_samples and asset is not None:
            rel = [s for s in self.samples if s.category == category]
        if len(rel) < self.min_samples:
            return {"sufficient_data": False, "samples": len(rel)}
        out: dict[str, Any] = {"sufficient_data": True, "samples": len(rel),
                               "median_max_abs_move_pct": round(statistics.median(s.max_abs_move_pct for s in rel), 3)}
        for label in self.horizons:
            vals = [s.returns[label] for s in rel if label in s.returns]
            if vals:
                out[f"mean_return_{label}_pct"] = round(statistics.mean(vals), 3)
                out[f"stdev_return_{label}_pct"] = round(statistics.pstdev(vals), 3)
                directional = [s for s in rel if label in s.returns and s.sentiment in (Sentiment.POSITIVE, Sentiment.NEGATIVE)]
                if directional:
                    hits = sum(1 for s in directional if (s.returns[label] > 0) == (s.sentiment == Sentiment.POSITIVE))
                    out[f"sentiment_hit_rate_{label}"] = round(hits / len(directional), 3)
        return out


VOL_BY_IMPACT = {
    ImpactLevel.VERY_HIGH: "SEVERE", ImpactLevel.HIGH: "ELEVATED", ImpactLevel.MEDIUM: "MODERATE",
    ImpactLevel.LOW: "MINIMAL", ImpactLevel.UNKNOWN: "UNKNOWN",
}


@dataclass
class MarketImpactAnalyzer:
    quote_assets: list[str] = field(default_factory=lambda: ["USDT"])
    tradable_pairs: set[str] | None = None  # restrict to pairs the bot trades, if known
    abnormal_move_pct: float = 5.0
    history: HistoricalReactionStore = field(default_factory=HistoricalReactionStore)
    candle_provider: CandleProvider | None = None
    _pending: dict[str, ResearchEvent] = field(default_factory=dict)

    def relevant_pairs(self, event: ResearchEvent) -> list[str]:
        pairs: set[str] = set()
        for a in event.assets:
            if a in STABLECOINS:
                # Stablecoin events affect pairs quoted in that stablecoin -> flag the majors.
                pairs.update(f"{m}{a}" for m in ("BTC", "ETH"))
            else:
                pairs.update(f"{a}{q}" for q in self.quote_assets)
        if not event.assets and event.category in (EventCategory.MACRO, EventCategory.EXCHANGE_INCIDENT, EventCategory.REGULATORY):
            pairs.update(f"{m}{q}" for m in ("BTC", "ETH") for q in self.quote_assets)
        if self.tradable_pairs is not None:
            pairs &= self.tradable_pairs
        return sorted(pairs)

    def analyze(self, event: ResearchEvent, market: dict[str, MarketSnapshot] | None = None) -> dict[str, Any]:
        market = market or {}
        liquidity = "NORMAL"
        if event.category in (EventCategory.EXCHANGE_INCIDENT, EventCategory.DELISTING):
            liquidity = "MAY_DETERIORATE"
        elif event.category == EventCategory.SECURITY_INCIDENT and event.impact.at_least(ImpactLevel.HIGH):
            liquidity = "MAY_DETERIORATE"
        elif event.category == EventCategory.LISTING:
            liquidity = "MAY_INCREASE"

        regime = None
        if event.impact.at_least(ImpactLevel.HIGH) and event.sentiment == Sentiment.NEGATIVE and event.category in (
            EventCategory.EXCHANGE_INCIDENT, EventCategory.MACRO, EventCategory.REGULATORY,
            EventCategory.STABLECOIN, EventCategory.SECURITY_INCIDENT):
            regime = "POSSIBLE_RISK_OFF"
        elif event.impact.at_least(ImpactLevel.HIGH) and event.sentiment == Sentiment.POSITIVE and event.category in (
            EventCategory.ETF, EventCategory.MACRO, EventCategory.INSTITUTIONAL_ADOPTION):
            regime = "POSSIBLE_RISK_ON"

        abnormal = []
        for a in event.assets:
            snap = market.get(a)
            if snap and snap.change_24h_pct is not None and abs(snap.change_24h_pct) >= self.abnormal_move_pct:
                abnormal.append({"asset": a, "change_24h_pct": round(snap.change_24h_pct, 2)})

        hist = self.history.stats(event.category, event.assets[0] if event.assets else None)
        direction = {Sentiment.POSITIVE: "UPSIDE_RISK", Sentiment.NEGATIVE: "DOWNSIDE_RISK"}.get(event.sentiment, "UNCLEAR")
        if event.information_type.value == "SPECULATION" or not event.is_confirmed:
            direction = "UNCLEAR" if direction == "UNCLEAR" else direction + "_UNCONFIRMED"
        return {
            "potential_price_impact": {"level": event.impact.value, "direction_bias": direction,
                                       "confidence": event.impact_confidence},
            "volatility_outlook": VOL_BY_IMPACT[event.impact],
            "abnormal_volatility": abnormal,
            "liquidity": liquidity,
            "relevant_pairs": self.relevant_pairs(event),
            "possible_regime_change": regime,
            "historical_reaction": hist,
            "disclaimer": DISCLAIMER,
        }

    # --- Post-event measurement -------------------------------------------

    def track(self, event: ResearchEvent) -> None:
        if event.assets:
            self._pending[event.event_id] = event

    def measure_matured(self, now: datetime) -> list[ReactionSample]:
        """Measure reactions for tracked events once the longest horizon has passed."""
        if not self.candle_provider:
            return []
        out = []
        horizon = max(self.history.horizons.values())
        for eid, ev in list(self._pending.items()):
            t0 = ev.published_at or ev.detected_at
            if now < t0 + horizon:
                continue
            del self._pending[eid]
            for a in ev.assets:
                if a in STABLECOINS:
                    continue
                try:
                    candles = self.candle_provider.candles(a, t0 - timedelta(hours=2), t0 + horizon + timedelta(hours=1))
                except Exception:  # noqa: BLE001 - market data outage must not break research
                    continue
                s = self.history.measure(ev, a, candles)
                if s:
                    out.append(s)
        return out
