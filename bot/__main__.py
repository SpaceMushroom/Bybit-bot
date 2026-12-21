"""python -m bot --config config/bot.example.json [--once] [--port 8788]

Starts the Research Agent in a background thread and serves the bot dashboard (Research section included)
on 127.0.0.1. Paper mode only. Market data feeding and the real strategy plug in via ``build_bot``.
"""

from __future__ import annotations

import argparse
import json
import signal
import threading
from pathlib import Path

from .app import build_bot
from .dashboard import bot_snapshot, serve


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bot")
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--once", action="store_true", help="run one research cycle, print the snapshot, exit")
    ap.add_argument("--port", type=int, default=8788)
    a = ap.parse_args(argv)
    bot = build_bot(json.loads(a.config.read_text()))
    if a.once:
        if bot.research is not None:
            bot.research.run_cycle()
        snap = bot_snapshot(bot.coordinator, bot.research)
        print(json.dumps({k: v for k, v in snap.items() if k != "research"}, indent=1, default=str))
        if snap["research"]:
            print(json.dumps(snap["research"]["status"], indent=1, default=str))
        return 0
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if bot.research is not None:
        threading.Thread(target=bot.research.run_forever, args=(stop,), daemon=True).start()
    serve(bot.coordinator, bot.research, port=a.port)
    print(f"Dashboard: http://127.0.0.1:{a.port}/")
    stop.wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
