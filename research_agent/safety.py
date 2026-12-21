"""Safety guarantees (spec M, acceptance criterion 8).

The Research Agent is structurally unable to trade:

* It never receives an exchange trading client - ``assert_no_trading_capability``
  rejects any dependency exposing order/withdrawal/risk-limit methods.
* If a Bybit key is supplied at all (e.g. for authenticated read endpoints), it
  must be read-only and have no withdrawal permission.
* It publishes only to research topics (see ``integration.TopicGuardBus``).
* Risk advice can only make trading more conservative (see ``risk.RiskRule``).
"""

from __future__ import annotations

from typing import Any, Iterable

FORBIDDEN_METHODS = {
    "place_order", "create_order", "submit_order", "amend_order", "cancel_order", "cancel_all_orders",
    "place_batch_order", "withdraw", "create_withdrawal", "transfer", "create_internal_transfer",
    "create_universal_transfer", "set_leverage", "set_risk_limit", "set_trading_stop", "modify_risk_limits",
    "override_shield", "set_limits",
}


class SafetyViolation(RuntimeError):
    pass


def _iter_attrs(obj: Any) -> Iterable[str]:
    try:
        return dir(obj)
    except Exception:  # noqa: BLE001
        return []


def assert_no_trading_capability(*objs: Any, _depth: int = 0, _seen: set[int] | None = None) -> None:
    """Raise SafetyViolation if any object (or objects it holds, 4 levels deep) can trade."""
    seen = _seen if _seen is not None else set()
    for obj in objs:
        if obj is None or id(obj) in seen or isinstance(obj, (str, bytes, int, float, bool)):
            continue
        seen.add(id(obj))
        names = set(_iter_attrs(obj))
        bad = sorted(n for n in names & FORBIDDEN_METHODS if callable(getattr(obj, n, None)))
        if bad:
            raise SafetyViolation(f"{type(obj).__name__} exposes forbidden capabilities: {', '.join(bad)}")
        if _depth < 4:
            children: list[Any] = []
            d = getattr(obj, "__dict__", None)
            if isinstance(d, dict):
                children.extend(v for k, v in d.items() if not k.startswith("__"))
            if isinstance(obj, (list, tuple, set)):
                children.extend(obj)
            if isinstance(obj, dict):
                children.extend(obj.values())
            for c in children:
                if isinstance(c, (list, tuple, set, dict)) or hasattr(c, "__dict__"):
                    assert_no_trading_capability(c, _depth=_depth + 1, _seen=seen)


def assert_read_only_api_key(key_info: dict[str, Any] | None) -> None:
    """Validate a Bybit ``GET /v5/user/query-api`` result for the research key.

    ``None`` (no key at all) is the preferred configuration.
    """
    if key_info is None:
        return
    if int(key_info.get("readOnly", 0)) != 1:
        raise SafetyViolation("Research Agent API key must be read-only")
    perms = key_info.get("permissions") or {}
    for group, values in perms.items():
        for v in values or []:
            if "withdraw" in str(v).lower():
                raise SafetyViolation(f"Research Agent API key has withdrawal permission ({group}:{v})")
