import json
import math
import random
import statistics
from datetime import datetime, timedelta, timezone

import pytest

from bot.cd_paper import CDPaperConfig, CDPaperRunner
from bot.hourly_cd import (NAN, Candle, entry_conditions, hold, hold_strategy, rolling_mean, rolling_std,
                           target_series, RULES)
from bot.market_data import BinanceKlines, parse_klines

UTC = timezone.utc
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def walk(n=1200, seed=1, drift=0.0003):
    rnd, px, out = random.Random(seed), 100.0, []
    for i in range(n):
        o = px
        px *= math.exp(drift + rnd.gauss(0, 0.004))
        hi, lo = max(o, px) * (1 + abs(rnd.gauss(0, 0.002))), min(o, px) * (1 - abs(rnd.gauss(0, 0.002)))
        out.append(Candle(T0 + timedelta(hours=i), o, hi, lo, px, 1e6 * (1 + rnd.random()), 1000 + rnd.randint(0, 500)))
    return out


def crash(candles, hours=6, step=0.03):
    """Append a sharp, wide-range drop to the series."""
    out = list(candles)
    for _ in range(hours):
        p = out[-1]
        c = p.c * (1 - step)
        out.append(Candle(p.t + timedelta(hours=1), p.c, p.c * 1.005, c * 0.99, c, 5e6, 5000))
    return out


def quiet(candles, hours):
    out = list(candles)
    for _ in range(hours):
        p = out[-1]
        out.append(Candle(p.t + timedelta(hours=1), p.c, p.c * 1.003, p.c * 0.997, p.c, 1e6, 1000))
    return out


def test_rolling_mean_and_std_match_statistics_with_nans():
    xs = [1.0, 2.0, NAN, 4.0, 5.0, 7.0, NAN, 8.0, 3.0, 2.5] * 30
    m, s = rolling_mean(xs, 7, 4), rolling_std(xs, 7, 4)
    for i in range(len(xs)):
        win = [x for x in xs[max(0, i - 6): i + 1] if x == x]
        if len(win) >= 4:
            assert m[i] == pytest.approx(statistics.mean(win))
            assert s[i] == pytest.approx(statistics.stdev(win))
        else:
            assert m[i] != m[i] and s[i] != s[i]


def test_hold_extends_from_last_signal():
    cond = [False, True, False, False, True, False, False, False, False]
    assert hold(cond, 3) == [0, 1, 1, 1, 1, 1, 1, 0, 0]


def test_rule_d_buys_a_crash_in_an_uptrend_and_holds_72h():
    base = quiet(walk(), 80)
    assert target_series(base, "D")[-1] == 0
    cs = crash(base)
    cond = entry_conditions(cs, RULES["D"])
    assert any(cond[-6:])
    assert target_series(cs, "D")[-1] == 1
    sig = hold_strategy("D")("BTCUSDT", cs, cs[-1].t)
    assert sig is not None and sig.direction == "LONG"
    # quiet hours afterwards: still held until 72h after the last entry signal, then flat
    last = max(i for i, c in enumerate(cond) if c)
    after = quiet(cs, 80)
    t = target_series(after, "D")
    assert t[last + 71] == 1 and t[last + 72] == 0


def test_rule_d_needs_the_trend_filter():
    down = walk(drift=-0.0006)
    assert target_series(crash(down), "D")[-1] == 0


def test_matches_pandas_reference():
    pd = pytest.importorskip("pandas")
    np = pytest.importorskip("numpy")
    cs = crash(walk(3000, seed=7))
    df = pd.DataFrame({"open": [c.o for c in cs], "high": [c.h for c in cs], "low": [c.l for c in cs],
                       "close": [c.c for c in cs], "quote_volume": [c.quote_volume for c in cs],
                       "count": [c.count for c in cs]})

    def z(x, w):
        s = x.rolling(w, min_periods=w).mean()
        return (s - s.rolling(720, min_periods=360).mean()) / s.rolling(720, min_periods=360).std()

    c, h, l = df.close, df.high, df.low
    f = {"ret": np.log(c).diff(), "rng": np.log(((h - l) / c).replace(0, np.nan)),
         "clv": ((c - l) - (h - c)) / (h - l).replace(0, np.nan), "cnt": np.log(df["count"].replace(0, np.nan))}
    f = {k: v.replace([np.inf, -np.inf], np.nan).ffill() for k, v in f.items()}
    trend = c > c.rolling(720).mean()
    ref = {"C": (z(f["clv"], 72) > 1.0) & (z(f["cnt"], 72) > 0) & trend,
           "D": (z(f["ret"], 6) < -2.0) & (z(f["rng"], 24) > 0) & trend}
    for name, cond in ref.items():
        mine = entry_conditions(cs, RULES[name])
        assert mine == list(cond.fillna(False).astype(bool)), name


def test_parse_klines_separates_forming_hour():
    t = int(T0.timestamp() * 1000)
    rows = [[t + i * 3_600_000, "1", "2", "0.5", "1.5", "10", 0, "15", 42] for i in range(3)]
    closed, forming = parse_klines(rows, t + 2 * 3_600_000 + 60_000)
    assert len(closed) == 2 and forming == 1.0
    assert closed[-1].quote_volume == 15.0 and closed[-1].count == 42.0
    seen = []
    k = BinanceKlines("https://example.test", http_get=lambda url: seen.append(url) or json.dumps(rows).encode())
    assert len(k.fetch("BTCUSDT", T0 + timedelta(hours=5))[0]) == 3
    assert "symbol=BTCUSDT" in seen[0] and "interval=1h" in seen[0]


class FakeData:
    def __init__(self, series):
        self.series = series

    def fetch(self, symbol, now):
        hour = now.replace(minute=0, second=0, microsecond=0)
        cs = [c for c in self.series[symbol] if c.t < hour]
        nxt = next((c.o for c in self.series[symbol] if c.t == hour), None)
        return cs, nxt


def runner(tmp_path, **kw):
    cfg = CDPaperConfig(symbols=("BTCUSDT", "ETHUSDT"), state_path=str(tmp_path / "s.json"),
                        journal_path=str(tmp_path / "j.jsonl"), **kw)
    return cfg


def test_runner_enters_and_exits_through_shield(tmp_path):
    cfg = runner(tmp_path)
    r = CDPaperRunner(cfg, data=object())
    at = T0
    ev = r.apply("BTCUSDT", {"C": 0, "D": 1}, 100.0, at)
    assert [e["event"] for e in ev] == ["enter"]
    d = r.sleeves["D"]
    pos = d.executor.positions["BTCUSDT"]
    assert pos.qty * pos.entry == pytest.approx(5_000 / 2)  # D sleeve 50% of 10k, two coins
    assert "BTCUSDT" not in r.sleeves["C"].executor.positions
    assert r.apply("BTCUSDT", {"C": 0, "D": 1}, 101.0, at + timedelta(hours=1)) == []  # still held
    ev = r.apply("BTCUSDT", {"C": 0, "D": 0}, 110.0, at + timedelta(hours=2))
    assert ev[0]["event"] == "exit" and ev[0]["return_pct"] == pytest.approx((0.10 - 2 * 0.0015) * 100)
    assert d.executor.equity_usd == pytest.approx(5_000 + 2_500 * (0.10 - 0.003))
    assert any(x["approved"] for x in d.shield.decisions)
    assert len((tmp_path / "j.jsonl").read_text().splitlines()) == 2


def test_shield_still_blocks_symbols_outside_the_list(tmp_path):
    r = CDPaperRunner(runner(tmp_path), data=object())
    ev = r.apply("DOGEUSDT", {"C": 1}, 0.1, T0)
    assert ev[0]["event"] == "entry_rejected" and "not in allowed symbols" in ev[0]["detail"]


def test_step_uses_closed_candles_and_next_open_then_state_survives_restart(tmp_path):
    cs = crash(walk())
    nxt = Candle(cs[-1].t + timedelta(hours=1), 77.0, 78.0, 76.0, 77.5, 1e6, 1000)
    data = FakeData({"BTCUSDT": cs + [nxt], "ETHUSDT": walk(seed=3)[:len(cs)] + [nxt]})
    cfg = runner(tmp_path)
    r = CDPaperRunner(cfg, data=data)
    ev = r.step(nxt.t + timedelta(seconds=20))
    enters = [e for e in ev if e["event"] == "enter"]
    assert {(e["symbol"], e["sleeve"]) for e in enters} >= {("BTCUSDT", "D")}
    assert r.sleeves["D"].executor.positions["BTCUSDT"].entry == 77.0
    r2 = CDPaperRunner(cfg, data=data)  # restart from the saved state
    assert r2.sleeves["D"].executor.positions["BTCUSDT"].entry == 77.0
    assert r2.status()["sleeves"]["D"]["open_positions"] == ["BTCUSDT"]


def test_step_skips_stale_data(tmp_path):
    cs = walk(900)
    r = CDPaperRunner(runner(tmp_path), data=FakeData({"BTCUSDT": cs, "ETHUSDT": cs}))
    ev = r.step(cs[-1].t + timedelta(hours=5))
    assert {e["event"] for e in ev} == {"stale_data"}


def test_config_validation():
    with pytest.raises(ValueError):
        CDPaperConfig.from_dict({"sleeves": {"A": 1.0}})
    with pytest.raises(ValueError):
        CDPaperConfig.from_dict({"sleeves": {"C": 0.6, "D": 0.6}})
    assert CDPaperConfig.from_dict({"sleeves": {"C": 1.0}, "unknown_key": 1}).sleeves == {"C": 1.0}
