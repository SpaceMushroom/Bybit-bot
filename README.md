# Bybit-bot

Multi-agent Bybit trading bot: SCOUT, STRATEGIST, COORDINATOR, SHIELD, and an advisory AI Research Agent.
**Paper mode only in this repository: there is no live order client and no API keys are used.**

```
research_agent ──(research.* topics, advisory only)──► MessageBus ──► SCOUT / STRATEGIST / COORDINATOR / SHIELD
STRATEGIST signal ─► COORDINATOR ─► SHIELD (own limits, then research hook) ─► PaperExecutor
closed trades ─► research_agent.record_trade_outcome (performance evaluation, spec L)
```

| Package | What it does |
|---|---|
| `research_agent/` | AI Research Agent (spec 14): news, macro, on-chain, social; verification, classification, risk advice. Cannot trade. See `docs/RESEARCH_AGENT.md`, `docs/INTEGRATION.md`, `docs/PROVIDERS.md`. |
| `bot/scout.py` | SCOUT: regime warnings, volatility alerts and upcoming events from `research.scout`. |
| `bot/strategist.py` | STRATEGIST: wraps any strategy function; verified news can lower confidence or drop a contradicted signal, never create one. |
| `bot/shield.py` | SHIELD: frozen risk limits first, then the research hook (can only reject new entries or shrink size; never blocks exits). |
| `bot/coordinator.py` | COORDINATOR: signal → SHIELD → executor; consolidated research report; feeds outcomes back to research. |
| `bot/execution.py` | Paper executor (simulated fills, fees, slippage). |
| `bot/dashboard.py` | Dashboard with a dedicated Research section, read-only server on 127.0.0.1. |
| `bot/hourly_cd.py`, `bot/cd_paper.py` | Strategies C and D (1h, long-only) and their hourly paper-trading runner. See `docs/CD_PAPER.md`. |
| `backtest/` | Historical test of the pipeline with and without research. Results: `docs/BACKTEST_RESULTS.md`. |

If research providers fail, the hook returns WARN with multiplier 1.0 and trading continues under SHIELD's own limits
(set `risk.research_unavailable_action` to `RESTRICT` to be more cautious).

```bash
pip install -e .[test]
pytest                                                   # 126 tests, offline
python -m bot --config config/bot.example.json --once    # one research cycle, print bot + research status
python -m bot --config config/bot.example.json           # research loop + dashboard on http://127.0.0.1:8788/
python -m backtest.research_filter_backtest --data DIR   # DIR: Binance USDT-M 5m kline zips
python -m bot.cd_paper --config config/cd_paper.example.json   # hourly C+D paper trading (Ctrl+C to stop)
python -m backtest.cd_replay --data DIR                  # DIR: Binance spot 1h kline zips
```

`bot/strategies.py` holds only an example EMA strategy. Plug the real strategy into `build_bot(cfg, strategy=...)`.
