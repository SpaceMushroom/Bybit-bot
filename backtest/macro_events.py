"""Historical US macro release times used by the backtest (official schedules).

FOMC statements 14:00 ET: https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
CPI 08:30 ET:             https://www.bls.gov/schedule/news_release/cpi.htm (incl. 2025 shutdown changes)
Employment Situation 08:30 ET: https://www.bls.gov/schedule/2025/home.htm, https://www.bls.gov/schedule/2026/home.htm
(October 2025 release cancelled; September 2025 data released 2025-11-20, November 2025 data 2025-12-16.)
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from research_agent.models import EconomicEvent, ImpactLevel

NY = ZoneInfo("America/New_York")

FOMC = {
    2024: ["01-31", "03-20", "05-01", "06-12", "07-31", "09-18", "11-07", "12-18"],
    2025: ["01-29", "03-19", "05-07", "06-18", "07-30", "09-17", "10-29", "12-10"],
    2026: ["01-28", "03-18", "04-29", "06-17", "07-29", "09-16", "10-28"],
}
CPI = {
    2024: ["01-11", "02-13", "03-12", "04-10", "05-15", "06-12", "07-11", "08-14", "09-11", "10-10", "11-13", "12-11"],
    2025: ["01-15", "02-12", "03-12", "04-10", "05-13", "06-11", "07-15", "08-12", "09-11", "10-24", "12-18"],
    2026: ["01-13", "02-13", "03-11", "04-10", "05-12", "06-10", "07-14", "08-12", "09-11", "10-14", "11-10"],
}
NFP = {
    2024: ["01-05", "02-02", "03-08", "04-05", "05-03", "06-07", "07-05", "08-02", "09-06", "10-04", "11-01", "12-06"],
    2025: ["01-10", "02-07", "03-07", "04-04", "05-02", "06-06", "07-03", "08-01", "09-05", "11-20", "12-16"],
    2026: ["01-09", "02-11", "03-06", "04-03", "05-08", "06-05", "07-02", "08-07", "09-04", "10-02", "11-06", "12-04"],
}
_SPEC = [
    ("FOMC", FOMC, "14:00", ImpactLevel.VERY_HIGH, "FOMC statement", "Federal Reserve",
     "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"),
    ("CPI", CPI, "08:30", ImpactLevel.HIGH, "US CPI", "BLS", "https://www.bls.gov/schedule/news_release/cpi.htm"),
    ("NFP", NFP, "08:30", ImpactLevel.HIGH, "US Employment Situation", "BLS",
     "https://www.bls.gov/schedule/news_release/empsit.htm"),
]


def us_macro_events(until: datetime | None = None) -> list[EconomicEvent]:
    out = []
    for kind, table, hhmm, impact, name, src, url in _SPEC:
        for year, days in table.items():
            for d in days:
                t = datetime.fromisoformat(f"{year}-{d}T{hhmm}").replace(tzinfo=NY).astimezone(timezone.utc)
                if until is None or t <= until:
                    out.append(EconomicEvent(f"{kind.lower()}{year}{d}", name, "US", t, impact, url, src, kind))
    return sorted(out, key=lambda e: e.scheduled_at)
