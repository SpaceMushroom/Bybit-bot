from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Signal:
    """A trade idea from STRATEGIST. Not an order."""

    symbol: str
    direction: str  # "LONG" | "SHORT"
    confidence: float
    strategy: str
    at: datetime
    reason: str = ""
    research: dict[str, Any] = field(default_factory=dict)  # confirm_signal() result, if any

    @property
    def side(self) -> str:
        return "Buy" if self.direction == "LONG" else "Sell"


@dataclass
class OrderRequest:
    symbol: str
    side: str  # "Buy" | "Sell"
    qty: float
    price: float
    at: datetime
    reduce_only: bool = False
    signal: Signal | None = None


@dataclass
class ShieldDecision:
    approved: bool
    qty: float
    reasons: list[str]
    research_action: str = "NONE"
    research_reasons: list[str] = field(default_factory=list)


@dataclass
class Fill:
    symbol: str
    side: str
    qty: float
    price: float
    at: datetime
    reduce_only: bool
