"""Hourly paper trading of strategies C and D. Simulated fills only: no exchange client, no keys, no orders.

    python -m bot.cd_paper --config config/cd_paper.example.json [--once]

Capital is split into one sleeve per strategy (default C 50 %, D 50 %). Each sleeve is a full bot stack
(STRATEGIST -> SHIELD -> COORDINATOR -> PaperExecutor) and gives every coin an equal slice of its equity
(sleeve equity / number of coins, fixed when the position opens). A few seconds after every UTC hour the runner:

1. fetches closed 1h candles for every coin (``bot.market_data``);
2. computes each rule's target (0 or 1) at the last closed candle (``bot.hourly_cd``);
3. target 1 and no position: asks the sleeve's COORDINATOR to enter at the open of the new hour (STRATEGIST and
   SHIELD still apply, including the Research Agent if enabled);
   target 0 and a position: closes it at the same price.

State (equity, open positions, closed trades) is saved to a JSON file after every hour, so a restart continues
the same paper account. Every entry and exit is appended to a JSONL journal.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from .app import Bot, build_bot
from .bus import MessageBus
from .execution import Position
from .hourly_cd import RULES, Candle, target_series
from .market_data import BinanceKlines
from .models import Signal

log = logging.getLogger(__name__)
UTC = timezone.utc

DEFAULT_SYMBOLS = (  # coins from the research's training and test sets that trade on Bybit spot
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "ADAUSDT", "DOGEUSDT", "LTCUSDT", "LINKUSDT",
    "AVAXUSDT", "BCHUSDT", "DOTUSDT", "ATOMUSDT", "NEARUSDT", "UNIUSDT", "AAVEUSDT", "XLMUSDT", "TRXUSDT",
    "FILUSDT", "ETCUSDT",
)


@dataclass
class CDPaperConfig:
    symbols: Sequence[str] = DEFAULT_SYMBOLS
    sleeves: dict[str, float] = field(default_factory=lambda: {"C": 0.5, "D": 0.5})
    equity_usd: float = 10_000.0
    fee_rate: float = 0.001        # Bybit spot base taker fee
    slippage: float = 0.0005
    max_daily_loss_pct: float = 5.0
    position_cap_multiple: float = 2.0  # SHIELD max position = slice at start x this (room for equity growth)
    state_path: str | None = "cd_paper_state.json"
    journal_path: str | None = "cd_paper_journal.jsonl"
    data_base_url: str = "https://data-api.binance.vision"
    run_delay_seconds: int = 20    # wait after the hour so the exchange has closed the candle
    research_enabled: bool = False
    research: dict[str, Any] | None = None
    strategist: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CDPaperConfig":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        cfg = cls(**known)
        bad = set(cfg.sleeves) - set(RULES)
        if bad or not cfg.sleeves:
            raise ValueError(f"unknown sleeves {sorted(bad)}; use {sorted(RULES)}")
        if abs(sum(cfg.sleeves.values()) - 1.0) > 1e-9:
            raise ValueError("sleeve weights must sum to 1")
        return cfg


class CDPaperRunner:
    def __init__(self, cfg: CDPaperConfig, data: Any | None = None, research: Any | None = None,
                 bus: MessageBus | None = None):
        self.cfg = cfg
        self.data = data or BinanceKlines(cfg.data_base_url)
        self.bus = bus or MessageBus()
        if research is None and cfg.research_enabled and cfg.research:
            from research_agent.config import build_agent
            research, _skipped = build_agent(cfg.research, bus=self.bus)
        self.research = research
        self.targets: dict[tuple[str, str], int] = {}
        self.last_price: dict[str, float] = {}
        self.events: list[dict[str, Any]] = []
        n = len(cfg.symbols)
        self.sleeves: dict[str, Bot] = {}
        for name, w in cfg.sleeves.items():
            eq = cfg.equity_usd * w
            self.sleeves[name] = build_bot({
                "research_enabled": False,  # the shared agent, if any, is passed in below
                "risk_per_trade_usd": eq / n,
                "paper": {"equity_usd": eq, "fee_rate": cfg.fee_rate, "slippage": cfg.slippage},
                "shield": {"max_position_usd": eq / n * cfg.position_cap_multiple, "max_open_positions": n,
                           "max_daily_loss_pct": cfg.max_daily_loss_pct, "allowed_symbols": list(cfg.symbols)},
                "strategist": cfg.strategist,
            }, research=self.research, bus=self.bus, strategy=self._strategy(name))
        self.load_state()

    def _strategy(self, name: str):
        def strategy(symbol: str, candles: Sequence[Candle], now: datetime) -> Signal | None:
            if self.targets.get((name, symbol)) != 1:
                return None
            rule = RULES[name]
            return Signal(symbol, "LONG", 1.0, f"hourly_{name}", now,
                          f"rule {name}: entry held within the last {rule.hold_hours}h")
        return strategy

    # ------------------------------------------------------------------ hourly step

    def step(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Run one hourly decision for every coin. ``now`` is a time inside the new (forming) hour."""
        now = now or datetime.now(UTC)
        hour = now.replace(minute=0, second=0, microsecond=0)
        out: list[dict[str, Any]] = []
        for sym in self.cfg.symbols:
            try:
                candles, open_px = self.data.fetch(sym, now)
            except Exception as e:  # noqa: BLE001 - one coin's data outage must not stop the others
                out.append(self._event(hour, sym, "-", "data_error", f"{type(e).__name__}: {e}"))
                continue
            if not candles or candles[-1].t != hour - timedelta(hours=1):
                out.append(self._event(hour, sym, "-", "stale_data", "last closed candle is not the previous hour"))
                continue
            targets = {name: target_series(candles, name)[-1] for name in self.sleeves}
            out += self.apply(sym, targets, open_px or candles[-1].c, hour, candles)
        self.save_state()
        return out

    def apply(self, sym: str, targets: dict[str, int], price: float, at: datetime,
              candles: Sequence[Candle] = ()) -> list[dict[str, Any]]:
        """Move each sleeve's position in ``sym`` to its target, trading at ``price``."""
        out = []
        self.last_price[sym] = price
        n = len(self.cfg.symbols)
        for name, bot in self.sleeves.items():
            tgt = targets.get(name, 0)
            self.targets[(name, sym)] = tgt
            held = sym in bot.executor.positions
            if tgt == 1 and not held:
                bot.coordinator.risk_per_trade_usd = bot.executor.equity_usd / n
                d = bot.coordinator.on_bar(sym, candles, price, at)
                if d is None:
                    out.append(self._event(at, sym, name, "entry_dropped", "STRATEGIST dropped the signal"))
                else:
                    out.append(self._event(at, sym, name, "enter" if d["approved"] else "entry_rejected",
                                           "; ".join(d["reasons"]), price=price))
            elif tgt == 0 and held:
                t = bot.coordinator.close(sym, price, at, reason="hold expired")
                if t is not None:
                    out.append(self._event(at, sym, name, "exit", "hold expired", price=price,
                                           return_pct=round(t["return_pct"], 4), pnl_usd=round(t["pnl_usd"], 2)))
        return out

    def _event(self, at: datetime, sym: str, sleeve: str, kind: str, detail: str, **extra) -> dict[str, Any]:
        e = {"at": at.isoformat(), "symbol": sym, "sleeve": sleeve, "event": kind, "detail": detail, **extra}
        self.events.append(e)
        del self.events[:-1000]
        if self.cfg.journal_path and kind not in ("stale_data",):
            with open(self.cfg.journal_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(e) + "\n")
        return e

    # ------------------------------------------------------------------ reporting

    def status(self) -> dict[str, Any]:
        sleeves, total, total_start = {}, 0.0, 0.0
        for name, bot in self.sleeves.items():
            ex = bot.executor
            unreal = sum(p.qty * (self.last_price.get(p.symbol, p.entry) - p.entry) for p in ex.positions.values())
            mtm = ex.equity_usd + unreal
            wins = [t for t in ex.closed if t["return_pct"] > 0]
            sleeves[name] = {
                "equity_usd": round(mtm, 2), "realized_equity_usd": round(ex.equity_usd, 2),
                "return_pct": round((mtm / ex.start_equity - 1) * 100, 3),
                "open_positions": sorted(ex.positions), "closed_trades": len(ex.closed),
                "win_rate_pct": round(len(wins) / len(ex.closed) * 100, 1) if ex.closed else None,
            }
            total += mtm
            total_start += ex.start_equity
        return {"mode": "paper", "equity_usd": round(total, 2),
                "return_pct": round((total / total_start - 1) * 100, 3) if total_start else 0.0,
                "sleeves": sleeves, "recent_events": self.events[-20:]}

    # ------------------------------------------------------------------ persistence

    def save_state(self) -> None:
        if not self.cfg.state_path:
            return
        state = {name: {"equity_usd": b.executor.equity_usd, "start_equity": b.executor.start_equity,
                        "positions": [{**asdict(p), "opened_at": p.opened_at.isoformat()}
                                      for p in b.executor.positions.values()],
                        "closed": [{**t, "opened_at": str(t["opened_at"]), "closed_at": str(t["closed_at"])}
                                   for t in b.executor.closed[-2000:]]}
                 for name, b in self.sleeves.items()}
        p = Path(self.cfg.state_path)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps({"saved_at": datetime.now(UTC).isoformat(), "sleeves": state,
                                   "last_price": self.last_price}, indent=1, default=str))
        tmp.replace(p)

    def load_state(self) -> None:
        if not self.cfg.state_path or not Path(self.cfg.state_path).exists():
            return
        data = json.loads(Path(self.cfg.state_path).read_text())
        self.last_price.update(data.get("last_price", {}))
        for name, s in data.get("sleeves", {}).items():
            if name not in self.sleeves:
                log.warning("state has sleeve %s that is not configured; ignored", name)
                continue
            ex = self.sleeves[name].executor
            ex.equity_usd, ex.start_equity = s["equity_usd"], s["start_equity"]
            ex.closed = list(s.get("closed", []))
            for p in s.get("positions", []):
                ex.positions[p["symbol"]] = Position(p["symbol"], p["direction"], p["qty"], p["entry"],
                                                     datetime.fromisoformat(p["opened_at"]), p.get("meta", {}))


def _next_run(now: datetime, delay: int) -> datetime:
    return now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1, seconds=delay)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bot.cd_paper")
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--once", action="store_true", help="run one hourly step now, print the status, exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    runner = CDPaperRunner(CDPaperConfig.from_dict(json.loads(a.config.read_text())))
    stop = threading.Event()
    if runner.research is not None and not a.once:
        threading.Thread(target=runner.research.run_forever, args=(stop,), daemon=True).start()
    if a.once:
        runner.step()
        print(json.dumps(runner.status(), indent=1, default=str))
        return 0
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    while not stop.is_set():
        nxt = _next_run(datetime.now(UTC), runner.cfg.run_delay_seconds)
        if stop.wait(max(0.0, (nxt - datetime.now(UTC)).total_seconds())):
            break
        for e in runner.step():
            if e["event"] in ("enter", "exit", "entry_rejected", "data_error"):
                log.info("%s %s %s %s", e["sleeve"], e["symbol"], e["event"], e["detail"])
        s = runner.status()
        log.info("equity %.2f USD (%+.2f%%), open: %s", s["equity_usd"], s["return_pct"],
                 {k: v["open_positions"] for k, v in s["sleeves"].items()})
        time.sleep(1)
    runner.save_state()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
