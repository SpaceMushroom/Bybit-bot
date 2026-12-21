"""Example strategy. Replace with the bot's real strategy; STRATEGIST accepts any ``StrategyFn``."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence

from .models import Signal


def _ema(vals: Sequence[float], n: int) -> list[float]:
    k, out, e = 2 / (n + 1), [], None
    for v in vals:
        e = v if e is None else e + k * (v - e)
        out.append(e)
    return out


def ema_cross(fast: int = 20, slow: int = 50, name: str = "ema_cross"):
    """Signal on the bar where the fast EMA crosses the slow EMA. ``candles`` items need ``.c`` (close)."""

    def strategy(symbol: str, candles: Sequence[Any], now: datetime) -> Signal | None:
        if len(candles) < slow + 2:
            return None
        closes = [c.c for c in candles[-(slow * 4):]]
        f, s = _ema(closes, fast), _ema(closes, slow)
        if f[-2] <= s[-2] and f[-1] > s[-1]:
            return Signal(symbol, "LONG", 1.0, name, now, "fast EMA crossed above slow EMA")
        if f[-2] >= s[-2] and f[-1] < s[-1]:
            return Signal(symbol, "SHORT", 1.0, name, now, "fast EMA crossed below slow EMA")
        return None

    return strategy
