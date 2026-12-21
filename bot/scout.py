"""SCOUT: market context. Reads research.scout briefs (regime warnings, volatility alerts, upcoming events)."""

from __future__ import annotations

from typing import Any

from research_agent.integration import TOPIC_SCOUT
from research_agent.risk import base_asset

from .bus import MessageBus


class Scout:
    def __init__(self, bus: MessageBus):
        self.brief: dict[str, Any] | None = None
        bus.subscribe(TOPIC_SCOUT, self._on_brief)

    def _on_brief(self, _topic: str, msg: dict[str, Any]) -> None:
        self.brief = msg

    def market_context(self, symbol: str) -> dict[str, Any]:
        """Research context for one symbol. Empty lists when research is unavailable."""
        b = self.brief or {}
        asset = base_asset(symbol)
        vol = [a for a in b.get("volatility_alerts", []) if a.get("asset") == asset]
        return {
            "symbol": symbol,
            "research_available": self.brief is not None,
            "regime_warnings": b.get("market_regime_warnings", []),
            "volatility_alerts": vol,
            "upcoming_events": b.get("upcoming_events", []),
        }

    def elevated_risk(self, symbol: str) -> bool:
        c = self.market_context(symbol)
        return bool(c["regime_warnings"] or c["volatility_alerts"])
