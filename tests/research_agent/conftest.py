from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from research_agent.models import RawItem, SourceType

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def load_fixture(name: str) -> Any:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text


class FakeHttp:
    """Offline HTTP client: maps URL substrings to payloads or exceptions."""

    def __init__(self, routes: dict[str, Any] | None = None):
        self.routes = routes or {}
        self.calls: list[tuple[str, dict | None, dict | None]] = []

    def _resolve(self, url, params, headers):
        self.calls.append((url, params, headers))
        for k, v in self.routes.items():
            if k in url:
                if isinstance(v, Exception):
                    raise v
                return v
        raise AssertionError(f"unexpected URL {url}")

    def get_json(self, url, params=None, headers=None):
        return self._resolve(url, params, headers)

    def get_text(self, url, params=None, headers=None):
        return self._resolve(url, params, headers)


def item(title: str, url: str, *, source="CoinDesk", stype=SourceType.MAJOR_NEWS, minutes_ago: float = 10,
         body: str = "", provider="test", assets=None, original_url=None, now: datetime = NOW, **kw) -> RawItem:
    return RawItem(provider=provider, source_name=source, source_type=stype, url=url, title=title, body=body,
                   published_at=now - timedelta(minutes=minutes_ago), assets_hint=assets or [],
                   original_url=original_url, **kw)


@pytest.fixture
def now() -> datetime:
    return NOW
