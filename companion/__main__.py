"""Start a loopback instance. Local bearer keys stay outside source control."""

import argparse
import json
import os
import secrets
import threading
from pathlib import Path

import uvicorn

from .worker import cycle


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--port", type=int, default=8012)
    args = parser.parse_args()
    if args.demo:
        if os.getenv("COMPANION_MODE") == "production":
            parser.error("Production cannot load demo fixtures")
        os.environ["COMPANION_MODE"] = "demo"
        os.environ.setdefault("COMPANION_DB", ".local/demo.db")
    if not os.getenv("COMPANION_USERS"):
        path = Path(".local/access.key")
        path.parent.mkdir(exist_ok=True)
        if not path.exists():
            path.write_text(secrets.token_urlsafe(32), encoding="utf8")
        os.environ["COMPANION_USERS"] = json.dumps(
            {"local": path.read_text(encoding="utf8").strip()}
        )
        print("访问密钥保存在 .local/access.key", flush=True)
    stop = threading.Event()

    def worker():
        while not stop.is_set():
            cycle()
            stop.wait(10)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        uvicorn.run(
            "companion.api:app", host="127.0.0.1", port=args.port, access_log=False
        )
    finally:
        stop.set()
        thread.join(timeout=10)


if __name__ == "__main__":
    main()
