"""In-process publish/subscribe bus shared by all agents.

The Research Agent receives this bus wrapped in ``TopicGuardBus``, so it can only publish to
``research.*`` topics. The bus itself carries messages only; it has no order or account methods.
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict, deque
from typing import Any, Callable

log = logging.getLogger(__name__)

Handler = Callable[[str, dict[str, Any]], None]


class MessageBus:
    def __init__(self, history: int = 100):
        self._subs: dict[str, list[Handler]] = defaultdict(list)
        self._history: dict[str, deque[dict[str, Any]]] = defaultdict(lambda: deque(maxlen=history))
        self._lock = threading.RLock()
        self.handler_errors: list[str] = []

    def subscribe(self, topic: str, handler: Handler) -> None:
        with self._lock:
            self._subs[topic].append(handler)

    def publish(self, topic: str, message: dict[str, Any]) -> None:
        with self._lock:
            self._history[topic].append(message)
            handlers = list(self._subs.get(topic, ()))
        for h in handlers:
            try:
                h(topic, message)
            except Exception as e:  # noqa: BLE001 - one broken subscriber must not stop the others
                self.handler_errors.append(f"{topic}: {type(e).__name__}: {e}")
                log.exception("bus handler failed on %s", topic)

    def latest(self, topic: str) -> dict[str, Any] | None:
        with self._lock:
            h = self._history.get(topic)
            return h[-1] if h else None
