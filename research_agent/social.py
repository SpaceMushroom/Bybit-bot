"""Social sentiment analysis with bot/spam/manipulation detection (spec D).

Output is context only. ``SocialReport.can_trigger_trade`` is always False:
social sentiment must never independently trigger a trade.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .classify import classify_sentiment, detect_assets
from .dedup import jaccard, tokens
from .models import SocialPost
from .sanitize import clean_text, detect_injection

SPAM_PATTERNS = [
    r"\b(giveaway|airdrop|free (crypto|tokens?|btc|eth))\b",
    r"\b(dm me|send me|whatsapp|telegram me)\b",
    r"\b(100x|1000x|guaranteed|to the moon)\b",
    r"\bjoin (my|our) (vip|signal)",
]
_SPAM_RE = [re.compile(p, re.IGNORECASE) for p in SPAM_PATTERNS]


@dataclass
class AssetSocialStats:
    asset: str
    posts: int
    authentic_posts: int
    avg_sentiment: float
    positive_share: float
    negative_share: float
    volume_zscore: float | None
    volume_spike: bool
    suspicious_share: float
    coordinated_promotion: bool
    narratives: list[str] = field(default_factory=list)
    sample_urls: list[str] = field(default_factory=list)


@dataclass
class SocialReport:
    generated_at: datetime
    assets: dict[str, AssetSocialStats]
    flagged_posts: dict[str, list[str]]  # post_id -> reasons
    total_posts: int
    can_trigger_trade: bool = False  # invariant - never True


@dataclass
class SocialAnalyzer:
    new_account_age: timedelta = timedelta(days=30)
    duplicate_similarity: float = 0.85
    coordination_window: timedelta = timedelta(minutes=30)
    coordination_min_accounts: int = 5
    spike_zscore: float = 3.0
    bucket: timedelta = timedelta(hours=1)
    # Rolling history of per-asset hourly volumes for spike detection.
    history: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    history_len: int = 72

    def flag_posts(self, posts: list[SocialPost]) -> dict[str, list[str]]:
        flags: dict[str, list[str]] = defaultdict(list)
        toks = {p.post_id: tokens(clean_text(p.text, 1000)) for p in posts}
        for p in posts:
            text = clean_text(p.text, 1000)
            if any(r.search(text) for r in _SPAM_RE):
                flags[p.post_id].append("spam_pattern")
            if detect_injection(text):
                flags[p.post_id].append("possible_prompt_injection")
            if p.author_created_at and p.created_at - p.author_created_at < self.new_account_age:
                flags[p.post_id].append("new_account")
            if p.author_followers is not None and p.author_followers < 10:
                flags[p.post_id].append("low_follower_account")
        # Duplicate / copy-paste content across different authors.
        ordered = sorted(posts, key=lambda p: p.created_at)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1:]:
                if b.created_at - a.created_at > self.coordination_window * 4:
                    break
                if a.author != b.author and jaccard(toks[a.post_id], toks[b.post_id]) >= self.duplicate_similarity:
                    if "duplicate_content" not in flags[b.post_id]:
                        flags[b.post_id].append("duplicate_content")
                    if "duplicate_content" not in flags[a.post_id]:
                        flags[a.post_id].append("duplicate_content")
        # Same author flooding.
        per_author = Counter(p.author for p in posts)
        for p in posts:
            if per_author[p.author] >= 10:
                flags[p.post_id].append("high_frequency_author")
        return {k: v for k, v in flags.items() if v}

    def _coordinated(self, asset_posts: list[SocialPost], flagged: dict[str, list[str]]) -> bool:
        dup = [p for p in asset_posts if "duplicate_content" in flagged.get(p.post_id, [])]
        if len({p.author for p in dup}) >= self.coordination_min_accounts:
            times = sorted(p.created_at for p in dup)
            for i in range(len(times)):
                j = i
                while j + 1 < len(times) and times[j + 1] - times[i] <= self.coordination_window:
                    j += 1
                if j - i + 1 >= self.coordination_min_accounts:
                    return True
        return False

    def analyze(self, posts: list[SocialPost], now: datetime) -> SocialReport:
        flagged = self.flag_posts(posts)
        by_asset: dict[str, list[SocialPost]] = defaultdict(list)
        for p in posts:
            for a in detect_assets(clean_text(p.text, 1000), hints=p.assets_hint):
                by_asset[a].append(p)
        stats: dict[str, AssetSocialStats] = {}
        recent_cutoff = now - self.bucket
        for asset, aps in by_asset.items():
            authentic = [p for p in aps if not flagged.get(p.post_id)]
            scores = [classify_sentiment(clean_text(p.text, 1000))[1] for p in authentic]
            recent = sum(1 for p in aps if p.created_at >= recent_cutoff)
            hist = self.history[asset]
            z = None
            if len(hist) >= 6:
                mu = statistics.mean(hist)
                sd = statistics.pstdev(hist) or 1.0
                z = round((recent - mu) / sd, 2)
            hist.append(recent)
            del hist[:-self.history_len]
            stats[asset] = AssetSocialStats(
                asset=asset, posts=len(aps), authentic_posts=len(authentic),
                avg_sentiment=round(statistics.mean(scores), 3) if scores else 0.0,
                positive_share=round(sum(1 for s in scores if s > 0) / len(scores), 3) if scores else 0.0,
                negative_share=round(sum(1 for s in scores if s < 0) / len(scores), 3) if scores else 0.0,
                volume_zscore=z, volume_spike=bool(z is not None and z >= self.spike_zscore),
                suspicious_share=round(1 - len(authentic) / len(aps), 3) if aps else 0.0,
                coordinated_promotion=self._coordinated(aps, flagged),
                narratives=self._narratives(authentic, asset),
                sample_urls=[p.url for p in sorted(authentic, key=lambda p: -p.engagement)[:3]],
            )
        return SocialReport(now, stats, flagged, len(posts))

    @staticmethod
    def _narratives(posts: list[SocialPost], asset: str, top: int = 5) -> list[str]:
        c: Counter[str] = Counter()
        skip = {asset.lower(), "crypto", "https", "http", "com", "www", "amp"}
        for p in posts:
            toks = [t for t in tokens(clean_text(p.text, 1000)) if t not in skip and not t.isdigit() and len(t) > 3]
            c.update(set(toks))
        return [w for w, n in c.most_common(top) if n >= 2]
