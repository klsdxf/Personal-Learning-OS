"""Opt-in browser acceptance on a disposable database and a built web bundle."""

import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.request import urlopen


@unittest.skipUnless(
    os.getenv("TEACHING_BROWSER_TEST") == "1", "enable after building web"
)
class BrowserAcceptance(unittest.TestCase):
    def test_account_plan_submission_and_second_device(self):
        from playwright.sync_api import sync_playwright, expect

        with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
            import secrets

            for _ in range(20):
                try:
                    sock.bind(("127.0.0.1", 20000 + secrets.randbelow(20000)))
                    break
                except OSError:
                    continue
            else:
                self.fail("No free browser test port")
            port = sock.getsockname()[1]
            sock.close()
            origin = f"http://127.0.0.1:{port}"
            env = {**os.environ, "LEARNING_DB": str(Path(tmp) / "browser.db")}
            env.pop("DATABASE_URL", None)
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "teaching.api:app",
                    "--port",
                    str(port),
                ],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(50):
                    try:
                        with urlopen(origin + "/health", timeout=1):
                            break
                    except OSError:
                        time.sleep(0.2)
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(
                        channel=os.getenv("TEACHING_BROWSER_CHANNEL") or None,
                        headless=True,
                    )
                    page = browser.new_page()

                    def auth(register):
                        page.goto(origin)
                        page.get_by_label("账户", exact=True).fill("browser-learner")
                        page.get_by_label("密码").fill("browser-secret")
                        page.get_by_label("账户操作").select_option(
                            "register" if register else "login"
                        )
                        page.get_by_role("button", name="继续", exact=True).click()

                    auth(True)
                    page.get_by_label("希望用条件路由解决什么问题？").fill(
                        "独立完成温度报警路由"
                    )
                    page.get_by_role("button", name="创建目标").click()
                    for step in (
                        "生成画像草案",
                        "确认画像",
                        "生成学习路线",
                        "确认路线",
                        "开始任务",
                    ):
                        page.get_by_role("button", name=step, exact=True).first.click()
                    page.get_by_text("案例审核记录").click()
                    expect(
                        page.get_by_text("审核版本 routing-review-2")
                    ).to_be_visible()
                    page.get_by_role("button", name="扩展", exact=True).click()
                    page.get_by_label("预览策略").select_option("错题补救")
                    page.get_by_role("button", name="保留当前策略").click()
                    expect(page.get_by_label("预览策略")).to_have_value("案例优先")
                    expect(page.get_by_text("当前策略 · 案例优先")).to_be_visible()
                    page.get_by_label("预览策略").select_option("错题补救")
                    page.get_by_role("button", name="应用策略").click()
                    expect(page.get_by_text("当前策略 · 错题补救")).to_be_visible()
                    page.get_by_role("button", name="撤回上次切换").click()
                    expect(page.get_by_text("当前策略 · 案例优先")).to_be_visible()
                    page.get_by_label("资料标题").fill("校准说明")
                    page.get_by_label("正文", exact=True).fill("校准温度为 24 度。")
                    page.get_by_role("button", name="保存资料").click()
                    expect(page.get_by_text("校准说明 · queued")).to_be_visible()
                    subprocess.run(
                        [
                            sys.executable,
                            "-c",
                            "from teaching.worker import tick; assert tick()",
                        ],
                        env=env,
                        check=True,
                        timeout=20,
                    )
                    page.get_by_role("button", name="工作台", exact=True).click()
                    page.get_by_label("关于当前案例的问题").fill("校准温度是多少？")
                    page.get_by_label("引用此目标的资料").check()
                    page.get_by_role("button", name="提问", exact=True).click()
                    page.get_by_text("查看引用原文").click()
                    expect(
                        page.get_by_text("校准温度为 24 度。", exact=True)
                    ).to_be_visible()
                    page.get_by_role("button", name="开始验收", exact=True).click()
                    expect(page.get_by_label("三个分支标签")).to_be_visible()
                    prompt = (
                        page.locator("article").filter(has_text="报警分支").inner_text()
                    )
                    threshold = int(re.search(r"低于 (\d+)", prompt)[1])
                    values = [
                        int(i) for i in re.search(r"\[([^\]]+)\]", prompt)[1].split(",")
                    ]
                    page.get_by_label("三个分支标签").fill(
                        " ".join("低" if x < threshold else "高" for x in values)
                    )
                    page.get_by_role("button", name="提交答案").click()
                    expect(
                        page.get_by_role("heading", name="通过 · 100 分")
                    ).to_be_visible()
                    page.close()
                    page = browser.new_page(viewport={"width": 390, "height": 844})
                    auth(False)
                    page.get_by_role(
                        "button", name=re.compile("独立完成温度报警路由")
                    ).click()
                    expect(
                        page.get_by_role("heading", name="通过 · 100 分")
                    ).to_be_visible()
                    self.assertTrue(
                        page.evaluate(
                            "document.documentElement.scrollWidth <= innerWidth"
                        )
                    )
                    page.get_by_role("button", name="结束本轮").click()
                    expect(page.get_by_role("heading", name="当前路线")).to_be_visible()
                    from urllib.parse import urlencode

                    gid = page.evaluate("localStorage.getItem('goal')")
                    goal = page.request.get(origin + "/api/v1/goals/" + gid).json()
                    schedule = goal["schedules"][0]["id"]
                    query = urlencode(
                        {
                            "goal": gid,
                            "plan_version": goal["plan_version"],
                            "target": schedule,
                            "tab": "扩展",
                        }
                    )
                    page.goto(origin + "/?" + query)
                    expect(page.locator("#learning-" + schedule)).to_be_focused()
                    page.get_by_role("button", name="工作台", exact=True).click()
                    page.locator("article").filter(
                        has_text="区间判断的条件路由"
                    ).get_by_role("button", name="开始任务").click()
                    page.get_by_text("查看本轮引用的验收记录").click()
                    expect(
                        page.get_by_role("heading", name="通过 · 100 分")
                    ).to_be_visible()
                    page.get_by_role("button", name="开始验收").click()
                    page.get_by_role("button", name="查看解答").click()
                    expect(page.get_by_label("三个分支标签")).to_be_visible()
                    prompt = (
                        page.locator("article").filter(has_text="报警分支").inner_text()
                    )
                    threshold = int(re.search(r"低于 (\d+)", prompt)[1])
                    values = [
                        int(i) for i in re.search(r"\[([^\]]+)\]", prompt)[1].split(",")
                    ]
                    page.get_by_label("三个分支标签").fill(
                        " ".join(
                            "低"
                            if x < threshold
                            else "中"
                            if x <= threshold + 5
                            else "高"
                            for x in values
                        )
                    )
                    page.get_by_role("button", name="提交答案").click()
                    expect(
                        page.locator("article").filter(has_text="已看答案")
                    ).to_be_visible()
                    page.get_by_role("button", name="档案", exact=True).click()
                    expect(
                        page.get_by_role("heading", name="通过 · 100 分")
                    ).to_have_count(2)
                    browser.close()
            finally:
                proc.terminate()
                proc.wait(timeout=10)
