"""Structured outputs for SCOUT, STRATEGIST, COORDINATOR and SHIELD (spec H).

All messages are advisory (``advisory_only: True``). The Research Agent
publishes intelligence through an ``IntelligenceBus``; it has no channel that
reaches an order router.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from .models import EconomicEvent, EventCategory, ImpactLevel, ResearchEvent, Sentiment, VerificationStatus
from .onchain import WhaleAlert

TOPIC_SCOUT = "research.scout"
TOPIC_STRATEGIST = "research.strategist"
TOPIC_COORDINATOR = "research.coordinator"
TOPIC_SHIELD = "research.shield"
ALLOWED_TOPICS = {TOPIC_SCOUT, TOPIC_STRATEGIST, TOPIC_COORDINATOR, TOPIC_SHIELD}


class IntelligenceBus(Protocol):
    def publish(self, topic: str, message: dict[str, Any]) -> None: ...


@dataclass
class InMemoryBus:
    messages: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))

    def publish(self, topic: str, message: dict[str, Any]) -> None:
        self.messages[topic].append(message)

    def latest(self, topic: str) -> dict[str, Any] | None:
        return self.messages[topic][-1] if self.messages.get(topic) else None


class TopicGuardBus:
    """Wraps a bus and only permits research topics (no order/execution topics)."""

    def __init__(self, inner: IntelligenceBus):
        self._inner = inner

    def publish(self, topic: str, message: dict[str, Any]) -> None:
        if topic not in ALLOWED_TOPICS:
            raise PermissionError(f"Research Agent may not publish to topic {topic!r}")
        self._inner.publish(topic, {**message, "advisory_only": True, "producer": "research_agent"})


def event_priority(ev: ResearchEvent, now: datetime) -> float:
    """Higher = more important. Combines impact, confidence, verification and freshness."""
    ver = {VerificationStatus.VERIFIED: 1.0, VerificationStatus.PARTIALLY_VERIFIED: 0.7,
           VerificationStatus.CONFLICTING: 0.6, VerificationStatus.UNVERIFIED: 0.4}.get(ev.verification, 0.0)
    age_h = max(0.0, (now - (ev.published_at or ev.detected_at)).total_seconds() / 3600)
    total_h = max(ev.relevance_duration.total_seconds() / 3600, 0.1)
    fresh = max(0.0, 1 - age_h / total_h)
    return round((ev.impact.rank + 1) * (0.5 + ev.impact_confidence) * ver * (0.3 + 0.7 * fresh), 4)


def _ev_summary(ev: ResearchEvent, now: datetime) -> dict[str, Any]:
    return {
        "event_id": ev.event_id, "title": ev.title, "assets": ev.assets, "category": ev.category.value,
        "impact": ev.impact.value, "impact_confidence": ev.impact_confidence, "sentiment": ev.sentiment.value,
        "verification": ev.verification.value, "information_type": ev.information_type.value,
        "source_url": ev.source_url, "source_name": ev.source_name, "source_reliability": ev.source_reliability,
        "published_at": ev.published_at.isoformat() if ev.published_at else None,
        "detected_at": ev.detected_at.isoformat(), "expires_at": ev.expires_at.isoformat(),
        "priority": event_priority(ev, now),
    }


@dataclass
class BriefBuilder:
    upcoming_horizon: timedelta = timedelta(hours=48)

    def scout(self, now: datetime, events: list[ResearchEvent], macro: list[EconomicEvent],
              abnormal: list[dict[str, Any]]) -> dict[str, Any]:
        regime = [
            {"event_id": e.event_id, "regime": e.impact_analysis.get("possible_regime_change"), "title": e.title,
             "verification": e.verification.value, "source_url": e.source_url}
            for e in events if e.impact_analysis.get("possible_regime_change")
        ]
        upcoming = [m.to_dict() for m in macro if now <= m.scheduled_at <= now + self.upcoming_horizon]
        upcoming += [
            {"name": e.title, "scheduled_at": e.impact_analysis.get("starts_at"), "source_url": e.source_url,
             "expected_impact": e.impact.value}
            for e in events if e.category in (EventCategory.NETWORK_UPGRADE, EventCategory.LISTING,
                                              EventCategory.DELISTING) and e.impact_analysis.get("starts_at")
        ]
        return {"type": "SCOUT_BRIEF", "generated_at": now.isoformat(), "market_regime_warnings": regime,
                "volatility_alerts": abnormal, "upcoming_events": upcoming}

    def strategist(self, now: datetime, events: list[ResearchEvent], influence_weight: float) -> dict[str, Any]:
        per_asset: dict[str, dict[str, list]] = defaultdict(lambda: {"supporting_context": [], "negative_warnings": [], "fundamental_context": []})
        for e in events:
            if e.verification in (VerificationStatus.LIKELY_FALSE, VerificationStatus.EXPIRED):
                continue
            s = _ev_summary(e, now)
            for a in e.assets or ["MARKET"]:
                if e.sentiment == Sentiment.NEGATIVE and e.impact.at_least(ImpactLevel.MEDIUM):
                    per_asset[a]["negative_warnings"].append(s)
                elif e.sentiment == Sentiment.POSITIVE and e.is_confirmed:
                    per_asset[a]["supporting_context"].append(s)
                else:
                    per_asset[a]["fundamental_context"].append(s)
        return {"type": "STRATEGIST_BRIEF", "generated_at": now.isoformat(), "influence_weight": influence_weight,
                "assets": dict(per_asset),
                "note": "Context only. Unverified items must not be treated as confirmed. Social data never triggers trades."}

    def coordinator(self, now: datetime, events: list[ResearchEvent], provider_health: list[dict[str, Any]],
                    social_summary: dict[str, Any], whale: list[WhaleAlert], metrics: dict[str, Any]) -> dict[str, Any]:
        ranked = sorted(events, key=lambda e: -event_priority(e, now))
        conflicts = [
            {**_ev_summary(e, now), "reason": "sources disagree"}
            for e in events if e.verification == VerificationStatus.CONFLICTING
        ]
        return {
            "type": "COORDINATOR_REPORT", "generated_at": now.isoformat(),
            "top_events": [_ev_summary(e, now) for e in ranked[:20]],
            "conflicting_information": conflicts,
            "likely_false": [_ev_summary(e, now) for e in events if e.verification == VerificationStatus.LIKELY_FALSE],
            "whale_alerts": [w.to_dict() for w in whale[:20]],
            "social": social_summary,
            "provider_health": provider_health,
            "metrics": metrics,
        }

    def shield(self, now: datetime, events: list[ResearchEvent], macro_active: list[EconomicEvent],
               unsafe: list[str]) -> dict[str, Any]:
        hi = [_ev_summary(e, now) for e in events
              if e.impact.at_least(ImpactLevel.HIGH) and e.verification not in (VerificationStatus.LIKELY_FALSE, VerificationStatus.EXPIRED)]
        return {"type": "SHIELD_WARNING", "generated_at": now.isoformat(), "high_impact_events": hi,
                "active_macro_windows": [m.to_dict() for m in macro_active], "unsafe_conditions": unsafe,
                "note": "Advisory. SHIELD decides; research can only recommend more conservative behaviour."}


def confirm_signal(events: list[ResearchEvent], asset: str, direction: str, influence_weight: float) -> dict[str, Any]:
    """News-based signal confirmation for STRATEGIST.

    ``direction`` is "LONG" or "SHORT". Only VERIFIED events count towards
    confirmation; unverified ones are listed separately as context.
    """
    want = Sentiment.POSITIVE if direction.upper() == "LONG" else Sentiment.NEGATIVE
    against = Sentiment.NEGATIVE if want == Sentiment.POSITIVE else Sentiment.POSITIVE
    rel = [e for e in events if asset in e.assets and e.verification not in (VerificationStatus.LIKELY_FALSE, VerificationStatus.EXPIRED)]
    sup = [e for e in rel if e.is_confirmed and e.sentiment == want and e.category != EventCategory.SOCIAL]
    con = [e for e in rel if e.is_confirmed and e.sentiment == against]
    unverified = [e for e in rel if not e.is_confirmed]
    score = sum(e.impact.rank * e.impact_confidence for e in sup) - sum(e.impact.rank * e.impact_confidence for e in con)
    verdict = "SUPPORTS" if score > 0 else "CONTRADICTS" if score < 0 else "NONE"
    return {"asset": asset, "direction": direction.upper(), "verdict": verdict,
            "raw_score": round(score, 3), "weighted_score": round(score * influence_weight, 3),
            "influence_weight": influence_weight,
            "supporting": [e.event_id for e in sup], "contradicting": [e.event_id for e in con],
            "unverified_context": [e.event_id for e in unverified], "advisory_only": True}
