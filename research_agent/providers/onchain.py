"""On-chain and whale-intelligence providers (spec C).

Only *confirmed* facts (a transfer happened, with tx hash / explorer link) are
marked ``confirmed``. Any purpose ("deposit to sell", "accumulation") is kept
in ``inferred_purpose`` with ``inference_is_assumption=True``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from ..models import OnChainObservation, ProviderKind, make_event_id
from .base import HttpClient, ProviderError, ProviderInfo
from .news import parse_iso


class OnChainProvider(Protocol):
    info: ProviderInfo

    def observations(self, since: datetime | None = None) -> list[OnChainObservation]: ...


def parse_observations(rows: Any, source_name: str) -> list[OnChainObservation]:
    """Generic parser for a normalised JSON list of on-chain observations."""
    if not isinstance(rows, list):
        raise ProviderError("observations must be a list")
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        observed = parse_iso(r.get("observed_at"))
        url = r.get("source_url") or ""
        if observed is None or not url or not r.get("asset"):
            continue
        tx = r.get("tx_hash")
        out.append(OnChainObservation(
            observation_id=r.get("id") or make_event_id("onchain", str(tx or url), observed.isoformat()),
            kind=str(r.get("kind", "LARGE_TRANSFER")).upper(), asset=str(r["asset"]).upper(),
            amount=float(r.get("amount") or 0), amount_usd=(float(r["amount_usd"]) if r.get("amount_usd") is not None else None),
            observed_at=observed, source_url=url, source_name=source_name, tx_hash=tx,
            from_label=r.get("from_label"), to_label=r.get("to_label"),
            confirmed=bool(tx) and bool(r.get("confirmed", True)),
            inferred_purpose=r.get("inferred_purpose"), inference_is_assumption=True,
            scheduled_for=parse_iso(r.get("scheduled_for")),
        ))
    return out


@dataclass
class JsonFileOnChainProvider:
    """Reads observations exported by any vendor/explorer tool into a normalised JSON file."""

    path: Path
    source_name: str = "local_onchain_file"
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(name="onchain_file", kind=ProviderKind.ONCHAIN))

    def observations(self, since: datetime | None = None) -> list[OnChainObservation]:
        try:
            rows = json.loads(Path(self.path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ProviderError(f"cannot read {self.path}: {e}") from e
        obs = parse_observations(rows, self.source_name)
        return [o for o in obs if since is None or o.observed_at >= since or o.scheduled_for]


@dataclass
class TokenUnlockFileProvider:
    """Token unlock schedule maintained from official project tokenomics / vesting contracts."""

    path: Path
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="token_unlocks_file", kind=ProviderKind.ONCHAIN, official=True,
        notes="Each entry must cite the official tokenomics page or vesting contract."))

    def observations(self, since: datetime | None = None) -> list[OnChainObservation]:
        try:
            rows = json.loads(Path(self.path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ProviderError(f"cannot read {self.path}: {e}") from e
        for r in rows:
            r.setdefault("kind", "TOKEN_UNLOCK")
            r.setdefault("observed_at", r.get("announced_at") or r.get("scheduled_for"))
            r.setdefault("confirmed", False)
        return parse_observations(rows, "token_unlock_schedule")


@dataclass
class GlassnodeExchangeFlowProvider:
    """Exchange net-flow metric from Glassnode (paid API access; verify plan before enabling)."""

    http: HttpClient
    api_key: str
    assets: list[str] = field(default_factory=lambda: ["BTC", "ETH"])
    threshold_native: dict[str, float] = field(default_factory=lambda: {"BTC": 5000.0, "ETH": 75000.0})
    info: ProviderInfo = field(default_factory=lambda: ProviderInfo(
        name="glassnode_exchange_flows", kind=ProviderKind.ONCHAIN, requires_api_key=True,
        free_tier="none - API access is a paid add-on; verify current plans",
        rate_limit_per_minute=10, terms_url="https://docs.glassnode.com/basic-api"))

    def observations(self, since: datetime | None = None) -> list[OnChainObservation]:
        if not self.api_key:
            raise ProviderError("Glassnode API key not configured")
        out: list[OnChainObservation] = []
        for a in self.assets:
            params: dict[str, Any] = {"a": a, "i": "1h"}
            if since:
                params["s"] = int(since.timestamp())
            data = self.http.get_json("https://api.glassnode.com/v1/metrics/transactions/transfers_volume_exchanges_net",
                                      params=params, headers={"X-Api-Key": self.api_key})
            out.extend(parse_glassnode_netflow(data, a, self.threshold_native.get(a, float("inf"))))
        return out


def parse_glassnode_netflow(data: Any, asset: str, threshold: float) -> list[OnChainObservation]:
    if not isinstance(data, list):
        raise ProviderError("unexpected Glassnode payload")
    out = []
    for row in data:
        try:
            t, v = int(row["t"]), float(row["v"])
        except (KeyError, TypeError, ValueError):
            continue
        if abs(v) < threshold:
            continue
        ts = datetime.fromtimestamp(t, tz=timezone.utc)
        out.append(OnChainObservation(
            observation_id=make_event_id("gn_netflow", asset, str(t)),
            kind="EXCHANGE_INFLOW" if v > 0 else "EXCHANGE_OUTFLOW", asset=asset, amount=abs(v), amount_usd=None,
            observed_at=ts, source_url="https://studio.glassnode.com/", source_name="Glassnode",
            confirmed=True,  # aggregate metric of confirmed transfers; purpose unknown
        ))
    return out
