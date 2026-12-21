"""STRATEGIST: turns a trading strategy's output into signals, with research as confirmation only.

Research can lower confidence or (if configured) drop a signal that verified news contradicts.
It can never create a signal by itself, and social data never counts (see research_agent.integration).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Sequence

from research_agent.integration import TOPIC_STRATEGIST
from research_agent.risk import base_asset

from .bus import MessageBus
from .models import Signal

StrategyFn = Callable[[str, Sequence[Any], datetime], "Signal | None"]


@dataclass
class StrategistConfig:
    confidence_per_score: float = 0.1     # confidence change per unit of weighted research score
    max_adjustment: float = 0.3           # research can move confidence by at most +-30%
    drop_on_contradiction: bool = True
    contradiction_threshold: float = 1.0  # weighted score at or below -threshold drops the signal
    min_confidence: float = 0.0


class Strategist:
    def __init__(self, strategy: StrategyFn, bus: MessageBus, research: Any | None = None,
                 config: StrategistConfig | None = None):
        self.strategy = strategy
        self.research = research  # anything with confirm_signal(asset, direction)
        self.config = config or StrategistConfig()
        self.brief: dict[str, Any] | None = None
        self.dropped: list[dict[str, Any]] = []
        bus.subscribe(TOPIC_STRATEGIST, self._on_brief)

    def _on_brief(self, _topic: str, msg: dict[str, Any]) -> None:
        self.brief = msg

    def negative_warnings(self, symbol: str) -> list[dict[str, Any]]:
        return ((self.brief or {}).get("assets", {}).get(base_asset(symbol), {}) or {}).get("negative_warnings", [])

    def evaluate(self, symbol: str, candles: Sequence[Any], now: datetime) -> Signal | None:
        sig = self.strategy(symbol, candles, now)
        if sig is None:
            return None
        if self.research is None:
            return sig
        try:
            conf = self.research.confirm_signal(base_asset(symbol), sig.direction)
        except Exception as e:  # noqa: BLE001 - research outage: keep the strategy's own signal
            sig.research = {"verdict": "UNAVAILABLE", "error": type(e).__name__}
            return sig
        sig.research = conf
        cfg = self.config
        score = float(conf.get("weighted_score", 0.0))
        if cfg.drop_on_contradiction and conf.get("verdict") == "CONTRADICTS" and score <= -cfg.contradiction_threshold:
            self.dropped.append({"symbol": symbol, "direction": sig.direction, "at": now.isoformat(), "research": conf})
            return None
        adj = max(-cfg.max_adjustment, min(cfg.max_adjustment, score * cfg.confidence_per_score))
        sig.confidence = max(0.0, min(1.0, sig.confidence * (1 + adj)))
        return sig if sig.confidence >= cfg.min_confidence else None
