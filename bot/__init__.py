"""Bybit-bot agent layer: SCOUT, STRATEGIST, COORDINATOR, SHIELD and the paper executor.

The AI Research Agent (``research_agent`` package) plugs in as an advisory source only:

* it publishes to ``research.*`` topics on the shared :class:`~bot.bus.MessageBus`;
* SCOUT, STRATEGIST and COORDINATOR read those topics as context;
* SHIELD consults it through ``ShieldResearchHook`` before approving new entries;
* only COORDINATOR, after SHIELD approves, can reach the executor.

Nothing here talks to a live exchange. ``PaperExecutor`` is the only executor in this package.
"""

from .bus import MessageBus
from .coordinator import Coordinator
from .execution import PaperExecutor
from .models import Fill, OrderRequest, ShieldDecision, Signal
from .scout import Scout
from .shield import Shield, ShieldLimits
from .strategist import Strategist, StrategistConfig

__all__ = [
    "Coordinator", "Fill", "MessageBus", "OrderRequest", "PaperExecutor", "Scout", "Shield", "ShieldDecision",
    "ShieldLimits", "Signal", "Strategist", "StrategistConfig",
]
