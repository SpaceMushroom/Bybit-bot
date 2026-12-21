"""SHIELD: the only gate between a signal and the executor.

SHIELD runs its own risk limits first, then consults the Research Agent's hook. Research can only
make a decision more conservative: reject a new entry, or shrink its size (multiplier <= 1).
Research never sees or changes ``ShieldLimits`` (frozen), and its failures never block exits.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from research_agent.integration import TOPIC_SHIELD
from research_agent.risk import TradeIntent

from .bus import MessageBus
from .models import OrderRequest, ShieldDecision


@dataclass(frozen=True)
class ShieldLimits:
    max_position_usd: float = 1_000.0
    max_open_positions: int = 3
    max_daily_loss_pct: float = 3.0
    allowed_symbols: tuple[str, ...] = ()  # empty = any


class Shield:
    def __init__(self, limits: ShieldLimits, bus: MessageBus | None = None, research_hook: Any | None = None):
        self._limits = limits
        self.research_hook = research_hook  # ShieldResearchHook or None
        self.research_warning: dict[str, Any] | None = None
        self.decisions: list[dict[str, Any]] = []
        if bus is not None:
            bus.subscribe(TOPIC_SHIELD, self._on_warning)

    @property
    def limits(self) -> ShieldLimits:
        return self._limits

    def _on_warning(self, _topic: str, msg: dict[str, Any]) -> None:
        # Kept for logging and the dashboard; the hook below is what SHIELD acts on.
        self.research_warning = msg

    def check(self, order: OrderRequest, open_positions: dict[str, Any], daily_pnl_pct: float,
              equity_usd: float) -> ShieldDecision:
        reasons: list[str] = []
        lim = self._limits
        qty = order.qty
        if not order.reduce_only:
            if lim.allowed_symbols and order.symbol not in lim.allowed_symbols:
                reasons.append(f"{order.symbol} not in allowed symbols")
            if order.symbol in open_positions:
                reasons.append("position already open")
            if len(open_positions) >= lim.max_open_positions:
                reasons.append("max open positions reached")
            if daily_pnl_pct <= -lim.max_daily_loss_pct:
                reasons.append("daily loss limit reached")
            if order.price > 0 and qty * order.price > lim.max_position_usd:
                qty = lim.max_position_usd / order.price
            if equity_usd <= 0:
                reasons.append("no equity")

        r_action, r_reasons = "NONE", []
        if self.research_hook is not None and not reasons:
            try:
                r = self.research_hook.evaluate(TradeIntent(order.symbol, order.side, reduce_only=order.reduce_only))
                r_action, r_reasons = r.advice.action.value, list(r.reasons)
                if r.recommend_reject:
                    reasons.append("research: " + "; ".join(r.reasons or ["event risk"]))
                else:
                    qty *= min(1.0, max(0.0, r.size_multiplier))
            except Exception as e:  # noqa: BLE001 - research must never break SHIELD
                r_action, r_reasons = "ERROR", [f"research hook error: {type(e).__name__}"]

        d = ShieldDecision(not reasons, qty if not reasons else 0.0, reasons, r_action, r_reasons)
        self.decisions.append({"at": order.at.isoformat(), "symbol": order.symbol, "side": order.side,
                               "reduce_only": order.reduce_only, "approved": d.approved, "qty": d.qty,
                               "reasons": reasons, "research_action": r_action})
        del self.decisions[:-500]
        return d
