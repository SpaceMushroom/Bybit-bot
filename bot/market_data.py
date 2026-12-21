"""Public 1h candles for the hourly C/D strategies. Read-only market data: no keys, no orders.

Strategy C needs the number of trades per hour, which Bybit's kline API does not return, so candles come from
Binance's public market-data endpoint (``/api/v3/klines``, fields 7 and 8 are quote volume and trade count).
The research that selected C and D used the same Binance data. Binance and Bybit spot prices for these pairs
track each other closely at 1h.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Callable

from .hourly_cd import HISTORY_BARS, Candle

DEFAULT_BASE_URL = "https://data-api.binance.vision"  # public market data only; api.binance.com also works
HOUR_MS = 3_600_000

HttpGet = Callable[[str], bytes]


def _urllib_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "bybit-bot/0.1"})
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed https host from config
        return r.read()


def parse_klines(rows: list[list], now_ms: int) -> tuple[list[Candle], float | None]:
    """Split Binance kline rows into closed candles and the open price of the hour now forming.

    The forming hour's open is the price a signal from the last closed candle is executed at.
    """
    closed: list[Candle] = []
    forming_open: float | None = None
    for r in rows:
        t = int(r[0])
        if t + HOUR_MS > now_ms:  # not closed yet
            forming_open = float(r[1])
            continue
        closed.append(Candle(datetime.fromtimestamp(t / 1000, timezone.utc), float(r[1]), float(r[2]),
                             float(r[3]), float(r[4]), float(r[7]), float(r[8])))
    return closed, forming_open


class BinanceKlines:
    def __init__(self, base_url: str = DEFAULT_BASE_URL, http_get: HttpGet | None = None):
        self.base_url = base_url.rstrip("/")
        self.http_get = http_get or _urllib_get

    def fetch(self, symbol: str, now: datetime, limit: int = HISTORY_BARS) -> tuple[list[Candle], float | None]:
        q = urllib.parse.urlencode({"symbol": symbol, "interval": "1h", "limit": min(limit + 1, 1000)})
        rows = json.loads(self.http_get(f"{self.base_url}/api/v3/klines?{q}"))
        return parse_klines(rows, int(now.timestamp() * 1000))
