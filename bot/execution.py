"""Paper executor. Simulated fills only: no network, no API keys, no exchange client."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .models import Fill, OrderRequest


@dataclass
class Position:
    symbol: str
    direction: int  # 1 long, -1 short
    qty: float
    entry: float
    opened_at: datetime
    meta: dict[str, Any] = field(default_factory=dict)


class PaperExecutor:
    def __init__(self, equity_usd: float = 10_000.0, fee_rate: float = 0.00055, slippage: float = 0.0002):
        self.equity_usd = equity_usd
        self.start_equity = equity_usd
        self.fee_rate = fee_rate
        self.slippage = slippage
        self.positions: dict[str, Position] = {}
        self.fills: list[Fill] = []
        self.closed: list[dict[str, Any]] = []

    def execute(self, order: OrderRequest, qty: float, meta: dict[str, Any] | None = None) -> Fill:
        cost = self.fee_rate + self.slippage
        fill = Fill(order.symbol, order.side, qty, order.price, order.at, order.reduce_only)
        if order.reduce_only:
            pos = self.positions.pop(order.symbol)
            gross = pos.direction * (order.price / pos.entry - 1)
            ret = gross - 2 * cost
            pnl = ret * pos.qty * pos.entry
            self.equity_usd += pnl
            self.closed.append({"symbol": pos.symbol, "direction": pos.direction, "entry": pos.entry,
                                "exit": order.price, "opened_at": pos.opened_at, "closed_at": order.at,
                                "return_pct": ret * 100, "pnl_usd": pnl, **pos.meta})
        else:
            self.positions[order.symbol] = Position(order.symbol, 1 if order.side == "Buy" else -1, qty, order.price,
                                                    order.at, dict(meta or {}))
        self.fills.append(fill)
        return fill
