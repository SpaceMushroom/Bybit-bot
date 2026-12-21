"""COORDINATOR: runs the decision loop signal -> SHIELD -> executor and feeds outcomes back to research."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence

from research_agent.evaluation import TradeOutcome
from research_agent.integration import TOPIC_COORDINATOR

from .bus import MessageBus
from .execution import PaperExecutor
from .models import OrderRequest, Signal
from .scout import Scout
from .shield import Shield
from .strategist import Strategist


class Coordinator:
    def __init__(self, bus: MessageBus, scout: Scout, strategist: Strategist, shield: Shield,
                 executor: PaperExecutor, research: Any | None = None, mode: str = "paper",
                 risk_per_trade_usd: float = 1_000.0):
        self.scout, self.strategist, self.shield, self.executor = scout, strategist, shield, executor
        self.research = research
        self.mode = mode
        self.risk_per_trade_usd = risk_per_trade_usd
        self.report: dict[str, Any] | None = None
        self.log: list[dict[str, Any]] = []
        self._day: str | None = None
        self._day_start_equity = executor.equity_usd
        bus.subscribe(TOPIC_COORDINATOR, self._on_report)

    def _on_report(self, _topic: str, msg: dict[str, Any]) -> None:
        self.report = msg

    def conflicting_information(self) -> list[dict[str, Any]]:
        return (self.report or {}).get("conflicting_information", [])

    def _daily_pnl_pct(self, now: datetime) -> float:
        day = now.date().isoformat()
        if day != self._day:
            self._day, self._day_start_equity = day, self.executor.equity_usd
        return (self.executor.equity_usd / self._day_start_equity - 1) * 100

    def on_bar(self, symbol: str, candles: Sequence[Any], price: float, now: datetime) -> dict[str, Any] | None:
        """Ask STRATEGIST for a signal and, if SHIELD approves, open a paper position."""
        if symbol in self.executor.positions:
            return None
        sig = self.strategist.evaluate(symbol, candles, now)
        if sig is None:
            return None
        return self.submit_entry(sig, price, now)

    def submit_entry(self, sig: Signal, price: float, now: datetime) -> dict[str, Any]:
        qty = self.risk_per_trade_usd * max(sig.confidence, 0.0) / price
        order = OrderRequest(sig.symbol, sig.side, qty, price, now, signal=sig)
        d = self.shield.check(order, self.executor.positions, self._daily_pnl_pct(now), self.executor.equity_usd)
        entry = {"at": now.isoformat(), "symbol": sig.symbol, "direction": sig.direction, "approved": d.approved,
                 "reasons": d.reasons, "research_action": d.research_action,
                 "research_confirmation": sig.research.get("verdict", "NONE"),
                 "scout": self.scout.market_context(sig.symbol)}
        self.log.append(entry)
        del self.log[:-500]
        if d.approved and d.qty > 0:
            self.executor.execute(order, d.qty, meta={"research_action": d.research_action,
                                                      "research_confirmation": entry["research_confirmation"]})
        return entry

    def close(self, symbol: str, price: float, now: datetime, reason: str = "") -> dict[str, Any] | None:
        pos = self.executor.positions.get(symbol)
        if pos is None:
            return None
        order = OrderRequest(symbol, "Sell" if pos.direction == 1 else "Buy", pos.qty, price, now, reduce_only=True)
        d = self.shield.check(order, self.executor.positions, self._daily_pnl_pct(now), self.executor.equity_usd)
        if not d.approved:  # reduce-only is never blocked by research; base limits skip exposure checks
            return None
        self.executor.execute(order, pos.qty)
        trade = self.executor.closed[-1]
        if self.research is not None:
            self.research.record_trade_outcome(TradeOutcome(
                f"{symbol}-{pos.opened_at.isoformat()}", symbol, pos.opened_at, trade["return_pct"], mode=self.mode,
                research_action=trade.get("research_action", "NONE"),
                research_confirmation=trade.get("research_confirmation", "NONE"),
                used_research=trade.get("research_action", "NONE") not in ("NONE", "ALLOW", "ERROR")
                or trade.get("research_confirmation", "NONE") not in ("NONE", "UNAVAILABLE")))
        return {**trade, "reason": reason}
