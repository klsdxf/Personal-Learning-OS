"""Exercise both ASGI applications. Only the wire transport is substituted."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient

from companion.api import app
from companion.store import Store, transaction

try:
    from teaching import test_workflow as provider
except ModuleNotFoundError:
    provider = None


@unittest.skipUnless(provider, "Teaching provider not installed in standalone checkout")
class ContractTest(unittest.TestCase):
    def test_delegation_refresh_navigation_and_revocation(self):
        teacher = provider.Workflow()
        self.addCleanup(teacher.doCleanups)
        teacher.setUp()
        self.addCleanup(teacher.tearDown)
        plan = teacher.route()
        teacher.write("plans/" + plan["id"] + "/decision", {"decision": "accept"})
        owner = teacher.state()["owner"]
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "companion.db")
            config = {
                "COMPANION_MODE": "production",
                "TEACHING_ORIGIN": "https://teaching.example",
                "COMPANION_DB": path,
                "COMPANION_USERS": json.dumps({owner: "test"}),
                "TEACHING_GRANTS": "{}",
                "TEACHING_TOKENS": "{}",
            }

            def transport(method, url, **kwargs):
                kwargs.pop("timeout", None)
                return teacher.client.request(method, urlsplit(url).path, **kwargs)

            with (
                patch.dict(os.environ, config),
                patch("companion.teaching.httpx.request", side_effect=transport),
                TestClient(app) as client,
            ):

                def call(method, path, data=None, expected=200):
                    r = client.request(
                        method,
                        "/api/v1/companion/" + path,
                        json=data,
                        headers={
                            "Authorization": "Bearer test",
                            "Idempotency-Key": uuid4().hex,
                        },
                    )
                    self.assertEqual(r.status_code, expected, r.text)
                    return r.json()

                begin = call("POST", "teaching-authorization", {"goal_id": teacher.id})
                params = {
                    k: v[0] for k, v in parse_qs(urlsplit(begin["url"]).query).items()
                }
                grant = teacher.write(teacher.path("authorize"), params)
                callback = {
                    k: v[0]
                    for k, v in parse_qs(urlsplit(grant["redirect"]).query).items()
                }
                call("POST", "teaching-callback", callback)
                call("POST", "teaching-callback", callback, 404)
                with transaction(path) as db:
                    s = Store(db, owner)
                    d = s.get("delegations", teacher.id)
                    s.put("delegations", dict(d, expires=0))
                card = call("GET", "value-cards?goal_id=" + teacher.id)
                self.assertFalse(card["demo"])
                intent = call("POST", "teaching-intents", card["action"])
                dest = call("POST", "teaching-intents/" + intent["id"] + "/confirm", {})
                self.assertEqual(
                    parse_qs(urlsplit(dest["path"]).query)["goal"], [teacher.id]
                )
                export = call("POST", "export", {})
                self.assertNotIn("delegations", export)
                teacher.write(teacher.path("revoke"), {"grant_id": grant["grant_id"]})
                call("GET", "value-cards?goal_id=" + teacher.id, expected=403)
