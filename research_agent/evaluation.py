"""Performance evaluation of the Research Agent (spec L).

Tracks detection quality and measures whether research signals improve
strategy results, separately for backtest out-of-sample, paper and live
trades. ``InfluenceController`` reduces or disables research signal influence
when it shows no measurable benefit.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .models import ResearchEvent, VerificationStatus


@dataclass
class TradeOutcome:
    """A closed trade reported by the trading system for evaluation (read-only feedback)."""

    trade_id: str
    symbol: str
    opened_at: datetime
    return_pct: float
    mode: str  # "backtest_oos", "paper", "live"
    research_action: str = "ALLOW"  # advice at entry time: ALLOW/WARN/RESTRICT/BLOCK_NEW_ENTRIES
    research_confirmation: str = "NONE"  # SUPPORTS / CONTRADICTS / NONE
    used_research: bool = False  # whether research actually influenced the decision


def _welch_t(a: list[float], b: list[float]) -> float:
    if len(a) < 2 or len(b) < 2:
        return 0.0
    va, vb = statistics.variance(a), statistics.variance(b)
    se = math.sqrt(va / len(a) + vb / len(b))
    if se == 0:
        return 0.0
    return (statistics.mean(a) - statistics.mean(b)) / se


@dataclass
class PerformanceTracker:
    events_detected: int = 0
    events_verified: int = 0
    events_false: int = 0
    latencies_s: list[float] = field(default_factory=list)
    by_category: dict[str, int] = field(default_factory=dict)
    trades: list[TradeOutcome] = field(default_factory=list)
    reactions: list[dict[str, Any]] = field(default_factory=list)
    _seen: set[str] = field(default_factory=set)
    _verified_ids: set[str] = field(default_factory=set)
    _false_ids: set[str] = field(default_factory=set)

    def record_event(self, ev: ResearchEvent) -> None:
        if ev.event_id not in self._seen:
            self._seen.add(ev.event_id)
            self.events_detected += 1
            self.by_category[ev.category.value] = self.by_category.get(ev.category.value, 0) + 1
            if ev.published_at:
                self.latencies_s.append(max(0.0, (ev.detected_at - ev.published_at).total_seconds()))
        if ev.verification == VerificationStatus.VERIFIED and ev.event_id not in self._verified_ids:
            self._verified_ids.add(ev.event_id)
            self.events_verified += 1
        if ev.verification == VerificationStatus.LIKELY_FALSE:
            self.mark_false_positive(ev.event_id)

    def mark_false_positive(self, event_id: str) -> None:
        """Called when an event is found false (by verification or operator review)."""
        if event_id in self._false_ids:
            return
        self._false_ids.add(event_id)
        self.events_false += 1
        if event_id in self._verified_ids:
            self._verified_ids.discard(event_id)
            self.events_verified -= 1

    def record_reaction(self, sample: Any) -> None:
        self.reactions.append({"event_id": sample.event_id, "asset": sample.asset, "category": sample.category.value,
                               "returns": sample.returns, "max_abs_move_pct": sample.max_abs_move_pct})

    def record_trade(self, t: TradeOutcome) -> None:
        self.trades.append(t)

    def signal_contribution(self, mode: str | None = None) -> dict[str, Any]:
        trades = [t for t in self.trades if mode is None or t.mode == mode]
        out: dict[str, Any] = {"mode": mode or "all", "trades": len(trades)}
        if not trades:
            return out
        allowed = [t.return_pct for t in trades if t.research_action != "BLOCK_NEW_ENTRIES"]
        blocked = [t.return_pct for t in trades if t.research_action == "BLOCK_NEW_ENTRIES"]
        out["baseline_mean_return_pct"] = round(statistics.mean(t.return_pct for t in trades), 4)
        out["filtered_mean_return_pct"] = round(statistics.mean(allowed), 4) if allowed else None
        out["blocked_trades"] = len(blocked)
        out["blocked_mean_return_pct"] = round(statistics.mean(blocked), 4) if blocked else None
        # Filter benefit: trades the filter would have avoided vs trades it let through.
        out["filter_t_stat"] = round(_welch_t(allowed, blocked), 3)
        sup = [t.return_pct for t in trades if t.research_confirmation == "SUPPORTS"]
        con = [t.return_pct for t in trades if t.research_confirmation == "CONTRADICTS"]
        none = [t.return_pct for t in trades if t.research_confirmation == "NONE"]
        out["supported_mean_return_pct"] = round(statistics.mean(sup), 4) if sup else None
        out["contradicted_mean_return_pct"] = round(statistics.mean(con), 4) if con else None
        out["confirmation_t_stat"] = round(_welch_t(sup, none + con), 3)
        out["confirmation_samples"] = {"supports": len(sup), "contradicts": len(con), "none": len(none)}
        return out

    def summary(self) -> dict[str, Any]:
        lat = sorted(self.latencies_s)
        return {
            "events_detected": self.events_detected,
            "verification_rate": round(self.events_verified / self.events_detected, 3) if self.events_detected else None,
            "false_positive_rate": round(self.events_false / self.events_detected, 3) if self.events_detected else None,
            "detection_latency_s": {
                "median": round(statistics.median(lat), 1) if lat else None,
                "p90": round(lat[int(0.9 * (len(lat) - 1))], 1) if lat else None,
            },
            "events_by_category": dict(self.by_category),
            "market_reactions_measured": len(self.reactions),
            "signal_contribution": {m: self.signal_contribution(m) for m in ("backtest_oos", "paper", "live")},
        }


@dataclass
class InfluenceController:
    """Scales research signal influence in [0, 1] based on measured benefit.

    Benefit is measured on out-of-sample and paper trades only (never in-sample).
    Only *signal* influence is scaled. Safety warnings to SHIELD are controlled
    separately (``EventRiskConfig``) so that disabling signals never removes
    protection against e.g. an exchange hack.
    """

    weight: float = 0.5  # start cautious until benefit is demonstrated
    min_samples: int = 30
    min_t_stat: float = 1.0
    decay: float = 0.5
    recovery: float = 0.1
    floor: float = 0.0
    modes: tuple[str, ...] = ("backtest_oos", "paper")
    history: list[dict[str, Any]] = field(default_factory=list)

    def update(self, tracker: PerformanceTracker, now: datetime) -> float:
        trades = [t for t in tracker.trades if t.mode in self.modes]
        sup = [t.return_pct for t in trades if t.research_confirmation == "SUPPORTS"]
        rest = [t.return_pct for t in trades if t.research_confirmation != "SUPPORTS"]
        allowed = [t.return_pct for t in trades if t.research_action != "BLOCK_NEW_ENTRIES"]
        blocked = [t.return_pct for t in trades if t.research_action == "BLOCK_NEW_ENTRIES"]
        n = len(trades)
        reason = "insufficient samples"
        old = self.weight
        if n >= self.min_samples:
            t_conf = _welch_t(sup, rest) if sup and rest else 0.0
            t_filter = _welch_t(allowed, blocked) if allowed and blocked else 0.0
            best = max(t_conf, t_filter)
            if best >= self.min_t_stat:
                self.weight = min(1.0, self.weight + self.recovery)
                reason = f"measurable benefit (t={best:.2f})"
            else:
                self.weight = max(self.floor, self.weight * self.decay)
                if self.weight < 0.05:
                    self.weight = 0.0
                reason = f"no measurable benefit (t={best:.2f}); reducing influence"
        self.history.append({"at": now.isoformat(), "samples": n, "old": round(old, 3), "new": round(self.weight, 3),
                             "reason": reason})
        return self.weight

    @property
    def disabled(self) -> bool:
        return self.weight == 0.0
