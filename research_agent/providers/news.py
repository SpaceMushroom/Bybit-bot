"""News and announcement providers (spec A).

* ``BybitAnnouncementsProvider`` - official Bybit announcements (primary source,
  public endpoint ``GET /v5/announcements/index``).
* ``RssFeedProvider`` - any RSS/Atom feed: official project blogs, exchange
  blogs, regulators, central banks, major outlets.
* ``CryptoPanicProvider`` - news aggregator (requires an API key / paid plan;
  check current terms).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from ..models import EventCategory, ProviderKind, RawItem, SourceType
from ..reliability import domain_of
from .base import HttpClient, ProviderError, ProviderInfo


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    s = ts.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = parsedate_to_datetime(ts)
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def from_ms(ms: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# --- Bybit (official) -------------------------------------------------------

BYBIT_TYPE_CATEGORY = {
    "new_crypto": EventCategory.LISTING,
    "delistings": EventCategory.DELISTING,
    "maintenance_updates": EventCategory.EXCHANGE_INCIDENT,
    "product_updates": EventCategory.PROJECT_ANNOUNCEMENT,
    "latest_bybit_news": EventCategory.PROJECT_ANNOUNCEMENT,
    "latest_activities": None,  # promotions - left to keyword classification
}


@dataclass
class BybitAnnouncementsProvider:
    http: HttpClient
    base_url: str = "https://api.bybit.com"
    locale: str = "en-US"
    limit: int = 50
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="bybit_announcements",
        kind=ProviderKind.ANNOUNCEMENTS,
        official=True,
        requires_api_key=False,
        free_tier="public market endpoint",
        rate_limit_per_minute=10,
        terms_url="https://bybit-exchange.github.io/docs/v5/announcement",
        notes="Official exchange announcements; primary source for Bybit listings/delistings/maintenance. "
              "Bybit is not available in some jurisdictions - check before relying on it.",
    ))

    def fetch(self, since: datetime | None = None) -> list[RawItem]:
        data = self.http.get_json(f"{self.base_url}/v5/announcements/index",
                                  params={"locale": self.locale, "limit": self.limit})
        return parse_bybit_announcements(data, since, self.info.name)


def parse_bybit_announcements(data: Any, since: datetime | None, provider: str = "bybit_announcements") -> list[RawItem]:
    if not isinstance(data, dict) or data.get("retCode") not in (0, "0"):
        raise ProviderError(f"Bybit announcements error: {str(data)[:200]}")
    items: list[RawItem] = []
    for a in (data.get("result") or {}).get("list") or []:
        if not isinstance(a, dict):
            continue
        published = from_ms(a.get("publishTime") or a.get("dateTimestamp"))
        if since and published and published < since:
            continue
        typ = (a.get("type") or {}).get("key") if isinstance(a.get("type"), dict) else None
        extra = {"tags": a.get("tags") or [], "type": typ}
        start = from_ms(a.get("startDateTimestamp"))
        if start:
            extra["starts_at"] = start.isoformat()
        items.append(RawItem(
            provider=provider,
            source_name="Bybit",
            source_type=SourceType.OFFICIAL_EXCHANGE,
            url=str(a.get("url") or ""),
            title=str(a.get("title") or ""),
            body=str(a.get("description") or ""),
            published_at=published,
            category_hint=BYBIT_TYPE_CATEGORY.get(typ or ""),
            extra=extra,
        ))
    return items


# --- RSS / Atom -------------------------------------------------------------

_ATOM = "{http://www.w3.org/2005/Atom}"
_DANGEROUS_XML = re.compile(r"<!DOCTYPE|<!ENTITY", re.IGNORECASE)


def parse_feed(xml_text: str) -> list[dict[str, str]]:
    """Parse RSS 2.0 or Atom into dicts. Rejects DTD/entity declarations (XXE / entity expansion)."""
    if _DANGEROUS_XML.search(xml_text[:5000]):
        raise ProviderError("feed contains DTD/entity declarations; refusing to parse")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise ProviderError(f"invalid feed XML: {e}") from e
    entries: list[dict[str, str]] = []
    for it in root.iter("item"):
        entries.append({
            "title": (it.findtext("title") or "").strip(),
            "link": (it.findtext("link") or "").strip(),
            "summary": (it.findtext("description") or "").strip(),
            "published": (it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date") or "").strip(),
            "author": (it.findtext("author") or "").strip(),
        })
    for it in root.iter(f"{_ATOM}entry"):
        link = ""
        for ln in it.findall(f"{_ATOM}link"):
            if ln.get("rel") in (None, "alternate"):
                link = ln.get("href", "")
                break
        entries.append({
            "title": (it.findtext(f"{_ATOM}title") or "").strip(),
            "link": link,
            "summary": (it.findtext(f"{_ATOM}summary") or it.findtext(f"{_ATOM}content") or "").strip(),
            "published": (it.findtext(f"{_ATOM}published") or it.findtext(f"{_ATOM}updated") or "").strip(),
            "author": (it.findtext(f"{_ATOM}author/{_ATOM}name") or "").strip(),
        })
    return entries


@dataclass
class RssFeedProvider:
    http: HttpClient
    name: str
    feed_url: str
    source_name: str
    source_type: SourceType
    kind: ProviderKind = ProviderKind.NEWS
    category_hint: EventCategory | None = None
    assets_hint: list[str] = field(default_factory=list)
    rate_limit_per_minute: int = 2
    terms_url: str = ""
    info: ProviderInfo = field(init=False)

    def __post_init__(self) -> None:
        self.info = ProviderInfo(
            name=self.name, kind=self.kind, official=self.source_type.is_primary, requires_api_key=False,
            free_tier="public RSS feed", rate_limit_per_minute=self.rate_limit_per_minute, terms_url=self.terms_url,
        )

    def fetch(self, since: datetime | None = None) -> list[RawItem]:
        entries = parse_feed(self.http.get_text(self.feed_url))
        out: list[RawItem] = []
        for e in entries:
            published = parse_iso(e["published"])
            if since and published and published < since:
                continue
            out.append(RawItem(
                provider=self.name, source_name=self.source_name, source_type=self.source_type,
                url=e["link"], title=e["title"], body=e["summary"], published_at=published,
                author=e["author"] or None, category_hint=self.category_hint, assets_hint=list(self.assets_hint),
            ))
        return out


# --- CryptoPanic (aggregator) ----------------------------------------------

DEFAULT_MAJOR_NEWS_DOMAINS = {
    "coindesk.com", "theblock.co", "reuters.com", "bloomberg.com", "cointelegraph.com", "decrypt.co",
    "wsj.com", "ft.com", "cnbc.com", "blockworks.co", "dlnews.com",
}


@dataclass
class CryptoPanicProvider:
    http: HttpClient
    auth_token: str
    base_url: str = "https://cryptopanic.com/api/developer/v2/posts/"
    major_domains: set[str] = field(default_factory=lambda: set(DEFAULT_MAJOR_NEWS_DOMAINS))
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="cryptopanic",
        kind=ProviderKind.NEWS,
        official=False,
        requires_api_key=True,
        free_tier="verify - plans and limits changed in 2025; check before enabling",
        rate_limit_per_minute=2,
        terms_url="https://cryptopanic.com/developers/api/about",
        attribution="Credit CryptoPanic as the source when displaying its data.",
        notes="Aggregator: links to third-party articles; never counted as a primary source.",
    ))

    def fetch(self, since: datetime | None = None) -> list[RawItem]:
        if not self.auth_token:
            raise ProviderError("CryptoPanic auth token not configured")
        data = self.http.get_json(self.base_url, params={"auth_token": self.auth_token, "public": "true"})
        return parse_cryptopanic(data, since, self.major_domains, self.info.name)


def parse_cryptopanic(data: Any, since: datetime | None, major_domains: set[str], provider: str = "cryptopanic") -> list[RawItem]:
    if not isinstance(data, dict) or "results" not in data:
        raise ProviderError(f"unexpected CryptoPanic payload: {str(data)[:200]}")
    out: list[RawItem] = []
    for p in data["results"] or []:
        if not isinstance(p, dict):
            continue
        published = parse_iso(p.get("published_at"))
        if since and published and published < since:
            continue
        src = p.get("source") or {}
        domain = (src.get("domain") or "").lower()
        original = p.get("original_url") or None
        url = p.get("url") or original or ""
        if not domain and original:
            domain = domain_of(original)
        stype = SourceType.MAJOR_NEWS if domain in major_domains else SourceType.NEWS_AGGREGATOR
        if (src.get("kind") or p.get("kind")) in ("media", "reddit", "twitter"):
            stype = SourceType.SOCIAL
        currencies = p.get("currencies") or p.get("instruments") or []
        assets = [str(c.get("code")).upper() for c in currencies if isinstance(c, dict) and c.get("code")]
        out.append(RawItem(
            provider=provider,
            source_name=src.get("title") or domain or "CryptoPanic",
            source_type=stype,
            url=url,
            original_url=original,
            title=str(p.get("title") or ""),
            body=str(p.get("description") or ""),
            published_at=published,
            assets_hint=assets,
            extra={"votes": p.get("votes") or {}, "domain": domain},
        ))
    return out
