# Wiring the Research Agent into the bot

The module doesn't import anything from the bot. The bot talks to it through four small seams.

## 1. Start it alongside the other agents

```python
import json, threading
from research_agent.config import build_agent

agent, skipped = build_agent(json.load(open("config/research.json")), bus=my_bus_adapter)
stop = threading.Event()
threading.Thread(target=agent.run_forever, args=(stop,), daemon=True).start()
```

`my_bus_adapter` is any object with `publish(topic: str, message: dict)`. The agent publishes to
`research.scout`, `research.strategist`, `research.coordinator` and `research.shield` only. Any
other topic raises `PermissionError`. Each message carries `advisory_only: True`.

## 2. SHIELD: consult before approving a new entry

```python
from research_agent import TradeIntent

hook = agent.shield_hook()

def shield_check(order):                 # inside SHIELD
    r = hook.evaluate(TradeIntent(order.symbol, order.side, reduce_only=order.reduce_only))
    if r.recommend_reject:
        return reject(order, reasons=r.reasons)      # SHIELD decides and logs
    order.qty *= r.size_multiplier                    # never > 1
    ...
```

* Reduce-only and exit orders are never recommended for rejection.
* If the research agent throws or its data is stale, the hook returns `WARN` with
  multiplier 1.0, so trading continues under SHIELD's normal limits. To be more cautious during
  outages, set `risk.research_unavailable_action` to `RESTRICT`.

## 3. STRATEGIST: news-based confirmation

```python
c = agent.confirm_signal("SOL", "LONG")
# {"verdict": "SUPPORTS" | "CONTRADICTS" | "NONE", "weighted_score": ..., "influence_weight": ...}
```

Only VERIFIED events count. Social data never counts. `weighted_score` is scaled by the
`InfluenceController` weight (0 to 1), which drops to 0 when research shows no measurable benefit.

## 4. Feedback for evaluation (spec L)

```python
from research_agent import TradeOutcome

agent.record_trade_outcome(TradeOutcome(
    trade_id, symbol, opened_at, return_pct, mode="paper",          # "backtest_oos" | "paper" | "live"
    research_action=advice.action.value, research_confirmation=c["verdict"]))
agent.update_influence()            # e.g. daily; uses only backtest_oos + paper trades
agent.mark_false_positive(event_id) # operator review
```

`agent.tracker.summary()` reports events detected, verification rate, false-positive rate,
detection latency, measured market reactions, and signal contribution by mode.

The influence weight scales **signals** only. Safety warnings to SHIELD (exchange hacks, macro
windows) are configured separately in `EventRiskConfig`, so turning signals off never removes
protection.

## 5. Dashboard

Embed `dashboard_snapshot(agent)` (JSON) in the existing dashboard's Research section, or mount
`render_html(...)`. `serve(agent)` runs a read-only GET server bound to 127.0.0.1.

## Risk rules (defaults, all configurable)

| Rule | Trigger | Action | Window |
|---|---|---|---|
| exchange_security_incident | Exchange incident, impact ≥ HIGH (also acts on a single reliable report as a precaution; never on rumours) | Block new entries, all symbols | 6 h |
| critical_security_incident | Hack/exploit affecting the asset, ≥ HIGH | Block new entries for that asset | 4 h |
| delisting | Delisting, ≥ MEDIUM | Block new entries for that asset | 7 d |
| stablecoin_stress | Stablecoin event, ≥ HIGH | Restrict size ×0.5, all symbols | 12 h |
| very_high_negative_event | Any negative VERY_HIGH event | Block new entries, all symbols | 2 h |
| high_regulatory_event | Regulatory/ETF negative, ≥ HIGH | Restrict size ×0.5 for the asset | 2 h |
| macro window | Calendar event ≥ HIGH | Block new entries | 15 min before to 30 min after |
| token unlock | Unlock within 7 days | Warn | |
| abnormal volatility | ≥ 5% 24h move on an asset with fresh news | Warn | |

Only VERIFIED events block or restrict. A rule with `allow_on_unverified=True` may also act on PARTIALLY_VERIFIED events (one reliable origin). UNVERIFIED and CONFLICTING events only warn.
Events marked LIKELY_FALSE or EXPIRED are ignored.
