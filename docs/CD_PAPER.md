# Strategies C and D: hourly paper trading

Paper mode only. Nothing here can place a real order: fills are simulated by `PaperExecutor`.

## Rules (1h candles, UTC, long-only spot, no leverage)

| | Entry (all at the same hour) | Trend filter | Hold |
|---|---|---|---|
| **C** | `z72(clv) > 1` and `z72(cnt) > 0` (closes near the high, more trades than usual) | close > 720h SMA | 24h |
| **D** | `z6(ret) < −2` and `z24(rng) > 0` (sharp drop with a wide range) | close > 720h SMA | 72h |

`z_w(x)` is the w-hour mean of x, standardised by its own 720h rolling mean and standard deviation. The hold
restarts at every hour where the entry rule holds again. There is no stop and no profit target.
`bot/hourly_cd.py` reproduces the research's pandas code exactly (tested bar by bar, 0 mismatches on 20,000
hours of BTC, SOL and UNI, and in `tests/bot/test_hourly_cd.py`).

## How the runner trades

* Two sleeves, C and D, 50 % of the capital each (`sleeves` in the config). Each sleeve is a full bot stack:
  STRATEGIST → SHIELD → COORDINATOR → PaperExecutor.
* Every coin gets an equal slice of its sleeve's equity, fixed when the position opens.
* 20 s after every UTC hour: fetch closed 1h candles, compute both rules at the last closed candle, enter or
  exit at the open of the new hour. SHIELD's limits (allowed symbols, max positions, max size, daily loss)
  still apply. The Research Agent is off by default so that paper results are comparable with the backtest;
  set `research_enabled: true` and a `research` section to put its advice in front of entries.
* State (equity, open positions, closed trades) is saved to `cd_paper_state.json` every hour, so a restart
  continues the same paper account. Every entry and exit goes to `cd_paper_journal.jsonl`.

### Data source

Rule C needs the number of trades per hour. Bybit's kline API does not return it, so candles come from
Binance's public market data endpoint (`https://data-api.binance.vision/api/v3/klines`), the same data the
research used. No account or key is needed. Prices on Binance and Bybit spot track each other closely at 1h.

## Run

```bash
python -m bot.cd_paper --config config/cd_paper.example.json --once   # one step now, print status
python -m bot.cd_paper --config config/cd_paper.example.json          # run hourly until Ctrl+C
```

## Replay on history (same code path)

```bash
python -m backtest.cd_replay --data DIR --start 2021-01-01   # DIR: Binance spot 1h zips (data.binance.vision)
```

Result on the 20 default coins, 2021-01-01 to 2026-12-20, cost 0.15 % per side, 50/50 C+D:

| | Sharpe | Annual return | Max drawdown |
|---|---|---|---|
| C+D | 1.67 | 29.2 % | 15.2 % |
| C sleeve | 1.40 | 24.4 % | 18.6 % |
| D sleeve | 1.58 | 33.3 % | 19.8 % |
| 2022 | −0.70 | −9.1 % | 13.7 % |
| 2025 | 0.47 | 2.8 % | 4.6 % |
| 2026 (to 20 Dec) | 0.80 | 4.7 % | 4.6 % |

Most of these coins were in the set the rules were selected on, so the full-period numbers are optimistic.
2025–2026 is the honest guide: a Sharpe around 0.5–1. An independent check on unseen coins found the same
pattern (C held up best in 2025–26; D weakened).

## What to watch during paper trading (1–3 months)

* Compare the paper return with a replay over the same weeks: a large gap means the live data or timing differs.
* Expect long flat periods: the trend filter keeps the account in cash while the market is below its 30-day average.
* Do not move to real money unless the paper Sharpe over at least two months is clearly positive.
