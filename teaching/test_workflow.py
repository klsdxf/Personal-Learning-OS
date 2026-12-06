"""Public HTTP entry points with a real transaction per command and an independent worker."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4
from urllib.parse import urlsplit, parse_qs

from fastapi.testclient import TestClient
from teaching import course, worker
from teaching.api import app
from teaching.db import init, tx


class Workflow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = patch.dict(
            os.environ,
            {
                "LEARNING_DB": self.tmp.name + "/case.sqlite",
                "TEACHING_TOKEN_SECRET": "s" * 32,
                "COMPANION_EVENT_SECRET": "e" * 32,
                "COMPANION_CLIENT_SECRET": "c" * 32,
                "COMPANION_CALLBACK": "https://companion.example/callback",
            },
        )
        config.start()
        self.addCleanup(config.stop)
        init()
        self.client = TestClient(app)
        self.login = "learner-" + uuid4().hex
        self.credentials = {"login": self.login, "password": "study-123456"}
        self.call("auth/register", self.credentials)
        self.g = self.call("goals", {"objective": "独立编写条件路由"})
        self.id = self.g["id"]

    def tearDown(self):
        with tx(True) as db:
            db.sql("DELETE FROM account WHERE login=?", self.login)
        self.client.close()

    def call(self, path, data, key=None, status=200, method="POST"):
        r = self.client.request(
            method,
            "/api/v1/" + path,
            json=data,
            headers={"Idempotency-Key": key or uuid4().hex},
        )
        self.assertIn(
            r.status_code, (status, 201, 202) if status == 200 else (status,), r.text
        )
        return r.json()

    def state(self):
        return self.client.get("/api/v1/goals/" + self.id).json()

    def write(self, path, data=None, **kwargs):
        return self.call(
            path,
            {"expected_version": self.state()["version"], **(data or {})},
            **kwargs,
        )

    def path(self, suffix):
        return "goals/" + self.id + "/" + suffix

    def route(self):
        p = self.write(self.path("profiles"))
        self.assertEqual(p["fields"]["level"]["source"], "unknown")
        self.write("profiles/" + p["id"] + "/decision", {"decision": "accept"})
        return self.write(self.path("plans"))

    def run_task(self):
        plan = self.route()
        self.write("plans/" + plan["id"] + "/decision", {"decision": "accept"})
        return self.write("tasks/" + plan["tasks"][0]["id"] + "/runs")

    def action(self, r, act, p=None):
        return self.call(
            "runs/" + r["id"] + "/actions",
            {
                "expected_version": r["version"],
                "wait_id": r["wait_id"],
                "action": act,
                "payload": p or {},
            },
        )

    def answer(self, r):
        a = self.client.get("/api/v1/attempts/" + r["attempt_id"]).json()
        q = a["question"]
        return " ".join(course.labels(q["threshold"], q["two"], q["inputs"]))

    def test_resume_assess_review_privacy(self):
        r = self.action(self.run_task(), "assess")
        r = self.action(r, "reveal")
        r = self.action(r, "pause")
        self.call("auth/logout", {})
        self.call("auth/login", self.credentials)
        r = self.action(self.state()["runs"][0], "resume")
        data = {
            "wait_id": r["wait_id"],
            "expected_version": r["version"],
            "action": "submit",
            "payload": {"answer": self.answer(r)},
        }
        path = "runs/" + r["id"] + "/actions"
        report = self.call(path, data, "submit")
        self.assertEqual(report, self.call(path, data, "submit"))
        self.call(path, {**data, "action": "end"}, "submit", status=409)
        self.assertFalse(self.state()["attempts"][0]["result"]["demonstrated"])
        r = self.action(report, "assess")
        r = self.action(r, "submit", {"answer": self.answer(r)})
        self.assertTrue(self.state()["attempts"][1]["result"]["demonstrated"])
        original = self.state()["attempts"][1]["result"]
        self.action(r, "end")
        with patch.object(
            worker, "review", side_effect=ValueError("synthetic failure")
        ):
            worker.tick()
        self.assertEqual(original, self.state()["attempts"][1]["result"])
        self.call("jobs/" + self.state()["runs"][0]["review_job"] + "/retry", {})
        self.assertTrue(worker.tick())
        g = self.state()
        self.assertEqual(len(g["reviews"][0]["sections"]), 3)
        self.write("memories/" + g["memories"][0]["id"], method="DELETE")
        second = self.write("tasks/" + g["plans"][0]["tasks"][1]["id"] + "/runs")
        self.action(second, "skip")
        worker.tick()
        self.assertEqual(len(self.state()["reviews"]), 2)
        export_job = self.call("exports", {})
        worker.tick()
        exported = self.client.get("/api/v1/jobs/" + export_job["job_id"]).json()[
            "data"
        ]
        self.assertEqual(exported["goals"][0]["id"], self.id)
        self.assertNotIn("password", str(exported))
        self.call("auth/logout", {})
        self.call("auth/register", {"login": uuid4().hex, "password": "other-123456"})
        self.assertEqual(self.client.get("/api/v1/goals/" + self.id).status_code, 404)
        self.call("runs/" + r["id"] + "/actions", {}, status=404)
        self.call("account", {}, method="DELETE")
        self.call("auth/login", self.credentials)
        self.write("goals/" + self.id, method="DELETE")
        self.assertEqual(self.client.get("/api/v1/goals/" + self.id).status_code, 404)
        worker.tick()
        self.assertEqual(
            self.client.get("/api/v1/attempts/" + r["attempt_id"]).status_code, 404
        )

    def test_concurrent_decision(self):
        p = self.route()
        url = "/api/v1/plans/" + p["id"] + "/decision"
        data = {"decision": "accept", "expected_version": self.state()["version"]}

        def send(_):
            return self.client.post(
                url, json=data, headers={"Idempotency-Key": uuid4().hex}
            ).status_code

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(send, range(2))), [200, 409])
        self.assertEqual(self.state()["active_plan_id"], p["id"])

    def test_extensions(self):
        r = self.run_task()
        self.write(
            "concept-edges",
            {
                "goal_id": self.id,
                "from": "单阈值判断",
                "to": "区间判断",
                "kind": "required",
            },
        )
        self.write(
            "concept-edges",
            {
                "goal_id": self.id,
                "from": "区间判断",
                "to": "单阈值判断",
                "kind": "required",
            },
            status=422,
        )
        doc = self.write(
            "documents",
            {"goal_id": self.id, "text": "样例资料。边界值也是输入。", "title": "笔记"},
        )
        worker.tick()
        hits = self.client.get(
            "/api/v1/" + self.path("search"), params={"q": "边界"}
        ).json()
        self.assertEqual(hits[0]["document_id"], doc["id"])
        self.write("documents/" + doc["id"], method="DELETE")
        self.assertEqual(
            self.client.get(
                "/api/v1/" + self.path("search"), params={"q": "边界"}
            ).json(),
            [],
        )
        self.write(self.path("strategies"), {"strategy": "错题补救"})
        r = self.action(r, "assess")
        r = self.action(r, "submit", {"answer": self.answer(r)})
        schedule = self.state()["schedules"][0]
        self.write(
            "schedules/" + schedule["id"],
            {"due_at": "2001-01-01T00:00:00+00:00"},
            method="PATCH",
        )
        worker.due()
        worker.due()
        self.assertEqual(
            sum(e["type"] == "review.due" for e in self.state()["history"]), 1
        )
        r = self.action(r, "assess")
        r = self.action(r, "submit", {"answer": self.answer(r)})
        self.assertFalse(self.state()["schedules"][0]["retained"])
        with patch("teaching.learning.now", return_value="2099-01-01T00:00:00+00:00"):
            r = self.action(r, "assess")
            self.action(r, "submit", {"answer": self.answer(r)})
        self.assertTrue(self.state()["schedules"][0]["retained"])
        stats = self.client.get("/api/v1/" + self.path("analytics")).json()
        self.assertEqual(stats["retention"], {"retained": 1, "tested": 1})
        with patch.dict(os.environ, {"TEACHING_FEATURES": ""}):
            self.assertEqual(
                self.client.get("/api/v1/" + self.path("analytics")).status_code, 404
            )
            self.assertEqual(self.state()["attempts"][-1]["result"]["status"], "passed")

    def test_integration(self):
        p = self.route()
        grant = self.write(
            self.path("authorize"),
            {
                "redirect_uri": os.environ["COMPANION_CALLBACK"],
                "state": "test-state",
                "client_id": "companion",
                "scope": "summary:read intent:resolve",
            },
        )
        code = parse_qs(urlsplit(grant["redirect"]).query)["code"][0]
        credentials = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": os.environ["COMPANION_CALLBACK"],
        }
        token = self.client.post(
            "/integration/v1/token",
            json=credentials,
            headers={"Authorization": "Bearer " + "c" * 32},
        )
        self.assertEqual(token.status_code, 200, token.text)
        headers = {"Authorization": "Bearer " + token.json()["access_token"]}
        url = "/integration/v1/goals/" + self.id + "/summary"
        self.write("plans/" + p["id"] + "/decision", {"decision": "accept"})
        summary = self.client.get(url, headers=headers).json()
        self.assertEqual(summary["next_task_id"], p["tasks"][0]["id"])
        intent = {
            "goal_id": self.id,
            "target_id": summary["next_task_id"],
            "plan_version": 1,
            "action": "open_task",
        }
        dest = self.client.post(
            "/integration/v1/intents/resolve",
            json=intent,
            headers={**headers, "Idempotency-Key": "open"},
        )
        self.assertEqual(dest.status_code, 200, dest.text)
        self.write(self.path("revoke"), {"grant_id": grant["grant_id"]})
        self.assertEqual(self.client.get(url, headers=headers).status_code, 403)
        events = self.client.get(
            "/integration/v1/events", headers={"Authorization": "Bearer " + "e" * 32}
        ).json()
        self.assertIn("consent.revoked", [e["event_type"] for e in events["events"]])

    def test_rubric_counterexamples(self):
        task = {"key": "branch-1"}
        for _ in range(30):
            q = course.problem(task)
            a = {"id": "a", "question": q, "assistance": "independent"}
            answer = course.labels(q["threshold"], True, q["inputs"])
            self.assertTrue(course.grade(a, " ".join(answer), "")["demonstrated"])
            self.assertEqual(
                course.grade(a, "?", "")["status"], "insufficient_evidence"
            )
            answer[0] = "?"
            self.assertEqual(
                course.grade(a, " ".join(answer), "")["status"], "not_passed"
            )
        calls = []

        def bad(*args, **kwargs):
            calls.append(True)
            return {}

        from fastapi import HTTPException

        with self.assertRaises(HTTPException):
            course.lesson(task, bad)
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
