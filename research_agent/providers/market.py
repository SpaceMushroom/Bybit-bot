"""Market-data and sentiment-index providers (CoinGecko, CoinMarketCap, Alternative.me, Bybit klines).

These feed the market impact analysis (spec G) and sentiment trend (spec K).
They return structured readings, not RawItems.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from ..models import ProviderKind
from .base import HttpClient, ProviderError, ProviderInfo
from .news import from_ms


@dataclass
class MarketSnapshot:
    symbol: str
    price: float
    change_24h_pct: float | None
    volume_24h: float | None
    as_of: datetime
    source: str


@dataclass
class Candle:
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


class MarketDataProvider(Protocol):
    info: ProviderInfo

    def snapshots(self, symbols: list[str]) -> dict[str, MarketSnapshot]: ...


class CandleProvider(Protocol):
    def candles(self, symbol: str, start: datetime, end: datetime, interval_minutes: int = 60) -> list[Candle]: ...


DEFAULT_COINGECKO_IDS = {
    "BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana", "XRP": "ripple", "BNB": "binancecoin",
    "DOGE": "dogecoin", "ADA": "cardano", "AVAX": "avalanche-2", "LINK": "chainlink", "DOT": "polkadot",
    "TRX": "tron", "TON": "the-open-network", "SUI": "sui", "ARB": "arbitrum", "OP": "optimism",
    "USDT": "tether", "USDC": "usd-coin",
}


@dataclass
class CoinGeckoProvider:
    http: HttpClient
    api_key: str = ""  # Demo key (free, attribution required) or Pro key
    pro: bool = False
    ids: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_COINGECKO_IDS))
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="coingecko", kind=ProviderKind.MARKET_DATA, requires_api_key=True,
        free_tier="Demo: 10k calls/month, 100/min, no commercial licence, attribution required",
        rate_limit_per_minute=30, monthly_quota=10_000,
        terms_url="https://www.coingecko.com/en/api/pricing",
        attribution="Data provided by CoinGecko",
    ))

    def snapshots(self, symbols: list[str]) -> dict[str, MarketSnapshot]:
        wanted = {self.ids[s]: s for s in symbols if s in self.ids}
        if not wanted:
            return {}
        base = "https://pro-api.coingecko.com/api/v3" if self.pro else "https://api.coingecko.com/api/v3"
        headers = {("x-cg-pro-api-key" if self.pro else "x-cg-demo-api-key"): self.api_key} if self.api_key else {}
        data = self.http.get_json(f"{base}/simple/price", params={
            "ids": ",".join(wanted), "vs_currencies": "usd", "include_24hr_change": "true",
            "include_24hr_vol": "true", "include_last_updated_at": "true"}, headers=headers)
        return parse_coingecko_simple_price(data, wanted)


def parse_coingecko_simple_price(data: Any, id_to_symbol: dict[str, str]) -> dict[str, MarketSnapshot]:
    if not isinstance(data, dict):
        raise ProviderError("unexpected CoinGecko payload")
    out: dict[str, MarketSnapshot] = {}
    for cid, row in data.items():
        sym = id_to_symbol.get(cid)
        if not sym or not isinstance(row, dict) or "usd" not in row:
            continue
        ts = row.get("last_updated_at")
        out[sym] = MarketSnapshot(
            symbol=sym, price=float(row["usd"]), change_24h_pct=row.get("usd_24h_change"),
            volume_24h=row.get("usd_24h_vol"),
            as_of=datetime.fromtimestamp(int(ts), tz=timezone.utc) if ts else datetime.now(timezone.utc),
            source="coingecko")
    return out


@dataclass
class CoinMarketCapProvider:
    http: HttpClient
    api_key: str
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="coinmarketcap", kind=ProviderKind.MARKET_DATA, requires_api_key=True,
        free_tier="Basic: 15k credits/month, 50/min (commercial use allowed per CMC pricing page)",
        rate_limit_per_minute=30, monthly_quota=15_000,
        terms_url="https://coinmarketcap.com/api/pricing",
    ))

    def snapshots(self, symbols: list[str]) -> dict[str, MarketSnapshot]:
        if not self.api_key:
            raise ProviderError("CoinMarketCap API key not configured")
        data = self.http.get_json("https://pro-api.coinmarketcap.com/v2/cryptocurrency/quotes/latest",
                                  params={"symbol": ",".join(symbols)}, headers={"X-CMC_PRO_API_KEY": self.api_key})
        return parse_cmc_quotes(data)


def parse_cmc_quotes(data: Any) -> dict[str, MarketSnapshot]:
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        raise ProviderError("unexpected CoinMarketCap payload")
    out: dict[str, MarketSnapshot] = {}
    for sym, rows in data["data"].items():
        row = rows[0] if isinstance(rows, list) and rows else rows
        if not isinstance(row, dict):
            continue
        q = (row.get("quote") or {}).get("USD") or {}
        if "price" not in q:
            continue
        out[sym.upper()] = MarketSnapshot(
            symbol=sym.upper(), price=float(q["price"]), change_24h_pct=q.get("percent_change_24h"),
            volume_24h=q.get("volume_24h"), as_of=datetime.now(timezone.utc), source="coinmarketcap")
    return out


@dataclass
class FearGreedReading:
    value: int
    classification: str
    as_of: datetime
    source_url: str = "https://alternative.me/crypto/fear-and-greed-index/"


@dataclass
class AlternativeMeFearGreedProvider:
    http: HttpClient
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="alternative_me_fng", kind=ProviderKind.SENTIMENT_INDEX, requires_api_key=False,
        free_tier="free, attribution required (verify terms)", rate_limit_per_minute=2,
        terms_url="https://alternative.me/crypto/fear-and-greed-index/",
        attribution="Source: Alternative.me Crypto Fear & Greed Index",
    ))

    def readings(self, limit: int = 7) -> list[FearGreedReading]:
        data = self.http.get_json("https://api.alternative.me/fng/", params={"limit": limit})
        return parse_fear_greed(data)


def parse_fear_greed(data: Any) -> list[FearGreedReading]:
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ProviderError("unexpected Alternative.me payload")
    out = []
    for row in data["data"]:
        try:
            out.append(FearGreedReading(int(row["value"]), str(row.get("value_classification", "")),
                                        datetime.fromtimestamp(int(row["timestamp"]), tz=timezone.utc)))
        except (KeyError, TypeError, ValueError):
            continue
    return out


@dataclass
class BybitKlineProvider:
    """Public Bybit klines, used to measure market reaction after events (spec G/L)."""

    http: HttpClient
    base_url: str = "https://api.bybit.com"
    category: str = "linear"
    quote: str = "USDT"

    def candles(self, symbol: str, start: datetime, end: datetime, interval_minutes: int = 60) -> list[Candle]:
        data = self.http.get_json(f"{self.base_url}/v5/market/kline", params={
            "category": self.category, "symbol": f"{symbol}{self.quote}", "interval": str(interval_minutes),
            "start": int(start.timestamp() * 1000), "end": int(end.timestamp() * 1000), "limit": 1000})
        return parse_bybit_klines(data)


def parse_bybit_klines(data: Any) -> list[Candle]:
    if not isinstance(data, dict) or data.get("retCode") not in (0, "0"):
        raise ProviderError(f"Bybit kline error: {str(data)[:200]}")
    out = []
    for row in (data.get("result") or {}).get("list") or []:
        try:
            out.append(Candle(from_ms(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])))
        except (IndexError, TypeError, ValueError):
            continue
    out.sort(key=lambda c: c.start)  # Bybit returns newest first
    return out
