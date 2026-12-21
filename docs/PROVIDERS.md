# Data provider evaluation

Checked on 2026-12-20. Pricing, limits, terms and regional availability change. **Re-check each
provider's own pricing and terms page before enabling it**, especially for commercial use.
No provider is assumed to be free or unlimited: every provider has a client-side rate limit
(`ProviderInfo.rate_limit_per_minute`) set below the published limit, and a circuit breaker.

| Provider | Use | Access / cost (as published) | Notes | Status in module |
|---|---|---|---|---|
| **Bybit announcements** (`GET /v5/announcements/index`) | Official listings, delistings, maintenance, product news | Public market endpoint; docs show no auth headers | Primary source for Bybit. Bybit isn't available in some jurisdictions. [docs](https://bybit-exchange.github.io/docs/v5/announcement) | Implemented, on by default |
| **Bybit klines** (`/v5/market/kline`) | Measuring market reaction after events | Public | Same caveat on regions | Implemented |
| **Official RSS feeds** (Federal Reserve, SEC, project blogs) | Primary macro, regulatory and project announcements | Free public feeds | Preferred over aggregators. Feeds with DTD/entities are refused (XXE protection). | Implemented (generic `RssFeedProvider`) |
| **CoinGecko** | Prices, 24h change, volume | Demo: free, 10k calls/month, 100/min, **no commercial licence**, attribution required. Paid from $35/mo (Basic, 100k calls). [pricing](https://www.coingecko.com/en/api/pricing) | A trading bot is likely commercial use, so a paid plan may be required | Implemented, needs a key |
| **CoinMarketCap** | Prices (alternative to CoinGecko) | Basic: free, 15k credits/month, 50/min; the pricing page lists commercial use as allowed. Paid from $29/mo. [pricing](https://coinmarketcap.com/api/pricing) | | Implemented, off by default |
| **CryptoPanic** | Aggregated news with asset tags | API key required; plans and limits changed in 2025. **Verify current plan and terms.** [API](https://cryptopanic.com/developers/api/about) | Aggregator only: never counted as a primary source; the original article URL is used for dedup | Implemented, off by default |
| **Alternative.me Fear & Greed** | Market sentiment index | Free JSON API, attribution requested. Verify terms. | | Implemented |
| **CoinGlass** | Funding, open interest, liquidations | No free tier listed; from $29/mo (30 req/min) up to $699/mo. [pricing](https://coinglass.com/pricing) | Useful for volatility context | Interface only (not implemented) |
| **Glassnode** | Exchange net flows, holder metrics | API access is paid (professional plans/add-on). Verify. [docs](https://docs.glassnode.com/basic-api) | | Implemented (exchange net flow), needs a key |
| **Reddit Data API** | Social sentiment | OAuth required; commercial use needs approval under Reddit's data terms | | Implemented, off by default |
| **X API** (recent search) | Social sentiment | Paid tiers required for useful search volume. Verify pricing. | | Implemented, off by default |
| **Token unlocks** | Unlock schedule | Operator-maintained file from official tokenomics / vesting contracts | Each entry must cite its official source | Implemented (`config/token_unlocks.json`, empty) |
| **Macro calendar** | FOMC, CPI, NFP… | Operator-maintained from official schedules | `config/macro_calendar.json` has the Fed's tentative 2027 FOMC dates ([source](https://www.federalreserve.gov/newsevents/pressreleases/monetary20250905a.htm)). Add BLS CPI/NFP dates from bls.gov. | Implemented |

## Recommended starting set (no paid access)

1. Bybit announcements (official, public)
2. Official RSS: Federal Reserve press releases, SEC press releases, blogs of the projects you trade
3. One or two major outlets' RSS feeds, for cross-source verification
4. Alternative.me Fear & Greed
5. Macro calendar file (FOMC already filled in; add CPI/NFP)

Add CoinGecko/CMC (prices) and CryptoPanic once their plans and terms are confirmed for your use.
Glassnode, CoinGlass and X are worth paying for only if the evaluation (spec L) shows that
research signals improve out-of-sample and paper-trading results.

## Adding a provider

Implement the protocol for its kind and pass it to `ResearchAgent`:

```python
class MyNews:
    info = ProviderInfo(name="my_news", kind=ProviderKind.NEWS, rate_limit_per_minute=5,
                        terms_url="https://...", requires_api_key=True)
    def fetch(self, since: datetime | None = None) -> list[RawItem]: ...
```

Other kinds: `CalendarProvider.events(start, end)`, `OnChainProvider.observations(since)`,
`SocialProvider.posts(since)`, `MarketDataProvider.snapshots(symbols)`, `CandleProvider.candles(...)`.
Inject an `HttpClient` so the provider can be tested offline (see `tests/conftest.py::FakeHttp`).
