# Backtest: bot pipeline with and without the Research Agent

Run: `python -m backtest.research_filter_backtest --data <dir with Binance USDT-M 5m kline zips>`

**Data:** Binance USDT-M perpetual futures 5m candles (data.binance.vision), BTCUSDT, ETHUSDT, SOLUSDT,
2024-01-01 to 2026-11-30, resampled to 15m (102,240 bars each). api.bybit.com is not reachable from the
test environment; Binance perps track Bybit perps closely at this resolution.
**Events:** 23 FOMC statements, 34 CPI and 34 jobs reports (official Fed and BLS schedules, ET converted to UTC).
**Path:** every signal goes through the real STRATEGIST → SHIELD → PaperExecutor code in `bot/`. With research on,
SHIELD consults the Research Agent's `EventRiskAdvisor` (macro window rule) at the simulated time.
**Strategies:** three placeholders (EMA 20/50 cross, 24h breakout, RSI 14 reversion) on 15m bars, 12h max hold,
2% stop, 0.075% cost per side. They are not a real strategy and lose money on their own.
News, on-chain and social rules could not be replayed (no historical archive available).

## Do releases move the market? Yes, strongly.

Range of the 15m bar containing the release vs the median range of the same 15m slot on other days:

| Asset | FOMC | CPI | NFP |
|---|---|---|---|
| BTCUSDT | 2.67× (83% ≥2×) | 3.39× (88% ≥2×) | 3.05× (74% ≥2×) |
| ETHUSDT | 3.9× (87% ≥2×) | 4.17× (85% ≥2×) | 3.33× (82% ≥2×) |
| SOLUSDT | 3.76× (74% ≥2×) | 3.56× (91% ≥2×) | 3.04× (76% ≥2×) |

## Does blocking entries around them help? Not measurably.

### 2024-2025

Without research: 6552 trades, mean -0.167% per trade, win rate 40.3%, stop-outs 2487.

| Window | Trades with research | Mean trade | Trades research blocks | Their mean | Their stop-out rate | Others' mean | Others' stop-out rate | t (others − blocked) | Runs better / worse (of 9) |
|---|---|---|---|---|---|---|---|---|---|
| Default (15 min before, 30 min after) | 6508 | -0.171% | 67 | +0.397% | 49% | -0.173% | 38% | -1.57 | 4 / 5 |
| Wide (60 min before, 120 min after) | 6412 | -0.169% | 176 | -0.093% | 54% | -0.169% | 38% | -0.37 | 5 / 4 |

### 2026 (out-of-sample)

Without research: 2803 trades, mean -0.150% per trade, win rate 41.6%, stop-outs 765.

| Window | Trades with research | Mean trade | Trades research blocks | Their mean | Their stop-out rate | Others' mean | Others' stop-out rate | t (others − blocked) | Runs better / worse (of 9) |
|---|---|---|---|---|---|---|---|---|---|
| Default (15 min before, 30 min after) | 2791 | -0.153% | 28 | -0.217% | 18% | -0.150% | 27% | 0.28 | 5 / 3 |
| Wide (60 min before, 120 min after) | 2751 | -0.148% | 67 | -0.131% | 18% | -0.151% | 28% | -0.11 | 5 / 4 |

"Trades research blocks" are trades from the run without research that SHIELD would have rejected.
The module's own rule (spec L) on 2026 out-of-sample trades: influence weight 0.5 → 0.25 (default window), 0.5 → 0.25 (wide window): "no measurable benefit".

## Reading

* The filter changes very few trades (about 1% with the default window), so its effect on returns is
  within noise. Results flip between periods, strategies and assets.
* In 2024-2025 the blocked trades had a clearly higher stop-out rate (they are riskier), but not a lower mean return.
  In 2026 that pattern did not repeat.
* Keep the macro window as a **safety** rule (it is cheap and limits exposure to 3-4× normal volatility), but do not
  expect it to add return. The real test is the bot's own strategy in paper mode, where `Coordinator` already
  feeds every closed trade back to `research_agent` for evaluation.
