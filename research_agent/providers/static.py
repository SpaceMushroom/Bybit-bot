"""In-memory providers for tests, historical replays and paper trading."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ..models import ProviderKind, RawItem
from .base import ProviderError, ProviderInfo


@dataclass
class StaticNewsProvider:
    name: str
    items: list[RawItem] = field(default_factory=list)
    kind: ProviderKind = ProviderKind.NEWS
    fail: bool = False
    info: ProviderInfo = field(init=False)

    def __post_init__(self) -> None:
        self.info = ProviderInfo(name=self.name, kind=self.kind)

    def fetch(self, since: datetime | None = None) -> list[RawItem]:
        if self.fail:
            raise ProviderError(f"{self.name} unavailable")
        return [i for i in self.items if since is None or i.published_at is None or i.published_at >= since]
