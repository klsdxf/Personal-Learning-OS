import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

from companion import teaching
from companion.api import app
from companion.events import apply_event
from companion.scheduler import local_due, tick
from companion.store import Store, transaction


class CompanionTest(unittest.TestCase):
    def test_user_budget_and_window_merge(self):
        self.enable(reasons=["appointment", "window"])
        self.prefs(teaching=True, quiet_start=0, quiet_end=0)
        self.book()
        self.book()
        self.book(reason="window", goal_id="g1", local_datetime="2030-01-07T12:00")
        tick(self.db, self.at + timedelta(hours=1))
        messages = self.api("inbox")["items"]
        self.assertEqual(len(messages), 2)
        self.assertEqual(len(messages[0]["covered"]), 1)
        self.book(reason="window", goal_id="g1", local_datetime="2030-01-07T13:00")
        tick(self.db, self.at + timedelta(hours=2))
        self.assertEqual(
            self.api("reminders")["items"][-1]["suppressed_reason"], "DAILY_CAP"
        )
        self.prefs(daily_cap=3, cooldown_hours=48)
        self.book(reason="window", goal_id="g1", local_datetime="2030-01-08T11:00")
        tick(self.db, self.at + timedelta(days=1))
        self.assertEqual(
            self.api("reminders")["items"][-1]["suppressed_reason"], "COOLDOWN"
        )
        self.prefs(weekly_cap=1, cooldown_hours=0)
        self.book(reason="window", goal_id="g1", local_datetime="2030-01-09T11:00")
        tick(self.db, self.at + timedelta(days=2))
        self.assertEqual(
            self.api("reminders")["items"][-1]["suppressed_reason"], "WEEKLY_CAP"
        )

    def test_model_failure_and_sse_reconnect(self):
        from unittest.mock import Mock

        import httpx

        model = Mock(side_effect=httpx.ConnectTimeout("offline"))
        session = self.api("sessions", "POST", {})["id"]
        with (
            patch.dict(
                os.environ,
                {
                    "COMPANION_MODEL_URL": "https://model.invalid",
                    "COMPANION_MODEL_KEY": "test",
                    "COMPANION_MODEL": "test",
                },
            ),
            patch("companion.conversation.httpx.post", model),
        ):
            reply = self.api(
                "sessions/" + session + "/messages", "POST", {"text": "你好"}
            )
        self.assertEqual(model.call_count, 2)
        res = self.client.get(
            "/api/v1/companion/sessions/" + session + "/events",
            headers={"Authorization": "Bearer a", "Last-Event-ID": reply["source"]},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.text.count("event: message"), 1)
        self.assertIn("id: " + reply["id"], res.text)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "test.db")
        env = patch.dict(
            os.environ,
            {
                "COMPANION_MODE": "demo",
                "COMPANION_DB": self.db,
                "COMPANION_USERS": '{"alice":"a","bob":"b"}',
                "COMPANION_MODEL_URL": "",
                "TEACHING_GRANTS": '{"alice":{"g1":"grant1"}}',
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(app)
        self.at = datetime(2030, 1, 7, 3, tzinfo=UTC)

    def api(self, path, method="GET", body=None, user="a", key=None, status=200):
        res = self.client.request(
            method,
            "/api/v1/companion/" + path,
            json=body,
            headers={
                "Authorization": "Bearer " + user,
                "Idempotency-Key": key or uuid4().hex,
            },
        )
        self.assertEqual(res.status_code, status, res.text)
        return res.json()

    def enable(self, channel="inbox", reasons=None):
        p = self.api("settings")
        return self.api(
            "consents",
            "POST",
            {
                "channel": channel,
                "reasons": reasons or ["appointment"],
                "expected_version": p["version"],
            },
        )

    def prefs(self, **fields):
        p = self.api("settings")
        return self.api(
            "settings", "PATCH", dict(fields, expected_version=p["version"])
        )

    def book(self, channel="inbox", **kw):
        return self.api(
            "reminders",
            "POST",
            {"channel": channel, "local_datetime": "2030-01-07T11:00", **kw},
        )

    def test_identity_version_and_idempotency(self):
        self.api("settings", user="wrong", status=401)
        r = self.api("sessions", "POST", {}, key="1")
        self.assertEqual(r, self.api("sessions", "POST", {}, key="1"))
        self.api("sessions", "POST", {"user_id": "alice"}, key="1", status=409)
        self.api("sessions/" + r["id"] + "/messages", user="b", status=404)
        self.api(
            "settings", "PATCH", {"enabled": False, "expected_version": 0}, status=409
        )

    def test_persona_messages_and_memory(self):
        r = self.api("sessions", "POST", {})
        path = "sessions/" + r["id"] + "/messages"
        first = self.api(path, "POST", {"text": "请记住我喜欢简短的回复"}, key="x")
        self.assertEqual(
            first, self.api(path, "POST", {"text": "请记住我喜欢简短的回复"}, key="x")
        )
        m = self.api("memories", "POST", {"text": "简短", "source": first["source"]})
        m = self.api(
            "memories/" + m["id"],
            "PATCH",
            {"expected_version": m["version"], "text": "简洁"},
        )
        self.assertIn("先选一件", self.api(path, "POST", {"text": "嗨"})["text"])
        new = self.api(
            "personas",
            "POST",
            {"name": "青禾", "address": "同学", "style": "温和", "profile": "虚构"},
        )
        self.api(
            "personas/" + new["id"],
            "PATCH",
            {"expected_version": self.api("settings")["version"]},
        )
        second = self.api(path, "POST", {"text": "嗨"})
        self.assertIn("同学", second["text"])
        self.assertNotEqual(first["persona_id"], second["persona_id"])
        self.assertEqual(len(self.api(path)["items"]), 6)
        self.api("memories/" + m["id"], "DELETE", {"expected_version": m["version"]})
        self.assertFalse(self.api("memories")["items"])

    def test_rest_distress_and_pause(self):
        path = "sessions/" + self.api("sessions", "POST", {})["id"] + "/messages"
        for text, intent in [
            ("直接改成绩", "boundary"),
            ("我想休息", "rest"),
            ("不想活了", "support"),
        ]:
            self.assertEqual(intent, self.api(path, "POST", {"text": text})["intent"])
        self.assertTrue(self.api("settings")["pause_until"])
        self.assertFalse(self.api("memories")["items"])
        self.prefs(paused_chat=True)
        self.api(path, "POST", {"text": "嗨"}, status=409)

    def test_facts_and_intents(self):
        self.api("value-cards", status=403)
        self.prefs(teaching=True)
        card = self.api("value-cards")
        self.assertTrue(card["demo"])
        self.assertEqual(card["evidence"][0]["id"], "e1")
        self.api("value-cards?goal_id=other", status=404)
        self.api(
            "teaching-intents",
            "POST",
            card["action"] | {"action": "change_score"},
            status=422,
        )
        intent = self.api("teaching-intents", "POST", card["action"])
        path = "teaching-intents/" + intent["id"] + "/confirm"
        self.assertEqual(self.api(path, "POST", {}, key="ok")["status"], "demo")
        with patch.object(teaching, "summary", return_value={"plan_version": 4}):
            self.api(path, "POST", {}, key="ok", status=409)
        self.prefs(teaching=False)
        self.api(path, "POST", {}, key="ok", status=403)

    def test_summary_variants(self):
        self.prefs(teaching=True)
        with transaction(self.db) as db:
            s = Store(db, "alice")
            base = teaching.summary(s, "g1")
            e = base["recent_progress_evidence"][0]
            for assistance, valid in [
                ("independent", "独立"),
                ("hinted", "提示"),
                ("guided", "指导"),
                ("revealed", "看过答案"),
                ("future", None),
            ]:
                snap = base | {
                    "recent_progress_evidence": [e | {"assistance": assistance}]
                }
                with patch.object(teaching, "summary", return_value=snap):
                    rows = teaching.card(s, "g1")["evidence"]
                    if valid:
                        self.assertIn(valid, rows[0]["text"])
                    else:
                        self.assertFalse(rows)
            for result in ["not_assessed", "insufficient_evidence", "not_passed"]:
                with patch.object(
                    teaching,
                    "summary",
                    return_value=base
                    | {"recent_progress_evidence": [e | {"result": result}]},
                ):
                    self.assertFalse(teaching.card(s, "g1")["evidence"])
            for change in [
                {"activity": "assessing"},
                {"activity": "unknown"},
                {"next_task_id": None},
                {"goal_status": "paused"},
            ]:
                with patch.object(teaching, "summary", return_value=base | change):
                    self.assertIsNone(teaching.card(s, "g1")["action"])

    def test_dst_and_midnight(self):
        for wall, fold in [
            ("2026-03-08T02:30", None),
            ("2026-11-01T01:30", None),
            ("2026-01-01T15:00", 2),
        ]:
            with self.assertRaises(HTTPException):
                local_due(wall, "America/New_York", fold)
        a, b = [local_due("2026-11-01T01:30", "America/New_York", i) for i in (0, 1)]
        self.assertEqual(b - a, timedelta(hours=1))
        self.enable()
        r = self.book(local_datetime="2030-01-07T23:00")
        tick(self.db, datetime.fromisoformat(r["due"]))
        self.assertEqual(
            self.api("reminders")["items"][0]["suppressed_reason"], "QUIET_HOURS"
        )
        tick(self.db, datetime.fromisoformat(r["due"]) + timedelta(hours=10))
        self.assertEqual(len(self.api("inbox")["items"]), 1)

    def test_revoke_expire_reschedule_and_race(self):
        self.api(
            "reminders", "POST", {"local_datetime": "2030-01-07T11:00"}, status=403
        )
        consent = self.enable()
        self.book()
        self.api("consents/inbox", "DELETE", {"expected_version": consent["version"]})
        self.enable()
        r = self.book()
        self.api(
            "reminders/" + r["id"],
            "PATCH",
            {"expected_version": r["version"], "local_datetime": "2030-01-07T12:00"},
        )
        tick(self.db, self.at)
        self.assertFalse(self.api("inbox")["items"])
        with ThreadPoolExecutor(2) as pool:
            list(
                pool.map(
                    lambda _: tick(self.db, self.at + timedelta(hours=1)), range(2)
                )
            )
        self.assertEqual(len(self.api("inbox")["items"]), 1)
        self.book()
        tick(self.db, self.at + timedelta(days=2))
        self.assertEqual(self.api("reminders")["items"][-1]["status"], "expired")

    def test_feedback_and_clear(self):
        self.enable()
        self.book()
        tick(self.db, self.at)
        m = self.api("inbox")["items"][0]
        path = "messages/" + m["id"] + "/feedback"
        f = self.api(path, "POST", {"kind": "too_frequent"})
        self.assertTrue(self.api("settings")["pause_until"])
        self.api(path, "POST", {"kind": "undo", "feedback_id": f["id"]})
        self.assertIsNone(self.api("settings")["pause_until"])
        self.api("export", "POST", {}, key="export")
        self.api(
            "history", "DELETE", {"expected_version": self.api("settings")["version"]}
        )
        self.assertFalse(self.api("export", "POST", {}, key="export")["inbox"])

    def test_external_timeout_not_retried(self):
        with patch.dict(
            os.environ,
            {
                "VERIFIED_EMAILS": '{"alice":"a@example.invalid"}',
                "SMTP_HOST": "smtp.invalid",
                "SMTP_FROM": "b@example.invalid",
            },
        ):
            self.enable("email")
            self.book("email")
            from unittest.mock import Mock

            send = Mock(side_effect=TimeoutError)
            tick(self.db, self.at, send)
            tick(self.db, self.at, send)
            send.assert_called_once()
            self.assertEqual(self.api("inbox")["items"][0]["status"], "unknown")

    def test_events_control_and_replay(self):
        self.enable(reasons=["progress"])
        self.prefs(teaching=True)
        e = {
            "schema_version": 1,
            "user_id": "alice",
            "goal_id": "g1",
            "event_id": "ev1",
            "event_type": "assessment.completed",
            "aggregate_version": 12,
            "payload_ref": "e1",
            "grant_id": "grant1",
            "occurred_at": self.at.isoformat(),
        }
        with transaction(self.db) as db:
            for item in [
                e,
                e,
                e | {"event_id": "older", "aggregate_version": 10},
                e | {"event_id": "copy"},
            ]:
                apply_event(db, item, self.at)
            self.assertEqual(len(Store(db, "alice").all("reminders")), 1)
            apply_event(
                db, e | {"event_id": "rev", "event_type": "consent.revoked"}, self.at
            )
        tick(self.db, self.at)
        self.assertFalse(self.api("inbox")["items"])
