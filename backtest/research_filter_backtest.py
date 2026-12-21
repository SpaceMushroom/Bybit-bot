"""Backtest: the bot's decision pipeline with and without the Research Agent, on real historical candles.

    python -m backtest.research_filter_backtest --data DIR [--out report.json]

DIR holds Binance USDT-M futures 5m kline zips (public archive, data.binance.vision), e.g.
``BTCUSDT-5m-2024-01.zip``. Candles are resampled to 15m. Each signal runs through the real
STRATEGIST -> SHIELD -> PaperExecutor path (``bot`` package). With research on, SHIELD consults the
Research Agent's ``EventRiskAdvisor`` (macro windows around FOMC, CPI and NFP). Offline; no orders anywhere.

News, on-chain and social rules cannot be replayed (no historical archive), so only the macro rule is tested.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import statistics
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot import MessageBus, Signal
from bot.app import build_bot
from research_agent.evaluation import InfluenceController, PerformanceTracker, TradeOutcome
from research_agent.risk import EventRiskAdvisor, EventRiskConfig, MacroRule, ShieldResearchHook

from .macro_events import us_macro_events

UTC = timezone.utc
BAR = timedelta(minutes=15)
OOS_START = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass
class Bar:
    t: datetime
    o: float
    h: float
    l: float
    c: float


def load_15m(data: Path, symbol: str) -> list[Bar]:
    raw: list[tuple[int, float, float, float, float]] = []
    for f in sorted(data.glob(f"{symbol}-5m-*.zip")):
        with zipfile.ZipFile(f) as z:
            for name in z.namelist():
                for row in csv.reader(io.TextIOWrapper(z.open(name), "utf-8")):
                    if row and row[0].isdigit():
                        ts = int(row[0])
                        raw.append((ts // 1000 if ts < 1e14 else ts // 1_000_000, *map(float, row[1:5])))
    raw.sort()
    out: list[Bar] = []
    for ts, o, h, l, c in raw:
        b0 = ts - ts % 900
        if out and int(out[-1].t.timestamp()) == b0:
            b = out[-1]
            b.h, b.l, b.c = max(b.h, h), min(b.l, l), c
        else:
            out.append(Bar(datetime.fromtimestamp(b0, UTC), o, h, l, c))
    return out


# ------------------------------------------------------------------ example strategies (placeholders)

def _ema(v, n):
    k, e, out = 2 / (n + 1), None, []
    for x in v:
        e = x if e is None else e + k * (x - e)
        out.append(e)
    return out


def _rsi(c, n=14):
    out, g, l = [50.0] * len(c), 0.0, 0.0
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        g, l = (g * (n - 1) + max(d, 0)) / n, (l * (n - 1) + max(-d, 0)) / n
        out[i] = 100 - 100 / (1 + g / l) if l else 100
    return out


def precompute(name: str, bars: list[Bar]) -> dict[int, str]:
    """Signals at the close of bar i (entry at the open of bar i+1)."""
    c, sig = [b.c for b in bars], {}
    if name == "ema_cross_20_50":
        f, s = _ema(c, 20), _ema(c, 50)
        for i in range(51, len(bars) - 1):
            if f[i - 1] <= s[i - 1] and f[i] > s[i]:
                sig[i] = "LONG"
            elif f[i - 1] >= s[i - 1] and f[i] < s[i]:
                sig[i] = "SHORT"
    elif name == "breakout_24h":
        from collections import deque
        n, hq, lq = 96, deque(), deque()  # monotonic queues for rolling max/min of the previous n bars
        for i in range(len(bars) - 1):
            if i >= n:
                if c[i] > bars[hq[0]].h:
                    sig[i] = "LONG"
                elif c[i] < bars[lq[0]].l:
                    sig[i] = "SHORT"
            while hq and bars[hq[-1]].h <= bars[i].h:
                hq.pop()
            hq.append(i)
            while lq and bars[lq[-1]].l >= bars[i].l:
                lq.pop()
            lq.append(i)
            while hq[0] <= i - n:
                hq.popleft()
            while lq[0] <= i - n:
                lq.popleft()
    elif name == "rsi_reversion":
        r = _rsi(c)
        for i in range(15, len(bars) - 1):
            if r[i - 1] >= 25 > r[i]:
                sig[i] = "LONG"
            elif r[i - 1] <= 75 < r[i]:
                sig[i] = "SHORT"
    return sig


STRATEGIES = ("ema_cross_20_50", "breakout_24h", "rsi_reversion")


# ------------------------------------------------------------------ simulation through the bot pipeline

class Clock:
    now: datetime = datetime(2000, 1, 1, tzinfo=UTC)


def run(symbol: str, bars: list[Bar], signals: dict[int, str], advisor: EventRiskAdvisor | None, events,
        hold_bars: int = 48, stop: float = 0.02) -> list[dict]:
    clock = Clock()
    bot = build_bot({"research_enabled": False, "shield": {"max_position_usd": 1e12, "max_daily_loss_pct": 1e9},
                     "risk_per_trade_usd": 1_000.0}, bus=MessageBus(),
                    strategy=lambda s, _c, now: Signal(s, pending["dir"], 1.0, "bt", now))
    if advisor is not None:  # SHIELD consults the Research Agent's real risk advisor at simulated time
        bot.shield.research_hook = ShieldResearchHook(
            lambda s: advisor.assess(s, clock.now, [], events, last_research_update=clock.now))
    pending: dict = {}
    trades, i, n = [], 0, len(bars)
    keys = sorted(signals)
    for i in keys:
        if i + 1 >= n or (trades and i + 1 <= trades[-1]["exit_i"]):
            continue
        b = bars[i + 1]
        clock.now, pending["dir"] = b.t, signals[i]
        entry = bot.coordinator.on_bar(symbol, (), b.o, b.t)
        if not entry or not entry["approved"]:
            continue
        pos = bot.executor.positions[symbol]
        d, px, exit_px, j = pos.direction, pos.entry, None, i + 1
        for j in range(i + 1, min(i + 1 + hold_bars, n)):
            bj = bars[j]
            if d == 1 and bj.l <= px * (1 - stop):
                exit_px = px * (1 - stop)
                break
            if d == -1 and bj.h >= px * (1 + stop):
                exit_px = px * (1 + stop)
                break
        exit_px = exit_px or bars[j].c
        tr = bot.coordinator.close(symbol, exit_px, bars[j].t)
        trades.append({"t": b.t, "exit_i": j, "ret": tr["return_pct"], "dir": d})
    return trades


def stats(rets: list[float]) -> dict:
    if not rets:
        return {"trades": 0}
    eq = peak = 1.0
    mdd = 0.0
    for r in rets:
        eq *= 1 + 0.1 * r / 100  # each trade uses 10% of equity (1000 USD notional on 10000)
        peak = max(peak, eq)
        mdd = max(mdd, 1 - eq / peak)
    return {"trades": len(rets), "account_return_pct": round((eq - 1) * 100, 2), "mean_trade_pct": round(statistics.mean(rets), 3),
            "win_rate": round(sum(r > 0 for r in rets) / len(rets), 3), "max_drawdown_pct": round(mdd * 100, 2),
            "stop_outs": sum(r <= -2.0 for r in rets)}


def welch_t(a, b):
    if len(a) < 2 or len(b) < 2:
        return None
    se = math.sqrt(statistics.variance(a) / len(a) + statistics.variance(b) / len(b))
    return round((statistics.mean(a) - statistics.mean(b)) / se, 2) if se else None


def event_study(bars: list[Bar], events) -> dict:
    """15m bar range around each release vs the median range of the same 15m slot on other days."""
    idx = {b.t: k for k, b in enumerate(bars)}
    rng = [(b.h - b.l) / b.o for b in bars]
    ev_bars = {e.scheduled_at - timedelta(minutes=e.scheduled_at.minute % 15) for e in events}
    slot: dict[tuple[int, int], list[float]] = {}
    for k, b in enumerate(bars):
        if b.t not in ev_bars:
            slot.setdefault((b.t.hour, b.t.minute), []).append(rng[k])
    base = {s: statistics.median(v) for s, v in slot.items()}
    out = {}
    for kind in ("FOMC", "CPI", "NFP"):
        ratios = []
        for e in events:
            t0 = e.scheduled_at - timedelta(minutes=e.scheduled_at.minute % 15)
            if e.category == kind and t0 in idx:
                ratios.append(rng[idx[t0]] / base[(t0.hour, t0.minute)])
        if ratios:
            out[kind] = {"events": len(ratios), "median_range_vs_normal": round(statistics.median(ratios), 2),
                         "share_2x_normal": round(sum(r >= 2 for r in ratios) / len(ratios), 2)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    ap.add_argument("--out", type=Path, default=Path("backtest_report.json"))
    a = ap.parse_args(argv)
    data = {s: load_15m(a.data, s) for s in a.symbols.split(",")}
    last = min(b[-1].t for b in data.values())
    events = us_macro_events(until=last)
    windows = {"default_15m_before_30m_after": (15, 30), "wide_60m_before_120m_after": (60, 120)}
    report = {"data": {s: {"bars_15m": len(b), "from": b[0].t, "to": b[-1].t} for s, b in data.items()},
              "events": {k: sum(e.category == k for e in events) for k in ("FOMC", "CPI", "NFP")},
              "event_study": {s: event_study(b, events) for s, b in data.items()}, "runs": {}}
    for sym, bars in data.items():
        for st in STRATEGIES:
            sig = precompute(st, bars)
            base = run(sym, bars, sig, None, events)
            report["runs"].setdefault("without_research", {})[f"{st}/{sym}"] = base
            for w, (bef, aft) in windows.items():
                adv = EventRiskAdvisor(EventRiskConfig(rules=[], macro=MacroRule(
                    window_before=timedelta(minutes=bef), window_after=timedelta(minutes=aft))))
                with_r = run(sym, bars, sig, adv, events)
                # label baseline trades with the advice SHIELD would have received at entry
                for t in base:
                    t.setdefault("advice", {})[w] = adv.assess(sym, t["t"], [], events, last_research_update=t["t"]).action.value
                report["runs"].setdefault(w, {})[f"{st}/{sym}"] = with_r
    summary = summarize(report, windows)
    report["summary"] = summary
    a.out.write_text(json.dumps(report, indent=1, default=str))
    print(json.dumps({k: report[k] for k in ("data", "events", "event_study")}, indent=1, default=str))
    print(json.dumps(summary, indent=1, default=str))
    return 0


def summarize(report: dict, windows: dict) -> dict:
    out: dict = {}
    base_runs = report["runs"]["without_research"]
    for period, sel in (("2024-2025", lambda t: t["t"] < OOS_START), ("2026_oos", lambda t: t["t"] >= OOS_START)):
        p: dict = {}
        all_base = [t for ts in base_runs.values() for t in ts if sel(t)]
        p["without_research"] = stats([t["ret"] for t in all_base])
        for w in windows:
            with_r = [t for ts in report["runs"][w].values() for t in ts if sel(t)]
            blocked = [t["ret"] for t in all_base if t["advice"][w] == "BLOCK_NEW_ENTRIES"]
            allowed = [t["ret"] for t in all_base if t["advice"][w] != "BLOCK_NEW_ENTRIES"]
            per = {}
            for key in base_runs:
                b0 = stats([t["ret"] for t in base_runs[key] if sel(t)])
                b1 = stats([t["ret"] for t in report["runs"][w][key] if sel(t)])
                per[key] = {"without": b0.get("account_return_pct"), "with": b1.get("account_return_pct")}
            p[w] = {"with_research": stats([t["ret"] for t in with_r]),
                    "baseline_trades_research_would_block": len(blocked),
                    "their_mean_trade_pct": round(statistics.mean(blocked), 3) if blocked else None,
                    "their_stop_out_rate": round(sum(r <= -2.0 for r in blocked) / len(blocked), 3) if blocked else None,
                    "other_trades_mean_pct": round(statistics.mean(allowed), 3) if allowed else None,
                    "other_trades_stop_out_rate": round(sum(r <= -2.0 for r in allowed) / len(allowed), 3) if allowed else None,
                    "t_stat_other_minus_blocked": welch_t(allowed, blocked),
                    "per_strategy_account_return_pct": per,
                    "improved_runs": sum(1 for v in per.values() if (v["with"] or 0) > (v["without"] or 0)),
                    "worse_runs": sum(1 for v in per.values() if (v["with"] or 0) < (v["without"] or 0))}
        out[period] = p
    # The module's own rule (spec L): would InfluenceController keep or reduce research influence?
    for w in windows:
        tr = PerformanceTracker()
        for key, ts in base_runs.items():
            for k, t in enumerate(ts):
                if t["t"] >= OOS_START:
                    tr.record_trade(TradeOutcome(f"{key}-{k}", key.split("/")[1], t["t"], t["ret"], "backtest_oos",
                                                 research_action=t["advice"][w]))
        ic = InfluenceController()
        ic.update(tr, datetime.now(UTC))
        out.setdefault("influence_controller_oos", {})[w] = ic.history[-1]
    return out


if __name__ == "__main__":
    raise SystemExit(main())
