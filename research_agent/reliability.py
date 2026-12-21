"""Source reliability scoring (spec F).

Base score comes from the source type (primary/official sources score highest).
A per-source track record adjusts it over time: sources whose reports are later
confirmed gain reliability, sources whose reports turn out false lose it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlparse

from .models import SourceType

BASE_RELIABILITY: dict[SourceType, float] = {
    SourceType.OFFICIAL_GOVERNMENT: 0.97,
    SourceType.OFFICIAL_EXCHANGE: 0.95,
    SourceType.OFFICIAL_PROJECT: 0.9,
    SourceType.DATA_PROVIDER: 0.8,
    SourceType.MAJOR_NEWS: 0.75,
    SourceType.NEWS_AGGREGATOR: 0.55,
    SourceType.SOCIAL: 0.25,
    SourceType.UNKNOWN: 0.2,
}


def domain_of(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return ""
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


@dataclass
class _Record:
    confirmed: int = 0
    false: int = 0


@dataclass
class ReliabilityScorer:
    """Scores sources in [0, 1]. Domain overrides can pin known domains."""

    domain_overrides: dict[str, float] = field(default_factory=dict)
    # Weight of track record vs. base score (Bayesian-style prior strength).
    prior_strength: float = 10.0
    _history: dict[str, _Record] = field(default_factory=dict)

    def base(self, source_type: SourceType, url: str = "") -> float:
        d = domain_of(url)
        for dom, score in self.domain_overrides.items():
            if d == dom or d.endswith("." + dom):
                return score
        return BASE_RELIABILITY.get(source_type, 0.2)

    def score(self, source_name: str, source_type: SourceType, url: str = "", flags: list[str] | None = None) -> float:
        base = self.base(source_type, url)
        rec = self._history.get(source_name)
        if rec and (rec.confirmed + rec.false):
            n = rec.confirmed + rec.false
            # Posterior mean with base as prior.
            base = (base * self.prior_strength + rec.confirmed) / (self.prior_strength + n)
        if flags and "possible_prompt_injection" in flags:
            base *= 0.5
        return round(max(0.0, min(1.0, base)), 3)

    def record_outcome(self, source_name: str, confirmed: bool) -> None:
        rec = self._history.setdefault(source_name, _Record())
        if confirmed:
            rec.confirmed += 1
        else:
            rec.false += 1

    def track_record(self, source_name: str) -> tuple[int, int]:
        rec = self._history.get(source_name, _Record())
        return rec.confirmed, rec.false
