"""Whale / on-chain alerting (spec C).

Alerts describe *what happened*, and separately *what it might mean*. They
never carry a buy/sell direction: a wallet transfer alone is not a trade
signal. Directional context requires additional, independent evidence and is
left to STRATEGIST.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .models import ImpactLevel, OnChainObservation


@dataclass
class WhaleAlert:
    observation: OnChainObservation
    severity: ImpactLevel
    fact: str
    interpretation: str
    interpretation_is_assumption: bool = True
    trade_signal: None = None  # invariant: never a direction

    def to_dict(self) -> dict:
        o = self.observation
        return {
            "id": o.observation_id, "kind": o.kind, "asset": o.asset, "amount": o.amount, "amount_usd": o.amount_usd,
            "observed_at": o.observed_at.isoformat(), "scheduled_for": o.scheduled_for.isoformat() if o.scheduled_for else None,
            "source_url": o.source_url, "source_name": o.source_name, "tx_hash": o.tx_hash,
            "confirmed": o.confirmed, "severity": self.severity.value, "fact": self.fact,
            "interpretation": self.interpretation, "interpretation_is_assumption": self.interpretation_is_assumption,
        }


@dataclass
class OnChainAnalyzer:
    large_transfer_usd: float = 10_000_000
    very_large_transfer_usd: float = 100_000_000
    unlock_warn_window: timedelta = timedelta(days=7)
    unlock_high_usd: float = 50_000_000
    stablecoin_mint_usd: float = 250_000_000

    def assess(self, obs: OnChainObservation, now: datetime) -> WhaleAlert | None:
        usd = obs.amount_usd or 0.0
        status = "Confirmed on-chain" if obs.confirmed else "Reported (not independently confirmed)"
        if obs.kind == "TOKEN_UNLOCK":
            if not obs.scheduled_for or not (now <= obs.scheduled_for <= now + self.unlock_warn_window):
                return None
            sev = ImpactLevel.HIGH if usd >= self.unlock_high_usd else ImpactLevel.MEDIUM
            fact = f"Scheduled token unlock: {obs.amount:,.0f} {obs.asset} at {obs.scheduled_for.isoformat()}"
            return WhaleAlert(obs, sev, fact, "Unlocks can add sell-side supply; actual selling is not known.")
        if obs.kind in ("STABLECOIN_MINT", "STABLECOIN_BURN"):
            if usd < self.stablecoin_mint_usd:
                return None
            return WhaleAlert(obs, ImpactLevel.MEDIUM, f"{status}: {obs.kind.replace('_', ' ').lower()} of {usd:,.0f} USD {obs.asset}",
                              "Stablecoin supply change; may reflect demand changes or treasury operations.")
        if usd and usd < self.large_transfer_usd and obs.kind == "LARGE_TRANSFER":
            return None
        sev = ImpactLevel.MEDIUM if usd >= self.very_large_transfer_usd else ImpactLevel.LOW
        if obs.kind == "EXCHANGE_INFLOW":
            interp = "Exchange inflow; could precede selling, collateral posting or internal movement - purpose unknown."
        elif obs.kind == "EXCHANGE_OUTFLOW":
            interp = "Exchange outflow; could be custody, OTC settlement or withdrawal - purpose unknown."
        else:
            interp = "Large transfer; purpose unknown."
        if obs.inferred_purpose:
            interp += f" Provider suggests (assumption): {obs.inferred_purpose}."
        frm, to = obs.from_label or "unknown", obs.to_label or "unknown"
        amount = f"{obs.amount:,.2f} {obs.asset}" + (f" (~{usd:,.0f} USD)" if usd else "")
        return WhaleAlert(obs, sev, f"{status}: {amount} from {frm} to {to}", interp)

    def assess_all(self, observations: list[OnChainObservation], now: datetime) -> list[WhaleAlert]:
        out = [a for o in observations if (a := self.assess(o, now))]
        out.sort(key=lambda a: (-a.severity.rank, a.observation.observed_at))
        return out


@dataclass
class EconomicCalendar:
    """Maintains upcoming/recent macro events (spec B)."""

    events: dict[str, "object"] = field(default_factory=dict)

    def update(self, events: list) -> None:
        for e in events:
            self.events[e.event_id] = e

    def upcoming(self, now: datetime, horizon: timedelta = timedelta(days=7)) -> list:
        return sorted((e for e in self.events.values() if now <= e.scheduled_at <= now + horizon),
                      key=lambda e: e.scheduled_at)

    def active_windows(self, now: datetime, before: timedelta, after: timedelta, min_impact: ImpactLevel) -> list:
        return [e for e in self.events.values()
                if e.expected_impact.at_least(min_impact) and e.scheduled_at - before <= now <= e.scheduled_at + after]

    def prune(self, now: datetime, keep: timedelta = timedelta(days=2)) -> None:
        for k in [k for k, e in self.events.items() if e.scheduled_at < now - keep]:
            del self.events[k]
