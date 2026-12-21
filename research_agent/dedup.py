"""Duplicate detection and original-publication identification (spec F).

Items describing the same underlying event are grouped into a cluster.
Within a cluster we identify the original publication and count *independent
origins*: many articles repeating the same original announcement count as one
origin, not as independent confirmation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .models import SourceType
from .reliability import domain_of

_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "fbclid",
                    "gclid", "mc_cid", "mc_eid", "source", "s"}

STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "at", "by", "from", "is", "are",
    "was", "were", "be", "as", "its", "it", "this", "that", "after", "over", "into", "has", "have", "will",
    "says", "said", "new", "just", "breaking", "report", "reports", "reported", "according", "amid", "per",
}
DENIAL_WORDS = {"denies", "deny", "denied", "fake", "false", "hoax", "not true", "debunk", "debunked",
                "misinformation", "phishing", "scam", "impersonat", "no such", "untrue", "refutes"}
_TOKEN_RE = re.compile(r"[a-z0-9$]+")


def canonical_url(url: str) -> str:
    try:
        p = urlparse(url.strip())
    except ValueError:
        return url.strip().lower()
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    query = urlencode(sorted((k, v) for k, v in parse_qsl(p.query) if k.lower() not in _TRACKING_PARAMS))
    path = p.path.rstrip("/") or "/"
    return urlunparse(("https", host, path, "", query, ""))


def tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(text.lower()) if t not in STOPWORDS and len(t) > 1}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def overlap(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def is_denial(text: str) -> bool:
    lower = text.lower()
    return any(w in lower for w in DENIAL_WORDS)


@dataclass
class ClusterItem:
    """One report inside a cluster (already sanitized)."""

    provider: str
    source_name: str
    source_type: SourceType
    url: str
    original_url: str | None
    title: str
    body: str
    published_at: datetime
    reliability: float
    assets: list[str]
    sentiment_score: float
    denial: bool = False

    @property
    def origin_keys(self) -> set[str]:
        """Publishers this report originates from: its own domain plus the original it cites."""
        keys = {domain_of(self.url) or self.source_name.lower()}
        if self.original_url:
            keys.add(domain_of(self.original_url))
        return keys


@dataclass
class Cluster:
    event_id: str
    items: list[ClusterItem] = field(default_factory=list)
    token_set: set[str] = field(default_factory=set)
    assets: set[str] = field(default_factory=set)
    category: str = ""

    def add(self, item: ClusterItem, item_tokens: set[str]) -> None:
        self.items.append(item)
        if not item.denial:
            self.token_set |= item_tokens
        self.assets |= set(item.assets)

    @property
    def urls(self) -> set[str]:
        return {canonical_url(i.url) for i in self.items}

    def original(self) -> ClusterItem:
        """Earliest published report; primary sources win ties (within 60s)."""
        non_denials = [i for i in self.items if not i.denial] or self.items
        earliest = min(i.published_at for i in non_denials)
        window = [i for i in non_denials if i.published_at - earliest <= timedelta(seconds=60)]
        window.sort(key=lambda i: (not i.source_type.is_primary, -i.reliability, i.published_at))
        return window[0]

    def independent_origins(self, min_reliability: float = 0.0) -> int:
        """Count distinct origins among supporting (non-denial, non-social) reports.

        Syndicated copies (citing the same original, or near-identical text on
        other domains) collapse into a single origin.
        """
        origins: list[tuple[set[str], set[str]]] = []
        for i in sorted(self.items, key=lambda x: x.published_at):
            if i.denial or i.source_type == SourceType.SOCIAL or i.reliability < min_reliability:
                continue
            keys = i.origin_keys
            body_tokens = tokens(i.body) if len(i.body) > 80 else set()
            match = None
            for k, bt in origins:
                if (k & keys) or (body_tokens and bt and jaccard(body_tokens, bt) >= 0.8):
                    match = k
                    break
            if match is None:
                origins.append((set(keys), body_tokens))
            else:
                match |= keys
        return len(origins)


@dataclass
class Deduplicator:
    similarity_threshold: float = 0.5
    denial_overlap_threshold: float = 0.5
    window: timedelta = timedelta(hours=48)
    clusters: dict[str, Cluster] = field(default_factory=dict)

    def find_cluster(self, item: ClusterItem, category: str) -> Cluster | None:
        toks = tokens(item.title)
        curl = canonical_url(item.url)
        best: tuple[float, Cluster | None] = (0.0, None)
        for c in self.clusters.values():
            if curl in c.urls:
                return c
            ref_time = c.original().published_at
            if abs(item.published_at - ref_time) > self.window:
                continue
            if c.assets and item.assets and not (c.assets & set(item.assets)):
                continue
            if item.denial:
                core = {t for t in toks if not any(d in t for d in DENIAL_WORDS)}
                sim = overlap(core, c.token_set)
                if sim >= self.denial_overlap_threshold and sim > best[0]:
                    best = (sim, c)
                continue
            sim = jaccard(toks, c.token_set)
            if category and c.category and category != c.category:
                sim *= 0.8
            if sim >= self.similarity_threshold and sim > best[0]:
                best = (sim, c)
        return best[1]

    def add(self, item: ClusterItem, category: str, new_event_id: str) -> tuple[Cluster, bool]:
        """Add an item; returns (cluster, is_new_cluster)."""
        existing = self.find_cluster(item, category)
        toks = tokens(item.title)
        if existing is not None:
            if canonical_url(item.url) not in existing.urls:
                existing.add(item, toks)
            return existing, False
        c = Cluster(event_id=new_event_id, category=category)
        c.add(item, toks)
        self.clusters[c.event_id] = c
        return c, True

    def remove(self, event_id: str) -> None:
        self.clusters.pop(event_id, None)
