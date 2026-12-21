"""Replay strategies C and D through the real paper-trading path on historical 1h candles.

    python -m backtest.cd_replay --data DIR [--symbols BTCUSDT,ETHUSDT,...] [--start 2021-01-01] [--out report.json]

DIR holds Binance spot 1h kline zips from the public archive (data.binance.vision), e.g.
``BTCUSDT-1h-2024-01.zip``. Targets come from ``bot.hourly_cd`` at each hour's close; every entry and exit goes
through STRATEGIST -> SHIELD -> COORDINATOR -> PaperExecutor at the next hour's open, exactly as in
``bot.cd_paper``. Offline; no orders anywhere.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import statistics
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot.cd_paper import DEFAULT_SYMBOLS, CDPaperConfig, CDPaperRunner
from bot.hourly_cd import Candle, target_series

UTC = timezone.utc


def load_1h(data: Path, symbol: str) -> list[Candle]:
    rows: dict[int, Candle] = {}
    for f in sorted(data.glob(f"{symbol}-1h-*.zip")):
        with zipfile.ZipFile(f) as z:
            for name in z.namelist():
                for r in csv.reader(io.TextIOWrapper(z.open(name), "utf-8")):
                    if r and r[0].isdigit():
                        ts = int(r[0])
                        ts = ts // 1000 if ts < 1e14 else ts // 1_000_000
                        rows[ts] = Candle(datetime.fromtimestamp(ts, UTC), float(r[1]), float(r[2]), float(r[3]),
                                          float(r[4]), float(r[7]), float(r[8]))
    out: list[Candle] = []
    for ts in sorted(rows):  # fill missing hours with flat, zero-volume candles (as the research did)
        while out and out[-1].t + timedelta(hours=1) < rows[ts].t:
            p = out[-1]
            out.append(Candle(p.t + timedelta(hours=1), p.c, p.c, p.c, p.c, 0.0, 0.0))
        out.append(rows[ts])
    return out


def sharpe(daily: list[float]) -> float:
    if len(daily) < 30 or statistics.pstdev(daily) == 0:
        return float("nan")
    return statistics.mean(daily) / statistics.stdev(daily) * math.sqrt(365)


def summary(equity: list[tuple[datetime, float]]) -> dict:
    daily = [b / a - 1 for (_, a), (_, b) in zip(equity, equity[1:])]
    peak, mdd = equity[0][1], 0.0
    for _, v in equity:
        peak = max(peak, v)
        mdd = max(mdd, 1 - v / peak)
    years = len(daily) / 365 or 1
    return {"sharpe": round(sharpe(daily), 2), "annual_return_pct": round(((equity[-1][1] / equity[0][1]) ** (1 / years) - 1) * 100, 1),
            "max_drawdown_pct": round(mdd * 100, 1), "days": len(daily)}


def replay(data: Path, symbols: list[str], start: datetime, sleeves: dict[str, float], fee: float, slip: float) -> dict:
    cand = {s: load_1h(data, s) for s in symbols}
    cand = {s: c for s, c in cand.items() if c}
    tg = {s: {name: target_series(c, name) for name in sleeves} for s, c in cand.items()}
    idx = {s: {c.t: i for i, c in enumerate(cs)} for s, cs in cand.items()}
    cfg = CDPaperConfig(symbols=tuple(cand), sleeves=sleeves, fee_rate=fee, slippage=slip, state_path=None,
                        journal_path=None, max_daily_loss_pct=100.0)
    runner = CDPaperRunner(cfg, data=object())
    end = max(c[-1].t for c in cand.values())
    t, equity, by_sleeve = start, [], {n: [] for n in sleeves}
    while t <= end:
        for s, cs in cand.items():
            i = idx[s].get(t)  # candle t is forming; decide on the close of t-1, trade at the open of t
            if i is None or i == 0:
                continue
            runner.apply(s, {n: tg[s][n][i - 1] for n in sleeves}, cs[i].o, t)
        if t.hour == 0:
            st = runner.status()
            equity.append((t, st["equity_usd"]))
            for n in sleeves:
                by_sleeve[n].append((t, st["sleeves"][n]["equity_usd"]))
        t += timedelta(hours=1)
    out = {"symbols": list(cand), "start": start.isoformat(), "end": end.isoformat(), "total": summary(equity),
           "sleeves": {n: summary(v) for n, v in by_sleeve.items()}, "years": {}}
    for y in sorted({d.year for d, _ in equity}):
        e = [x for x in equity if x[0].year == y]
        if len(e) > 30:
            out["years"][y] = summary(e)
    since = [x for x in equity if x[0] >= datetime(2025, 3, 1, tzinfo=UTC)]
    if len(since) > 30:
        out["since_2025_03"] = summary(since)
    st = runner.status()
    out["trades"] = {n: v["closed_trades"] for n, v in st["sleeves"].items()}
    out["win_rate_pct"] = {n: v["win_rate_pct"] for n, v in st["sleeves"].items()}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="backtest.cd_replay")
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    ap.add_argument("--start", default="2021-01-01")
    ap.add_argument("--fee", type=float, default=0.001)
    ap.add_argument("--slippage", type=float, default=0.0005)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    rep = replay(a.data, a.symbols.split(","), datetime.fromisoformat(a.start).replace(tzinfo=UTC),
                 {"C": 0.5, "D": 0.5}, a.fee, a.slippage)
    text = json.dumps(rep, indent=1, default=str)
    if a.out:
        a.out.write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
