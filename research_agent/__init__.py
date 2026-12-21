"""AI Research Agent - crypto market intelligence (advisory only).

Collects, verifies, classifies and analyses information that may influence
short-term crypto prices, and provides structured intelligence to SCOUT,
STRATEGIST, COORDINATOR and SHIELD. It never places orders, never touches
withdrawal permissions, never modifies risk limits and never overrides SHIELD.
"""

from .agent import AgentSettings, CycleResult, ResearchAgent
from .evaluation import InfluenceController, PerformanceTracker, TradeOutcome
from .models import (
    EconomicEvent, EventCategory, ImpactLevel, InformationType, OnChainObservation, RawItem, ResearchEvent, Sentiment,
    SocialPost, SourceType, VerificationStatus,
)
from .risk import EventRiskConfig, RiskAction, RiskAdvice, RiskRule, ShieldResearchHook, TradeIntent

__all__ = [
    "AgentSettings", "CycleResult", "EconomicEvent", "EventCategory", "EventRiskConfig", "ImpactLevel",
    "InfluenceController", "InformationType", "OnChainObservation", "PerformanceTracker", "RawItem", "ResearchAgent",
    "ResearchEvent", "RiskAction", "RiskAdvice", "RiskRule", "Sentiment", "ShieldResearchHook", "SocialPost",
    "SourceType", "TradeIntent", "TradeOutcome", "VerificationStatus",
]
