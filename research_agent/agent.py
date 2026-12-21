"""The Research Agent orchestrator.

One ``run_cycle`` = collect -> sanitize -> validate timestamps -> score
reliability -> classify -> deduplicate -> verify -> analyze impact -> expire
-> publish structured intelligence -> log.

The agent holds no trading client and cannot place orders (see ``safety``).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .classify import Classification, Classifier, RuleBasedClassifier
from .dedup import ClusterItem, Cluster, Deduplicator, canonical_url, is_denial
from .evaluation import InfluenceController, PerformanceTracker, TradeOutcome
from .impact import MarketImpactAnalyzer
from .integration import (
    TOPIC_COORDINATOR, TOPIC_SCOUT, TOPIC_SHIELD, TOPIC_STRATEGIST, BriefBuilder, InMemoryBus, IntelligenceBus,
    TopicGuardBus, confirm_signal,
)
from .logbook import ResearchLog
from .models import (
    ImpactLevel, InformationType, RawItem, ResearchEvent, VerificationStatus, make_event_id, utcnow,
)
from .onchain import EconomicCalendar, OnChainAnalyzer, WhaleAlert
from .providers.base import HealthState, ResilientProvider
from .providers.market import FearGreedReading, MarketSnapshot
from .reliability import ReliabilityScorer
from .risk import EventRiskAdvisor, EventRiskConfig, RiskAdvice, ShieldResearchHook
from .safety import assert_no_trading_capability
from .sanitize import safe_url, sanitize
from .social import SocialAnalyzer, SocialReport
from .verification import TimestampValidator, Verifier

_VER_CONF_FACTOR = {
    VerificationStatus.VERIFIED: 1.0, VerificationStatus.PARTIALLY_VERIFIED: 0.85,
    VerificationStatus.UNVERIFIED: 0.6, VerificationStatus.CONFLICTING: 0.5,
    VerificationStatus.LIKELY_FALSE: 0.1, VerificationStatus.EXPIRED: 0.0,
}


def _wrap(p: Any) -> ResilientProvider:
    return p if isinstance(p, ResilientProvider) else ResilientProvider(p)


@dataclass
class AgentSettings:
    tracked_assets: list[str] = field(default_factory=lambda: ["BTC", "ETH", "SOL", "XRP", "DOGE"])
    lookback: timedelta = timedelta(hours=6)
    cycle_interval: timedelta = timedelta(minutes=2)
    archive_limit: int = 2000
    macro_horizon: timedelta = timedelta(days=14)


@dataclass
class CycleResult:
    started_at: datetime
    items_received: int
    items_rejected: int
    new_events: int
    updated_events: int
    expired_events: int
    provider_failures: list[str]
    duration_ms: float


class ResearchAgent:
    def __init__(
        self,
        news_providers: list[Any],
        *,
        calendar_providers: list[Any] = (),
        onchain_providers: list[Any] = (),
        social_providers: list[Any] = (),
        market_provider: Any | None = None,
        sentiment_index_provider: Any | None = None,
        bus: IntelligenceBus | None = None,
        settings: AgentSettings | None = None,
        risk_config: EventRiskConfig | None = None,
        classifier: Classifier | None = None,
        scorer: ReliabilityScorer | None = None,
        impact: MarketImpactAnalyzer | None = None,
        log: ResearchLog | None = None,
        influence: InfluenceController | None = None,
        clock: Any = utcnow,
    ):
        self.clock = clock
        self.news = [_wrap(p) for p in news_providers]
        self.calendars = [_wrap(p) for p in calendar_providers]
        self.onchain_providers = [_wrap(p) for p in onchain_providers]
        self.social_providers = [_wrap(p) for p in social_providers]
        self.market = _wrap(market_provider) if market_provider else None
        self.sentiment_index = _wrap(sentiment_index_provider) if sentiment_index_provider else None
        self.raw_bus = bus or InMemoryBus()
        self.bus = TopicGuardBus(self.raw_bus)
        self.settings = settings or AgentSettings()
        self.classifier = classifier or RuleBasedClassifier()
        self.scorer = scorer or ReliabilityScorer()
        self.dedup = Deduplicator()
        self.verifier = Verifier()
        self.ts_validator = TimestampValidator()
        self.impact = impact or MarketImpactAnalyzer()
        self.risk = EventRiskAdvisor(risk_config or EventRiskConfig())
        self.social = SocialAnalyzer()
        self.onchain = OnChainAnalyzer()
        self.calendar = EconomicCalendar()
        self.tracker = PerformanceTracker()
        self.influence = influence or InfluenceController()
        self.log = log or ResearchLog()
        self.briefs = BriefBuilder()

        self.events: dict[str, ResearchEvent] = {}
        self.archive: list[ResearchEvent] = []
        self._classifications: dict[tuple[str, str], Classification] = {}
        self._item_flags: dict[tuple[str, str], list[str]] = {}
        self._item_providers: dict[tuple[str, str], str] = {}
        self._item_extra: dict[tuple[str, str], dict[str, Any]] = {}
        self.whale_alerts: list[WhaleAlert] = []
        self.social_report: SocialReport | None = None
        self.social_history: list[dict[str, Any]] = []
        self.fear_greed: list[FearGreedReading] = []
        self.market_snapshots: dict[str, MarketSnapshot] = {}
        self.last_cycle: CycleResult | None = None
        self.last_research_update: datetime | None = None
        self.running = False
        self._lock = threading.RLock()

        # Structural guarantee: none of the agent's dependencies can trade.
        assert_no_trading_capability(self.news, self.calendars, self.onchain_providers, self.social_providers,
                                     self.market, self.sentiment_index, self.raw_bus, self.classifier)
        self.log.log("agent_started", providers=[p.info.name for p in self.all_providers()])

    # ------------------------------------------------------------------ helpers

    def all_providers(self) -> list[ResilientProvider]:
        ps = [*self.news, *self.calendars, *self.onchain_providers, *self.social_providers]
        return ps + [p for p in (self.market, self.sentiment_index) if p]

    def provider_health(self) -> list[dict[str, Any]]:
        out = []
        for p in self.all_providers():
            d = p.health.to_dict()
            d.update({"kind": p.info.kind.value, "official": p.info.official, "attribution": p.info.attribution})
            out.append(d)
        return out

    # ---------------------------------------------------------------- the cycle

    def run_cycle(self, now: datetime | None = None) -> CycleResult:
        with self._lock:
            return self._run_cycle(now or self.clock())

    def _run_cycle(self, now: datetime) -> CycleResult:
        t0 = time.perf_counter()
        received = rejected = 0
        touched: set[str] = set()
        new_ids: set[str] = set()
        failures: list[str] = []
        since = now - self.settings.lookback

        any_news_ok = False
        for p in self.news:
            items = p.fetch(since=since, now=now)
            if p.health.last_success == now:
                any_news_ok = True
            elif p.health.state != HealthState.DISABLED:
                failures.append(p.info.name)
                self.log.log("provider_failure", at=now, provider=p.info.name, error=p.health.last_error,
                             state=p.health.state)
            for item in items:
                received += 1
                res = self._ingest(item, now)
                if res is None:
                    rejected += 1
                    continue
                eid, is_new = res
                touched.add(eid)
                if is_new:
                    new_ids.add(eid)
        if any_news_ok:
            self.last_research_update = now

        if self.market:
            snaps = self.market.call(lambda: self.market.provider.snapshots(self.settings.tracked_assets), {}, now)
            if snaps:
                self.market_snapshots.update(snaps)
            elif self.market.health.last_error_at == now:
                failures.append(self.market.info.name)

        for eid in touched:
            self._rebuild_event(eid, now)

        expired = self._expire(now)
        self._collect_macro(now, failures)
        self._collect_onchain(now, failures)
        self._collect_social(now, failures)
        if self.sentiment_index:
            r = self.sentiment_index.call(lambda: self.sentiment_index.provider.readings(), [], now)
            if r:
                self.fear_greed = r

        for s in self.impact.measure_matured(now):
            self.tracker.record_reaction(s)

        for eid in touched:
            if eid in self.events:
                self.tracker.record_event(self.events[eid])
                self.log.log("event", at=now, new=eid in new_ids, event=self.events[eid].to_dict())

        self._publish(now)
        result = CycleResult(now, received, rejected, len(new_ids), len(touched - new_ids), expired, failures,
                             round((time.perf_counter() - t0) * 1000, 2))
        self.last_cycle = result
        self.log.log("cycle", at=now, **{k: v for k, v in result.__dict__.items() if k != "started_at"})
        return result

    def _ingest(self, item: RawItem, now: datetime) -> tuple[str, bool] | None:
        title, body = sanitize(item.title, item.body)
        url = safe_url(item.url)
        if not url:
            # Never fabricate a source: items without a verifiable URL are dropped.
            self.log.log("item_rejected", at=now, provider=item.provider, reason="missing_or_unsafe_source_url",
                         title=title.text[:200])
            return None
        if not title.text:
            self.log.log("item_rejected", at=now, provider=item.provider, reason="empty_title", url=url)
            return None
        ts = self.ts_validator.validate(item.published_at, now)
        if ts.reject:
            self.log.log("item_rejected", at=now, provider=item.provider, reason=",".join(ts.flags), url=url)
            return None
        flags = title.flags + ts.flags
        reliability = self.scorer.score(item.source_name, item.source_type, url, flags)
        cls = self.classifier.classify(item, title.text, body.text, reliability)
        ci = ClusterItem(
            provider=item.provider, source_name=item.source_name, source_type=item.source_type, url=url,
            original_url=safe_url(item.original_url) or None, title=title.text, body=body.text,
            published_at=ts.published_at, reliability=reliability, assets=cls.assets,
            sentiment_score=cls.sentiment_score, denial=is_denial(title.text),
        )
        cluster, is_new = self.dedup.add(ci, cls.category.value, make_event_id(canonical_url(url), title.text))
        key = (cluster.event_id, canonical_url(url))
        self._classifications.setdefault(key, cls)
        self._item_flags.setdefault(key, flags)
        self._item_providers.setdefault(key, item.provider)
        self._item_extra.setdefault(key, item.extra)
        return cluster.event_id, is_new

    def _rebuild_event(self, eid: str, now: datetime) -> None:
        cluster: Cluster | None = self.dedup.clusters.get(eid)
        if cluster is None:
            return
        original = cluster.original()
        supporting = [i for i in cluster.items if not i.denial] or cluster.items
        best = max(supporting, key=lambda i: (i.source_type.is_primary, i.reliability))
        cls = self._classifications.get((eid, canonical_url(best.url))) or self._classifications[(eid, canonical_url(original.url))]
        ver = self.verifier.verify(cluster)

        info_type = cls.information_type
        if any(i.source_type.is_primary for i in supporting):
            info_type = InformationType.CONFIRMED
        elif ver.status == VerificationStatus.VERIFIED and info_type == InformationType.SPECULATION:
            info_type = InformationType.REPORTED

        flags: list[str] = []
        providers: list[str] = []
        extra: dict[str, Any] = {}
        for i in cluster.items:
            k = (eid, canonical_url(i.url))
            flags += [f for f in self._item_flags.get(k, []) if f not in flags]
            p = self._item_providers.get(k)
            if p and p not in providers:
                providers.append(p)
            extra.update({kk: vv for kk, vv in (self._item_extra.get(k) or {}).items() if kk == "starts_at"})
        if ver.status == VerificationStatus.CONFLICTING:
            flags.append("conflicting_sources")
        assets = sorted(cluster.assets)
        prev = self.events.get(eid)
        ev = ResearchEvent(
            event_id=eid,
            assets=assets,
            category=cls.category,
            source_url=best.url,
            source_name=best.source_name,
            source_type=best.source_type,
            source_reliability=best.reliability,
            published_at=original.published_at,
            detected_at=prev.detected_at if prev else now,
            title=best.title,
            description=(best.body or original.body)[:600],
            sentiment=cls.sentiment,
            impact=cls.impact if ver.status != VerificationStatus.LIKELY_FALSE else ImpactLevel.LOW,
            impact_confidence=round(cls.impact_confidence * _VER_CONF_FACTOR[ver.status], 3),
            relevance_duration=cls.relevance_duration,
            verification=ver.status,
            information_type=info_type,
            corroborating_urls=sorted({i.url for i in cluster.items} - {best.url}),
            independent_origins=ver.independent_origins,
            original_url=original.original_url or original.url,
            flags=flags + [f"verification: {r}" for r in ver.reasons],
            providers=providers,
        )
        ev.impact_analysis = {**self.impact.analyze(ev, self.market_snapshots), **extra}
        if prev is None:
            self.impact.track(ev)
        if prev is not None and prev.verification != ev.verification:
            self.log.log("verification_changed", at=now, event_id=eid, old=prev.verification.value, new=ev.verification.value)
            if ev.verification == VerificationStatus.LIKELY_FALSE:
                for i in cluster.items:
                    if not i.denial:
                        self.scorer.record_outcome(i.source_name, confirmed=False)
            elif ev.verification == VerificationStatus.VERIFIED:
                for i in cluster.items:
                    if not i.denial:
                        self.scorer.record_outcome(i.source_name, confirmed=True)
        self.events[eid] = ev

    def _expire(self, now: datetime) -> int:
        n = 0
        for eid, ev in list(self.events.items()):
            if ev.is_expired(now):
                ev.verification = VerificationStatus.EXPIRED
                self.archive.append(ev)
                del self.events[eid]
                self.dedup.remove(eid)
                for k in [k for k in self._classifications if k[0] == eid]:
                    self._classifications.pop(k, None)
                    self._item_flags.pop(k, None)
                    self._item_providers.pop(k, None)
                    self._item_extra.pop(k, None)
                self.log.log("event_expired", at=now, event_id=eid)
                n += 1
        del self.archive[:-self.settings.archive_limit]
        return n

    def _collect_macro(self, now: datetime, failures: list[str]) -> None:
        for p in self.calendars:
            evs = p.call(lambda p=p: p.provider.events(now - timedelta(days=1), now + self.settings.macro_horizon), None, now)
            if evs is None:
                failures.append(p.info.name)
                continue
            self.calendar.update(evs)
        self.calendar.prune(now)

    def _collect_onchain(self, now: datetime, failures: list[str]) -> None:
        obs = []
        for p in self.onchain_providers:
            r = p.call(lambda p=p: p.provider.observations(now - self.settings.lookback), None, now)
            if r is None:
                failures.append(p.info.name)
                continue
            obs.extend(r)
        if self.onchain_providers:
            self.whale_alerts = self.onchain.assess_all(obs, now)
            for a in self.whale_alerts:
                self.log.log("whale_alert", at=now, alert=a.to_dict())

    def _collect_social(self, now: datetime, failures: list[str]) -> None:
        posts = []
        for p in self.social_providers:
            r = p.call(lambda p=p: p.provider.posts(now - self.settings.lookback), None, now)
            if r is None:
                failures.append(p.info.name)
                continue
            posts.extend(r)
        if self.social_providers:
            self.social_report = self.social.analyze(posts, now)
            self.social_history.append({
                "at": now.isoformat(),
                "assets": {a: s.avg_sentiment for a, s in self.social_report.assets.items()},
            })
            del self.social_history[:-288]

    # ----------------------------------------------------------- outputs (H)

    def active_events(self) -> list[ResearchEvent]:
        return list(self.events.values())

    def abnormal_volatility(self) -> list[dict[str, Any]]:
        out, seen = [], set()
        for ev in self.events.values():
            for a in ev.impact_analysis.get("abnormal_volatility", []):
                if a["asset"] not in seen:
                    seen.add(a["asset"])
                    out.append({**a, "event_id": ev.event_id, "source_url": ev.source_url})
        return out

    def social_summary(self) -> dict[str, Any]:
        if not self.social_report:
            return {"available": False}
        return {
            "available": True, "can_trigger_trade": False, "total_posts": self.social_report.total_posts,
            "flagged_posts": len(self.social_report.flagged_posts),
            "assets": {a: s.__dict__ for a, s in self.social_report.assets.items()},
        }

    def _publish(self, now: datetime) -> None:
        events = self.active_events()
        macro_all = list(self.calendar.events.values())
        abnormal = self.abnormal_volatility()
        unsafe = []
        if self.last_research_update is None or now - self.last_research_update > self.risk.config.max_research_staleness:
            unsafe.append("research data stale or unavailable")
        for ev in events:
            if ev.category.value == "EXCHANGE_INCIDENT" and ev.impact.at_least(ImpactLevel.HIGH):
                unsafe.append(f"exchange incident: {ev.title[:120]} ({ev.verification.value})")
        macro_active = []
        if self.risk.config.macro:
            m = self.risk.config.macro
            macro_active = self.calendar.active_windows(now, m.window_before, m.window_after, m.min_impact)
        self.bus.publish(TOPIC_SCOUT, self.briefs.scout(now, events, macro_all, abnormal))
        self.bus.publish(TOPIC_STRATEGIST, self.briefs.strategist(now, events, self.influence.weight))
        self.bus.publish(TOPIC_COORDINATOR, self.briefs.coordinator(
            now, events, self.provider_health(), self.social_summary(), self.whale_alerts, self.tracker.summary()))
        self.bus.publish(TOPIC_SHIELD, self.briefs.shield(now, events, macro_active, unsafe))

    def risk_advice(self, symbol: str, now: datetime | None = None) -> RiskAdvice:
        now = now or self.clock()
        with self._lock:
            return self.risk.assess(
                symbol, now, self.active_events(), list(self.calendar.events.values()), self.whale_alerts,
                [a["asset"] for a in self.abnormal_volatility()], self.last_research_update)

    def shield_hook(self) -> ShieldResearchHook:
        return ShieldResearchHook(lambda symbol: self.risk_advice(symbol))

    def confirm_signal(self, asset: str, direction: str) -> dict[str, Any]:
        with self._lock:
            return confirm_signal(self.active_events(), asset, direction, self.influence.weight)

    # ------------------------------------------------------- evaluation (L)

    def record_trade_outcome(self, outcome: TradeOutcome) -> None:
        self.tracker.record_trade(outcome)
        self.log.log("trade_outcome", outcome=outcome.__dict__)

    def mark_false_positive(self, event_id: str, note: str = "") -> None:
        self.tracker.mark_false_positive(event_id)
        ev = self.events.get(event_id)
        if ev:
            self.scorer.record_outcome(ev.source_name, confirmed=False)
        self.log.log("false_positive", event_id=event_id, note=note)

    def update_influence(self, now: datetime | None = None) -> float:
        now = now or self.clock()
        w = self.influence.update(self.tracker, now)
        self.log.log("influence_update", at=now, **self.influence.history[-1])
        return w

    # ------------------------------------------------------------ status (K)

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or self.clock()
        health = self.provider_health()
        news_ok = sum(1 for p in self.news if p.health.state == HealthState.HEALTHY)
        if not self.last_cycle:
            state = "STARTING"
        elif news_ok == 0:
            state = "DEGRADED_NO_NEWS"
        elif any(h["state"] in ("DOWN", "DEGRADED") for h in health):
            state = "DEGRADED"
        else:
            state = "OK"
        return {
            "state": state, "running": self.running,
            "last_cycle": self.last_cycle.__dict__ if self.last_cycle else None,
            "last_research_update": self.last_research_update.isoformat() if self.last_research_update else None,
            "active_events": len(self.events), "influence_weight": self.influence.weight,
            "providers": health, "can_trade": False,
        }

    # ------------------------------------------------------- continuous mode

    def run_forever(self, stop: threading.Event) -> None:
        self.running = True
        try:
            while not stop.is_set():
                try:
                    self.run_cycle()
                except Exception as e:  # noqa: BLE001 - keep the agent alive; failure is logged
                    self.log.log("cycle_error", error=f"{type(e).__name__}: {e}")
                stop.wait(self.settings.cycle_interval.total_seconds())
        finally:
            self.running = False
