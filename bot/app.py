"""Wire all agents together. Paper mode only: this package contains no live order client."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from research_agent.config import build_agent

from .bus import MessageBus
from .coordinator import Coordinator
from .execution import PaperExecutor
from .scout import Scout
from .shield import Shield, ShieldLimits
from .strategist import Strategist, StrategistConfig
from .strategies import ema_cross


@dataclass
class Bot:
    bus: MessageBus
    research: Any | None
    scout: Scout
    strategist: Strategist
    shield: Shield
    executor: PaperExecutor
    coordinator: Coordinator


def build_bot(cfg: dict[str, Any], research: Any | None = None, bus: MessageBus | None = None, strategy=None,
              http=None, env=None) -> Bot:
    """Build the bot.

    If ``cfg["research"]`` is set (and ``research`` is not given), a Research Agent is created from it on the
    shared bus. A ``research`` agent built elsewhere must have been created with the same ``bus``.
    ``cfg["research_enabled"] = False`` runs the bot without research (SHIELD's own limits still apply).
    """
    bus = bus or MessageBus()
    if research is None and cfg.get("research_enabled", True) and cfg.get("research"):
        research, _skipped = build_agent(cfg["research"], http=http, env=env, bus=bus)
    sh = cfg.get("shield", {})
    limits = ShieldLimits(
        max_position_usd=sh.get("max_position_usd", 1_000.0), max_open_positions=sh.get("max_open_positions", 3),
        max_daily_loss_pct=sh.get("max_daily_loss_pct", 3.0), allowed_symbols=tuple(sh.get("allowed_symbols", ())))
    scout = Scout(bus)
    strategist = Strategist(strategy or ema_cross(), bus, research, StrategistConfig(**cfg.get("strategist", {})))
    shield = Shield(limits, bus, research.shield_hook() if research is not None else None)
    ex = cfg.get("paper", {})
    executor = PaperExecutor(ex.get("equity_usd", 10_000.0), ex.get("fee_rate", 0.00055), ex.get("slippage", 0.0002))
    coord = Coordinator(bus, scout, strategist, shield, executor, research, mode="paper",
                        risk_per_trade_usd=cfg.get("risk_per_trade_usd", 1_000.0))
    return Bot(bus, research, scout, strategist, shield, executor, coord)
