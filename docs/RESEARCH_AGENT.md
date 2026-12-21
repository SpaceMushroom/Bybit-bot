# AI Research Agent (crypto market intelligence)

A standalone Python module (spec section 14) that collects, verifies, classifies and analyses
crypto-related information and hands structured, **advisory-only** intelligence to SCOUT,
STRATEGIST, COORDINATOR and SHIELD.

It cannot trade. It holds no exchange trading client, refuses any dependency that exposes
order, withdrawal or risk-limit methods, publishes only to `research.*` topics, and its risk advice
can only make trading more conservative. SHIELD makes every final decision.

No third-party dependencies (Python 3.10+ standard library). Tests use `pytest`.

```bash
pip install -e .[test]
pytest tests/research_agent              # 98 tests, fully offline
python -m research_agent --demo demo.html   # offline demo dashboard with sample data
python -m research_agent --config config/research.example.json --once
python -m research_agent --config config/research.example.json   # continuous + dashboard on 127.0.0.1:8787
```

## Pipeline (one cycle)

```
providers ─► sanitize (untrusted) ─► timestamp check ─► reliability score ─► classify
         ─► deduplicate / cluster ─► cross-source verify ─► impact analysis ─► expire
         ─► publish SCOUT / STRATEGIST / COORDINATOR / SHIELD briefs ─► research log
```

## Module map

| Spec | Module |
|---|---|
| A. News monitoring | `providers/news.py` (Bybit official announcements, any RSS/Atom feed, CryptoPanic) |
| B. Macro monitoring + calendar | `providers/macro.py`, `onchain.EconomicCalendar`, `config/macro_calendar.json` (official 2027 FOMC dates) |
| C. On-chain / whales | `providers/onchain.py`, `onchain.py` (facts kept apart from assumed purpose; never a trade direction) |
| D. Social sentiment | `providers/social.py`, `social.py` (spam, bots, duplicates, coordinated promotion, volume spikes) |
| E. Event classification | `models.ResearchEvent`, `classify.py` (deterministic rules; pluggable `Classifier` protocol) |
| F. Dedup and verification | `dedup.py`, `verification.py`, `reliability.py`, `sanitize.py` |
| G. Market impact | `impact.py` (pairs, volatility, liquidity, regime, measured historical reactions) |
| H. Trading integration | `integration.py`, `ResearchAgent.confirm_signal`, `ResearchAgent.shield_hook` |
| I. News-based risk protection | `risk.py` (configurable rules and time windows; `ShieldResearchHook`) |
| J. Data providers | `providers/base.py` (interfaces, rate limiting, circuit breaker), see `docs/PROVIDERS.md` |
| K. Dashboard | `dashboard.py` (`dashboard_snapshot()` JSON, `render_html()`, read-only server) |
| L. Performance evaluation | `evaluation.py` (`PerformanceTracker`, `InfluenceController`) |
| M. Safety and reliability | `safety.py`, `logbook.py`, `ResilientProvider` |

## Acceptance criteria → tests

| # | Criterion | Tests |
|---|---|---|
| 1 | Collects from multiple configured providers | `test_agent.py::test_ac1_*`, `test_dashboard_config.py::test_build_agent_*` |
| 2 | Verifies and deduplicates | `test_dedup_verification.py`, `test_agent.py::test_ac2_*`, `test_dedup_across_cycles_*` |
| 3 | Consistent classification | `test_classify.py::test_classification_is_deterministic`, `test_ac3_ac5_*` |
| 4 | Structured info to other agents | `test_agent.py::test_ac4_*`, `test_signal_confirmation_*`, `test_shield_hook_*` |
| 5 | Source URLs and timestamps | `test_ac3_ac5_*`, `test_never_fabricates_sources_*` |
| 6 | Dashboard | `test_dashboard_config.py` |
| 7 | Provider outages | `test_agent.py::test_ac7_*`, `test_all_providers_down_*`, `test_providers.py::test_resilient_*` |
| 8 | Cannot execute trades | `test_safety.py` |
| 9 | Contribution evaluated independently | `test_evaluation_impact.py` |

See `docs/INTEGRATION.md` for wiring into the bot and `docs/PROVIDERS.md` for the provider evaluation.
