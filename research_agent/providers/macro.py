"""Macroeconomic calendar providers (spec B).

Official schedules (FOMC meeting calendar, BLS CPI/NFP release schedule, ECB
monetary-policy meetings) are published once a year by the institutions
themselves. ``JsonCalendarProvider`` loads an operator-maintained calendar
built from those official schedules. Announcements themselves (statements,
releases) arrive through ``RssFeedProvider`` pointed at official feeds such as
the Federal Reserve press-release RSS.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from ..models import EconomicEvent, ImpactLevel, ProviderKind, make_event_id
from .base import ProviderError, ProviderInfo
from .news import parse_iso


class CalendarProvider(Protocol):
    info: ProviderInfo

    def events(self, start: datetime, end: datetime) -> list[EconomicEvent]: ...


def parse_calendar(rows: Any) -> list[EconomicEvent]:
    if not isinstance(rows, list):
        raise ProviderError("calendar must be a JSON list")
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        at = parse_iso(r.get("scheduled_at"))
        if at is None or not r.get("name") or not r.get("source_url"):
            continue  # every calendar entry must cite its official source
        try:
            impact = ImpactLevel(str(r.get("expected_impact", "UNKNOWN")).upper())
        except ValueError:
            impact = ImpactLevel.UNKNOWN
        out.append(EconomicEvent(
            event_id=r.get("event_id") or make_event_id("macro", r["name"], at.isoformat()),
            name=str(r["name"]), country=str(r.get("country", "US")), scheduled_at=at, expected_impact=impact,
            source_url=str(r["source_url"]), source_name=str(r.get("source_name", "")),
            category=str(r.get("category", "MACRO")), published_at=parse_iso(r.get("published_at")),
            actual=r.get("actual"), forecast=r.get("forecast"), previous=r.get("previous"),
        ))
    return out


@dataclass
class JsonCalendarProvider:
    path: Path
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="macro_calendar_file", kind=ProviderKind.MACRO, official=True, free_tier="local file",
        notes="Built from official schedules (federalreserve.gov FOMC calendar, bls.gov release calendar, ecb.europa.eu).",
    ))

    def events(self, start: datetime, end: datetime) -> list[EconomicEvent]:
        try:
            rows = json.loads(Path(self.path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ProviderError(f"cannot read calendar {self.path}: {e}") from e
        return [e for e in parse_calendar(rows) if start <= e.scheduled_at <= end]


@dataclass
class StaticCalendarProvider:
    rows: list[dict[str, Any]]
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(name="macro_calendar_static", kind=ProviderKind.MACRO))

    def events(self, start: datetime, end: datetime) -> list[EconomicEvent]:
        return [e for e in parse_calendar(self.rows) if start <= e.scheduled_at <= end]
