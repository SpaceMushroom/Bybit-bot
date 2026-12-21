"""Cross-source verification, timestamp validation and false-information checks (spec F)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .dedup import Cluster
from .models import VerificationStatus


@dataclass
class TimestampCheck:
    published_at: datetime
    flags: list[str] = field(default_factory=list)
    reject: bool = False


@dataclass
class TimestampValidator:
    max_future_skew: timedelta = timedelta(minutes=5)
    max_age: timedelta = timedelta(days=7)

    def validate(self, published_at: datetime | None, detected_at: datetime) -> TimestampCheck:
        if published_at is None:
            return TimestampCheck(detected_at, ["missing_publication_time"])
        if published_at - detected_at > self.max_future_skew:
            # A publication time in the future is invalid; fall back to detection time.
            return TimestampCheck(detected_at, ["future_publication_time"])
        if detected_at - published_at > self.max_age:
            return TimestampCheck(published_at, ["stale_content"], reject=True)
        return TimestampCheck(published_at)


@dataclass
class VerificationResult:
    status: VerificationStatus
    independent_origins: int
    reasons: list[str] = field(default_factory=list)


@dataclass
class Verifier:
    reliable_threshold: float = 0.7

    def verify(self, cluster: Cluster) -> VerificationResult:
        items = cluster.items
        supporting = [i for i in items if not i.denial]
        denials = [i for i in items if i.denial]
        reasons: list[str] = []

        primary_denial = [d for d in denials if d.source_type.is_primary]
        primary_support = [s for s in supporting if s.source_type.is_primary]
        origins = cluster.independent_origins(min_reliability=self.reliable_threshold)

        if primary_denial and not primary_support:
            reasons.append(f"denied by primary source {primary_denial[0].source_name}")
            return VerificationResult(VerificationStatus.LIKELY_FALSE, origins, reasons)
        if primary_denial and primary_support:
            reasons.append("primary sources contradict each other")
            return VerificationResult(VerificationStatus.CONFLICTING, origins, reasons)

        reliable_denials = [d for d in denials if d.reliability >= self.reliable_threshold]
        if reliable_denials and supporting:
            reasons.append(f"disputed by {reliable_denials[0].source_name}")
            return VerificationResult(VerificationStatus.CONFLICTING, origins, reasons)

        reliable_support = [s for s in supporting if s.reliability >= self.reliable_threshold]
        pos = [s for s in reliable_support if s.sentiment_score > 0.34]
        neg = [s for s in reliable_support if s.sentiment_score < -0.34]
        if pos and neg:
            reasons.append("reliable sources report opposite sentiment")
            return VerificationResult(VerificationStatus.CONFLICTING, origins, reasons)

        if primary_support:
            reasons.append(f"published by primary source {primary_support[0].source_name}")
            return VerificationResult(VerificationStatus.VERIFIED, max(origins, 1), reasons)
        if origins >= 2:
            reasons.append(f"{origins} independent reliable origins")
            return VerificationResult(VerificationStatus.VERIFIED, origins, reasons)
        if origins == 1:
            reasons.append("single reliable origin; awaiting independent confirmation")
            return VerificationResult(VerificationStatus.PARTIALLY_VERIFIED, origins, reasons)
        reasons.append("no reliable origin")
        return VerificationResult(VerificationStatus.UNVERIFIED, origins, reasons)
