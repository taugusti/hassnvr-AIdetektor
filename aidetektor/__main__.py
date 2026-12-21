"""python -m aidetektor [--root DIR]"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import signal
import sys
import threading
from pathlib import Path

from .config import Config
from .engine import Engine
from .mcp_server import BufferHandler, serve


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    args = ap.parse_args()
    root = Path(args.root)

    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    handlers = [logging.StreamHandler(sys.stdout), BufferHandler(),
                logging.handlers.RotatingFileHandler(root / "aidetektor.log", maxBytes=5_000_000,
                                                     backupCount=3, encoding="utf-8")]
    for h in handlers:
        h.setFormatter(fmt)
    logging.basicConfig(level=logging.INFO, handlers=handlers)

    cfg = Config(root)
    engine = Engine(cfg)
    engine.start()
    serve(engine, cfg.data["mcp"]["host"], int(cfg.data["mcp"]["port"]), cfg.secrets.get("mcp_token", ""))

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    stop.wait()
    engine.stop()


if __name__ == "__main__":
    main()
