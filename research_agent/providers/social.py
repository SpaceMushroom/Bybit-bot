"""Social data providers (spec D).

Public social data is accessed only through official APIs under their terms.
X's API is paid; Reddit requires OAuth and has its own data-use terms. Both are
optional and disabled unless credentials are configured.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from ..models import ProviderKind, SocialPost
from .base import HttpClient, ProviderError, ProviderInfo
from .news import parse_iso


class SocialProvider(Protocol):
    info: ProviderInfo

    def posts(self, since: datetime | None = None) -> list[SocialPost]: ...


@dataclass
class RedditProvider:
    http: HttpClient
    subreddits: list[str] = field(default_factory=lambda: ["CryptoCurrency", "Bitcoin", "ethereum"])
    oauth_token: str = ""
    user_agent: str = "research-agent/0.1"
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="reddit", kind=ProviderKind.SOCIAL, requires_api_key=True,
        free_tier="limited free OAuth access; commercial use needs approval - verify Reddit Data API terms",
        rate_limit_per_minute=60, terms_url="https://support.reddithelp.com/hc/en-us/articles/16160319875092"))

    def posts(self, since: datetime | None = None) -> list[SocialPost]:
        if not self.oauth_token:
            raise ProviderError("Reddit OAuth token not configured")
        out: list[SocialPost] = []
        for sub in self.subreddits:
            data = self.http.get_json(f"https://oauth.reddit.com/r/{sub}/new", params={"limit": 100},
                                      headers={"Authorization": f"Bearer {self.oauth_token}", "User-Agent": self.user_agent})
            out.extend(p for p in parse_reddit_listing(data) if since is None or p.created_at >= since)
        return out


def parse_reddit_listing(data: Any) -> list[SocialPost]:
    if not isinstance(data, dict) or "data" not in data:
        raise ProviderError("unexpected Reddit payload")
    out = []
    for ch in (data["data"] or {}).get("children") or []:
        d = ch.get("data") if isinstance(ch, dict) else None
        if not isinstance(d, dict):
            continue
        try:
            created = datetime.fromtimestamp(float(d["created_utc"]), tz=timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        out.append(SocialPost(
            post_id=f"reddit_{d.get('id')}", platform="reddit", author=str(d.get("author", "")),
            text=f"{d.get('title', '')} {d.get('selftext', '')}".strip(), created_at=created,
            url=f"https://www.reddit.com{d.get('permalink', '')}", engagement=int(d.get("score") or 0) + int(d.get("num_comments") or 0)))
    return out


@dataclass
class XRecentSearchProvider:
    http: HttpClient
    bearer_token: str
    query: str = "(bitcoin OR ethereum OR crypto) -is:retweet lang:en"
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="x_recent_search", kind=ProviderKind.SOCIAL, requires_api_key=True,
        free_tier="none useful - X API search requires a paid tier; verify pricing",
        rate_limit_per_minute=1, terms_url="https://developer.x.com/en/developer-terms"))

    def posts(self, since: datetime | None = None) -> list[SocialPost]:
        if not self.bearer_token:
            raise ProviderError("X bearer token not configured")
        params: dict[str, Any] = {"query": self.query, "max_results": 100,
                                  "tweet.fields": "created_at,public_metrics,author_id",
                                  "expansions": "author_id", "user.fields": "created_at,public_metrics,username"}
        if since:
            params["start_time"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
        data = self.http.get_json("https://api.x.com/2/tweets/search/recent", params=params,
                                  headers={"Authorization": f"Bearer {self.bearer_token}"})
        return parse_x_search(data)


def parse_x_search(data: Any) -> list[SocialPost]:
    if not isinstance(data, dict):
        raise ProviderError("unexpected X payload")
    users = {u.get("id"): u for u in (data.get("includes") or {}).get("users") or [] if isinstance(u, dict)}
    out = []
    for t in data.get("data") or []:
        created = parse_iso(t.get("created_at"))
        if created is None:
            continue
        u = users.get(t.get("author_id"), {})
        m = t.get("public_metrics") or {}
        um = u.get("public_metrics") or {}
        username = u.get("username") or str(t.get("author_id"))
        out.append(SocialPost(
            post_id=f"x_{t.get('id')}", platform="x", author=username, text=str(t.get("text", "")),
            created_at=created, url=f"https://x.com/{username}/status/{t.get('id')}",
            author_created_at=parse_iso(u.get("created_at")), author_followers=um.get("followers_count"),
            engagement=int(m.get("like_count", 0)) + int(m.get("retweet_count", 0)) + int(m.get("reply_count", 0))))
    return out


@dataclass
class StaticSocialProvider:
    """In-memory provider for tests, replays and paper trading."""

    items: list[SocialPost]
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(name="static_social", kind=ProviderKind.SOCIAL))

    def posts(self, since: datetime | None = None) -> list[SocialPost]:
        return [p for p in self.items if since is None or p.created_at >= since]
