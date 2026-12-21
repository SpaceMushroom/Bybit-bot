"""Complete, append-only research log (spec M)."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import utcnow


def _default(o: Any) -> Any:
    if isinstance(o, datetime):
        return o.isoformat()
    if hasattr(o, "value"):
        return o.value
    if hasattr(o, "total_seconds"):
        return o.total_seconds()
    if isinstance(o, set):
        return sorted(o)
    return str(o)


@dataclass
class ResearchLog:
    """Writes JSON lines to ``directory/research-YYYY-MM-DD.jsonl``; also keeps the last N in memory."""

    directory: Path | None = None
    memory_limit: int = 5000
    entries: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def log(self, kind: str, at: datetime | None = None, **data: Any) -> dict[str, Any]:
        at = at or utcnow()
        entry = {"at": at.isoformat(), "kind": kind, **data}
        with self._lock:
            self.entries.append(entry)
            del self.entries[:-self.memory_limit]
            if self.directory is not None:
                d = Path(self.directory)
                d.mkdir(parents=True, exist_ok=True)
                with open(d / f"research-{at.date().isoformat()}.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, default=_default, ensure_ascii=False) + "\n")
        return entry

    def of_kind(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.entries if e["kind"] == kind]
