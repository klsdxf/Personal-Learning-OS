"""Browser acceptance for the combined deployment with two disposable stores."""

from contextlib import closing
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import urlopen
from uuid import uuid4

from teaching.test_https import port


@unittest.skipUnless(
    os.getenv("TEACHING_BROWSER_TEST") == "1", "requires built web and browser"
)
class CombinedAcceptance(unittest.TestCase):
    def test_goal_handoff_consent_progress_and_revocation(self):
        from playwright.sync_api import expect, sync_playwright

        with tempfile.TemporaryDirectory() as folder:
            companion_db = str(Path(folder) / "companion.db")
            secret = secrets.token_urlsafe(40)
            env = dict(
                os.environ,
                LEARNING_OS_COMBINED="1",
                COMPANION_MODE="production",
                DATABASE_URL="",
                LEARNING_DB=str(Path(folder) / "teaching.db"),
                COMPANION_DB=companion_db,
                COOKIE_SECURE="0",
                COMPANION_CALLBACK="/companion/callback",
                COMPANION_USERS="{}",
                TEACHING_GRANTS="{}",
                TEACHING_TOKENS="{}",
                COMPANION_EVENT_SECRET=secret,
                TEACHING_CONSUMER_TOKEN=secret,
                TEACHING_TOKEN_SECRET=secrets.token_urlsafe(40),
                COMPANION_CLIENT_SECRET=secrets.token_urlsafe(40),
            )
            server_port = port()
            origin = f"http://127.0.0.1:{server_port}"
            server = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "learning_os.app:app",
                    "--port",
                    str(server_port),
                    "--no-access-log",
                    "--log-level",
                    "warning",
                ],
                env=env,
            )

            def worker(command):
                subprocess.run(
                    [sys.executable, "-c", command], env=env, check=True, timeout=30
                )

            def count(kind):
                with closing(sqlite3.connect(companion_db)) as db:
                    return db.execute(
                        "SELECT COUNT(*) FROM records WHERE kind=?", (kind,)
                    ).fetchone()[0]

            try:
                for _ in range(60):
                    try:
                        with urlopen(origin + "/health", timeout=1):
                            break
                    except OSError:
                        if server.poll() is not None:
                            self.fail("Combined API exited before readiness")
                        time.sleep(0.2)
                else:
                    self.fail("Combined API failed readiness")

                with sync_playwright() as pw:
                    browser = pw.chromium.launch(
                        channel=os.getenv("TEACHING_BROWSER_CHANNEL") or None
                    )
                    page = browser.new_page()
                    base = origin + "/api/v1/companion/"
                    self.assertEqual(page.request.get(base + "settings").status, 401)
                    page.goto(origin + "/companion")
                    expect(
                        page.get_by_role("heading", name="进入研习室")
                    ).to_be_visible()
                    page.get_by_label("账户", exact=True).fill("joint-learner")
                    page.get_by_label("密码").fill("joint-test-password")
                    page.get_by_label("账户操作").select_option("register")
                    page.get_by_role("button", name="继续", exact=True).click()
                    studio = page.get_by_role("link", name="返回教学工作台")
                    expect(studio).to_be_visible()
                    page.get_by_role("button", name="目标卡", exact=True).click()
                    expect(
                        page.get_by_text("请先在教学工作台", exact=False)
                    ).to_be_visible()
                    studio.click()
                    title = "验证搭子与温度报警课程进度同步"
                    page.get_by_label("希望用条件路由解决什么问题？").fill(title)
                    page.get_by_role("button", name="创建目标").click()
                    for label in (
                        "生成画像草案",
                        "确认画像",
                        "生成学习路线",
                        "确认路线",
                    ):
                        page.get_by_role("button", name=label, exact=True).click()
                    gid = page.evaluate("localStorage.getItem('goal')")
                    card = base + "value-cards?goal_id=" + gid
                    page.get_by_role("link", name="学习搭子").click()
                    self.assertEqual(page.request.get(card).status, 403)
                    authorize = page.get_by_role("button", name="前往教学端授权")
                    authorize.click()
                    page.get_by_role("link", name="暂不授权，返回搭子").click()
                    self.assertEqual(page.request.get(card).status, 403)
                    authorize.click()
                    page.get_by_role("button", name="授权此目标并返回").click()
                    expect(
                        page.locator("#card").get_by_role("heading", name=title)
                    ).to_be_visible()
                    response = page.request.get(card)
                    self.assertEqual(response.status, 200, response.text())
                    self.assertFalse(response.json()["demo"])
                    select = page.get_by_role("button", name="选择这个任务")
                    select.click()
                    page.get_by_role("button", name="确认进入教学端").click()
                    expect(page.get_by_role("heading", name=title)).to_be_visible()
                    worker("from companion.events import poll; poll()")
                    page.get_by_role(
                        "button", name="开始任务", exact=True
                    ).first.click()
                    page.get_by_role("button", name="开始验收", exact=True).click()
                    prompt = (
                        page.locator("article")
                        .filter(has=page.get_by_label("本地运行截图（自报证据）"))
                        .inner_text()
                    )
                    threshold = int(re.search(r"低于 (\d+)", prompt)[1])
                    values = map(int, re.search(r"\[([^\]]+)\]", prompt)[1].split(","))
                    page.get_by_label("三个分支标签").fill(
                        " ".join("低" if v < threshold else "高" for v in values)
                    )
                    page.get_by_role("button", name="提交答案").click()
                    expect(
                        page.get_by_role("heading", name="通过 · 100 分")
                    ).to_be_visible()
                    page.get_by_role("link", name="学习搭子").click()
                    expect(
                        page.get_by_role("button", name=re.compile("独立通过"))
                    ).to_be_visible()
                    worker("from companion.events import poll; poll()")
                    seen = count("seen_events")
                    self.assertGreater(seen, 0)
                    worker("from companion.events import poll; poll()")
                    self.assertEqual(count("seen_events"), seen)
                    other = browser.new_context()
                    self.assertTrue(
                        other.request.post(
                            origin + "/api/v1/auth/register",
                            data={
                                "login": "other-learner",
                                "password": "other-password",
                            },
                        ).ok
                    )
                    self.assertEqual(other.request.get(card).status, 403)
                    other.close()
                    self.assertEqual(
                        page.request.post(
                            base + "teaching-authorization",
                            data={"goal_id": gid},
                            headers={
                                "Origin": "https://elsewhere.invalid",
                                "Idempotency-Key": str(uuid4()),
                            },
                        ).status,
                        403,
                    )
                    studio.click()
                    page.get_by_role("button", name="设置", exact=True).click()
                    page.get_by_role("button", name="查看有效授权").click()
                    page.get_by_role("button", name="撤销授权").click()
                    expect(page.get_by_role("button", name="撤销授权")).to_have_count(0)
                    self.assertEqual(page.request.get(card).status, 403)
                    page.get_by_role("link", name="学习搭子").click()
                    expect(page.locator("#workspace")).to_be_visible()
                    page.get_by_role("button", name="角色与设置").click()
                    page.get_by_role("button", name="退出", exact=True).click()
                    expect(
                        page.get_by_role("heading", name="进入研习室")
                    ).to_be_visible()
                    self.assertEqual(page.request.get(base + "settings").status, 401)
                    page.goto(origin + "/companion/?goal_id=" + gid)
                    page.get_by_label("账户", exact=True).fill("joint-learner")
                    page.get_by_label("密码").fill("joint-test-password")
                    page.get_by_role("button", name="继续", exact=True).click()
                    expect(authorize).to_be_visible()
                    self.assertIn(gid, page.url)
                    self.assertTrue(
                        page.request.delete(
                            origin + "/api/v1/account",
                            data={},
                            headers={"Idempotency-Key": str(uuid4())},
                        ).ok
                    )
                    worker(
                        "from learning_os.worker import purge_deleted_accounts; purge_deleted_accounts()"
                    )
                    self.assertEqual(count("delegations"), 0)
                    self.assertEqual(page.request.get(base + "settings").status, 401)
                    browser.close()
            finally:
                server.terminate()
                server.wait(timeout=10)
