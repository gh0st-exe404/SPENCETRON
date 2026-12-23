"""python3 -m spencetron_botd --slug <slug>"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

from .config import load_config
from .server import serve


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spencetron_botd", description="SPENCETRON per-bot tool daemon")
    parser.add_argument("--slug", required=True, help="bot slug (the Linux user is bot-<slug>)")
    parser.add_argument("--socket", default=None, help="unix socket path (default /run/spencetron/<slug>/botd.sock)")
    parser.add_argument("--home", default=None, help="bot home directory (default: this user's home)")
    parser.add_argument("--verbose", action="store_true")
    ns = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if ns.verbose else logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config(ns.slug, home=ns.home, socket_path=ns.socket)
    except ValueError as exc:
        print(f"spencetron_botd: {exc}", file=sys.stderr)
        return 2

    async def run() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await serve(cfg, stop)

    try:
        asyncio.run(run())
    except OSError as exc:
        print(f"spencetron_botd: cannot start: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
