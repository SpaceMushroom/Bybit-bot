"""Modular provider interfaces (spec J) with failure handling (spec M).

Every data provider implements ``Provider``. Providers never receive exchange
credentials or trading clients: they only *read* public/third-party data.
HTTP is injected via ``HttpClient`` so providers can be tested offline and so
no paid API access is assumed.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Protocol, TypeVar, runtime_checkable

T = TypeVar("T")

from ..models import ProviderKind, RawItem, utcnow


class ProviderError(Exception):
    """Raised by a provider when it cannot return data."""


class RateLimitExceeded(ProviderError):
    pass


@dataclass(frozen=True)
class ProviderInfo:
    """Static metadata about a provider, used for evaluation and the dashboard.

    The ``terms_*`` fields are informational and must be re-checked by the
    operator before enabling a provider: pricing, terms and geographic
    restrictions change. See docs/PROVIDERS.md.
    """

    name: str
    kind: ProviderKind
    official: bool = False
    requires_api_key: bool = False
    free_tier: str = "unknown"
    rate_limit_per_minute: int | None = None
    monthly_quota: int | None = None
    terms_url: str = ""
    attribution: str = ""
    notes: str = ""


@runtime_checkable
class Provider(Protocol):
    info: ProviderInfo

    def fetch(self, since: datetime | None = None) -> list[RawItem]:
        """Return items published since ``since`` (best effort). Raise ProviderError on failure."""
        ...


class HttpClient(Protocol):
    def get_json(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any: ...

    def get_text(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> str: ...


class UrllibHttpClient:
    """Minimal stdlib HTTP client (GET only - providers never write anything)."""

    def __init__(self, timeout: float = 10.0, user_agent: str = "research-agent/0.1"):
        self.timeout = timeout
        self.user_agent = user_agent

    def _get(self, url: str, params: dict[str, Any] | None, headers: dict[str, str] | None) -> bytes:
        if params:
            from urllib.parse import urlencode

            url = f"{url}{'&' if '?' in url else '?'}{urlencode({k: v for k, v in params.items() if v is not None})}"
        req = urllib.request.Request(url, headers={"User-Agent": self.user_agent, **(headers or {})}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - http(s) only, read-only
                return resp.read(5_000_000)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimitExceeded(f"HTTP 429 from {url}") from e
            raise ProviderError(f"HTTP {e.code} from {url}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ProviderError(f"network error for {url}: {e}") from e

    def get_json(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:
        raw = self._get(url, params, headers)
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as e:
            raise ProviderError(f"invalid JSON from {url}") from e

    def get_text(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> str:
        return self._get(url, params, headers).decode("utf-8", errors="replace")


# --- Resilience -------------------------------------------------------------


@dataclass
class TokenBucket:
    """Client-side rate limiter so we never exceed a provider's published limit."""

    rate_per_minute: float
    capacity: float | None = None
    clock: Any = time.monotonic
    _tokens: float = field(init=False)
    _last: float = field(init=False)

    def __post_init__(self) -> None:
        self.capacity = self.capacity or max(1.0, self.rate_per_minute)
        self._tokens = self.capacity
        self._last = self.clock()

    def try_acquire(self) -> bool:
        now = self.clock()
        self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate_per_minute / 60.0)
        self._last = now
        if self._tokens >= 1:
            self._tokens -= 1
            return True
        return False


class HealthState(str):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    DOWN = "DOWN"
    DISABLED = "DISABLED"


@dataclass
class ProviderHealth:
    name: str
    state: str = HealthState.HEALTHY
    consecutive_failures: int = 0
    total_calls: int = 0
    total_failures: int = 0
    last_success: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    open_until: datetime | None = None
    last_latency_ms: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "consecutive_failures": self.consecutive_failures,
            "total_calls": self.total_calls,
            "total_failures": self.total_failures,
            "last_success": self.last_success.isoformat() if self.last_success else None,
            "last_error": self.last_error,
            "last_error_at": self.last_error_at.isoformat() if self.last_error_at else None,
            "open_until": self.open_until.isoformat() if self.open_until else None,
            "last_latency_ms": self.last_latency_ms,
        }


@dataclass
class ResilientProvider:
    """Wraps a provider with rate limiting, a circuit breaker and error isolation.

    A failing provider never raises out of ``fetch``; it returns ``[]`` and its
    health is reported, so the rest of the system keeps operating (graceful
    degradation).
    """

    provider: Any  # any object exposing ``info: ProviderInfo``
    failure_threshold: int = 3
    base_cooldown: timedelta = timedelta(minutes=1)
    max_cooldown: timedelta = timedelta(minutes=30)
    rate_limiter: TokenBucket | None = None
    enabled: bool = True
    health: ProviderHealth = field(init=False)

    def __post_init__(self) -> None:
        self.health = ProviderHealth(self.provider.info.name)
        if self.rate_limiter is None and self.provider.info.rate_limit_per_minute:
            self.rate_limiter = TokenBucket(self.provider.info.rate_limit_per_minute)
        if not self.enabled:
            self.health.state = HealthState.DISABLED

    @property
    def info(self) -> ProviderInfo:
        return self.provider.info

    def fetch(self, since: datetime | None = None, now: datetime | None = None) -> list[RawItem]:
        return list(self.call(lambda: self.provider.fetch(since), [], now) or [])

    def call(self, fn: Callable[[], T], default: T, now: datetime | None = None) -> T:
        """Run ``fn`` against the provider with rate limiting, circuit breaking and error isolation."""
        now = now or utcnow()
        if not self.enabled:
            self.health.state = HealthState.DISABLED
            return default
        if self.health.open_until and now < self.health.open_until:
            return default  # circuit open - skip until cooldown passes
        if self.rate_limiter and not self.rate_limiter.try_acquire():
            self._failure(now, "client-side rate limit reached; skipping cycle", count=False)
            return default
        self.health.total_calls += 1
        t0 = time.perf_counter()
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001 - isolate any provider bug
            self._failure(now, f"{type(e).__name__}: {e}")
            return default
        self.health.last_latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        self.health.consecutive_failures = 0
        self.health.open_until = None
        self.health.last_success = now
        self.health.state = HealthState.HEALTHY
        return result

    def _failure(self, now: datetime, msg: str, count: bool = True) -> None:
        self.health.last_error = msg[:500]
        self.health.last_error_at = now
        if not count:
            self.health.state = HealthState.DEGRADED
            return
        self.health.total_failures += 1
        self.health.consecutive_failures += 1
        if self.health.consecutive_failures >= self.failure_threshold:
            n = self.health.consecutive_failures - self.failure_threshold
            cooldown = min(self.base_cooldown * (2**n), self.max_cooldown)
            self.health.open_until = now + cooldown
            self.health.state = HealthState.DOWN
        else:
            self.health.state = HealthState.DEGRADED
