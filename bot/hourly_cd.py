"""Strategies C and D from the A–D research (1h candles, long-only spot, no leverage).

C: closes near the highs and more trades than usual, in an uptrend. Entry ``z72(clv) > 1`` and
   ``z72(cnt) > 0`` and close above the 720h SMA. Hold 24h after the last bar where the entry rule held.
D: sharp 6h drop with high volatility, in an uptrend. Entry ``z6(ret) < -2`` and ``z24(rng) > 0`` and
   close above the 720h SMA. Hold 72h after the last bar where the entry rule held.

``target_series`` reproduces the research's pandas reference exactly (rolling windows, NaN handling,
forward fill), in pure Python, so the bot needs no extra dependency. The signal at the close of hour t is
executed at the open of hour t+1. No stop or profit target: a position ends only when the hold expires.

These rules were selected from a 20,000-rule search. They beat buy-and-hold on unseen coins, but their edge
was weak in 2025-2026. Paper mode only until a forward test confirms them (see docs/CD_PAPER.md).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from .models import Signal

NAN = float("nan")
LOOKBACK = 720       # z-score normalisation window and trend SMA (30 days)
MIN_LOOKBACK = 360   # min observations for the normalisation window
HISTORY_BARS = 1000  # bars to fetch: 72 + 720 for a full z72, 720 for the trend, plus margin


@dataclass(frozen=True)
class RuleSpec:
    name: str
    a: tuple[str, int, str, float]  # (feature, window, op, threshold)
    b: tuple[str, int, str, float]
    trend: bool
    hold_hours: int


RULES: dict[str, RuleSpec] = {
    "C": RuleSpec("C", ("clv", 72, ">", 1.0), ("cnt", 72, ">", 0.0), True, 24),
    "D": RuleSpec("D", ("ret", 6, "<", -2.0), ("rng", 24, ">", 0.0), True, 72),
}


@dataclass
class Candle:
    """One closed 1h candle. ``t`` is the open time (UTC)."""

    t: datetime
    o: float
    h: float
    l: float
    c: float
    quote_volume: float = 0.0
    count: float = 0.0


def _isnan(x: float) -> bool:
    return x != x


def _log(x: float) -> float:
    return math.log(x) if x > 0 else NAN


def _ffill(xs: list[float]) -> list[float]:
    out, last = [], NAN
    for x in xs:
        if not _isnan(x) and not math.isinf(x):
            last = x
        out.append(last)
    return out


def rolling_mean(xs: Sequence[float], w: int, min_periods: int) -> list[float]:
    """pandas ``Series.rolling(w, min_periods).mean()``: NaNs are skipped and counted out."""
    out, s, n = [], 0.0, 0
    for i, x in enumerate(xs):
        if not _isnan(x):
            s += x
            n += 1
        if i >= w and not _isnan(xs[i - w]):
            s -= xs[i - w]
            n -= 1
        out.append(s / n if n >= min_periods and n > 0 else NAN)
    return out


def rolling_std(xs: Sequence[float], w: int, min_periods: int) -> list[float]:
    """pandas ``Series.rolling(w, min_periods).std()`` (ddof=1).

    Sliding sums of ``x - k`` and ``(x - k)**2``, with ``k`` re-centred to the window mean every ``w`` bars
    to keep cancellation error negligible."""
    out: list[float] = []
    k, s1, s2, n = 0.0, 0.0, 0.0, 0
    for i, x in enumerate(xs):
        if i % w == 0 and i:
            win = [v for v in xs[i - w + 1: i] if not _isnan(v)]  # current window minus the incoming bar
            k = sum(win) / len(win) if win else 0.0
            s1 = sum(v - k for v in win)
            s2 = sum((v - k) ** 2 for v in win)
            n = len(win)
        else:
            if i >= w and not _isnan(xs[i - w]):
                d = xs[i - w] - k
                s1 -= d
                s2 -= d * d
                n -= 1
        if not _isnan(x):
            d = x - k
            s1 += d
            s2 += d * d
            n += 1
        if n < max(min_periods, 2):
            out.append(NAN)
            continue
        var = (s2 - s1 * s1 / n) / (n - 1)
        out.append(math.sqrt(var) if var > 0 else 0.0)
    return out


def zscore(xs: Sequence[float], w: int) -> list[float]:
    """``z_w(x)``: w-hour mean of x, standardised by its own 720h rolling mean and std."""
    s = rolling_mean(xs, w, w)
    mu = rolling_mean(s, LOOKBACK, MIN_LOOKBACK)
    sd = rolling_std(s, LOOKBACK, MIN_LOOKBACK)
    return [(a - b) / c if c and not _isnan(c) and not _isnan(a) and not _isnan(b) else NAN
            for a, b, c in zip(s, mu, sd)]


def features(candles: Sequence[Candle]) -> tuple[dict[str, list[float]], list[bool]]:
    c = [x.c for x in candles]
    lc = [_log(x) for x in c]
    f = {
        "ret": [NAN] + [b - a for a, b in zip(lc, lc[1:])],
        "rng": [_log((x.h - x.l) / x.c) if x.h != x.l and x.c > 0 else NAN for x in candles],
        "clv": [((x.c - x.l) - (x.h - x.c)) / (x.h - x.l) if x.h != x.l else NAN for x in candles],
        "cnt": [_log(x.count) for x in candles],
    }
    f = {k: _ffill(v) for k, v in f.items()}
    sma = rolling_mean(c, LOOKBACK, LOOKBACK)
    trend = [not _isnan(m) and px > m for px, m in zip(c, sma)]
    return f, trend


def hold(cond: Sequence[bool], hours: int) -> list[int]:
    """1 while fewer than ``hours`` bars have passed since the last bar where ``cond`` was true."""
    out, last = [], None
    for i, ok in enumerate(cond):
        if ok:
            last = i
        out.append(1 if last is not None and i - last < hours else 0)
    return out


def _test(v: float, op: str, thr: float) -> bool:
    if _isnan(v):
        return False
    return v > thr if op == ">" else v < thr


def entry_conditions(candles: Sequence[Candle], rule: RuleSpec) -> list[bool]:
    f, trend = features(candles)
    za = zscore(f[rule.a[0]], rule.a[1])
    zb = zscore(f[rule.b[0]], rule.b[1])
    return [_test(a, rule.a[2], rule.a[3]) and _test(b, rule.b[2], rule.b[3]) and (tr or not rule.trend)
            for a, b, tr in zip(za, zb, trend)]


def target_series(candles: Sequence[Candle], name: str) -> list[int]:
    """Target position (0 or 1) at the close of every candle, for rule ``name`` ("C" or "D")."""
    rule = RULES[name]
    return hold(entry_conditions(candles, rule), rule.hold_hours)


def hold_strategy(name: str):
    """A STRATEGIST ``StrategyFn``: LONG while rule ``name`` wants to hold the coin after the last closed candle.

    ``candles`` must be closed 1h :class:`Candle` objects, oldest first, at least ``HISTORY_BARS`` long for
    full-fidelity z-scores (fewer bars give no signal until the windows fill).
    """
    rule = RULES[name]

    def strategy(symbol: str, candles: Sequence[Candle], now: datetime) -> Signal | None:
        if len(candles) < LOOKBACK + rule.a[1]:
            return None
        if target_series(candles, name)[-1] != 1:
            return None
        return Signal(symbol, "LONG", 1.0, f"hourly_{name}", now,
                      f"rule {name}: entry held within the last {rule.hold_hours}h")

    return strategy
