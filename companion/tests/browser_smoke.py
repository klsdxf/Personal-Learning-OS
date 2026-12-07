"""Optional UI acceptance: pip install playwright, then set BROWSER_CHANNEL=msedge or chrome."""

import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

from companion.scheduler import tick


def main():
    with tempfile.TemporaryDirectory() as folder:
        db = str(Path(folder) / "demo.db")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = os.environ | {
            "COMPANION_DB": db,
            "COMPANION_MODE": "demo",
            "COMPANION_USERS": '{"test":"browser-test"}',
        }
        server = subprocess.Popen(
            [sys.executable, "-m", "companion", "--demo", "--port", str(port)], env=env
        )
        try:
            url = f"http://127.0.0.1:{port}"
            for _ in range(80):
                if server.poll() is not None:
                    raise RuntimeError("Server stopped")
                try:
                    with urlopen(url, timeout=1):
                        break
                except OSError:
                    time.sleep(0.2)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    channel=os.getenv("BROWSER_CHANNEL", "msedge")
                )
                page = browser.new_page(viewport={"width": 390, "height": 844})
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(url)
                page.locator("#login input").fill("browser-test")
                page.locator("#login button").click()
                expect(page.locator("#workspace")).to_be_visible()
                page.locator("#speak textarea").fill("我想从哪里开始？")
                page.locator("#speak button").click()
                expect(page.locator("#thread .bubble")).to_have_count(2)
                page.locator("button[data-page=settings]").click()
                page.locator("input[name=teaching]").check()
                page.locator("#prefs button").click()
                expect(page.locator("#prefs button")).to_be_enabled()
                page.locator("#reasons input[value=appointment]").check()
                page.locator("#channels button").click()
                expect(page.locator("#channels button")).to_be_enabled()
                page.locator("button[data-page=plan]").click()
                page.get_by_text("读取当前目标", exact=True).click()
                page.locator("#card button").first.click()
                expect(page.locator("#card")).to_contain_text("证据 e1")
                page.get_by_text("选择这个任务", exact=True).click()
                page.get_by_text("确认进入教学端", exact=True).click()
                expect(page.locator("#status")).to_contain_text("已确认")
                page.locator("button[data-page=inbox]").click()
                tomorrow = (datetime.now(UTC) + timedelta(days=2)).replace(
                    hour=3, minute=0, second=0, microsecond=0
                )
                local = (tomorrow + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M")
                page.locator("#book input").fill(local)
                page.locator("#book button").click()
                expect(page.locator("#bookings")).to_contain_text(local)
                tick(db, tomorrow)
                page.locator("button[data-page=inbox]").click()
                expect(page.locator("#notices")).to_contain_text("你预约的学习时间到了")
                page.reload()
                expect(page.locator("#thread .bubble")).to_have_count(2)
                assert not errors, errors
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                )
                browser.close()
                print("Browser acceptance passed")
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
