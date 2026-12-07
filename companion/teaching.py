"""Read-only teaching contract. Credentials belong to the authenticated subject."""

import base64
import json
import os
import secrets
import time
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

import httpx
from fastapi import HTTPException

from .store import fail

ACTIONS = {"open_task", "open_review", "resume_goal", "request_plan_adjustment"}


def combined():
    return os.getenv("LEARNING_OS_COMBINED") == "1"


def service_client(token):
    if combined():
        from learning_os.transport import TeachingTransport

        return httpx.Client(
            base_url="https://teaching.internal",
            headers={"Authorization": "Bearer " + token},
            transport=TeachingTransport(),
        )
    origin = os.getenv("TEACHING_ORIGIN", "").rstrip("/")
    if not origin.startswith("https://"):
        fail("TEACHING_UNAVAILABLE", 503)
    return httpx.Client(
        base_url=origin, headers={"Authorization": "Bearer " + token}, timeout=4
    )


def demo():
    return os.getenv("COMPANION_MODE", "local") == "demo"


def request(path, token, *, data=None, key=None):
    origin = os.getenv("TEACHING_ORIGIN", "").rstrip("/")
    if not token or (not combined() and not origin.startswith("https://")):
        fail("TEACHING_UNAVAILABLE", 503)
    headers = {"Authorization": "Bearer " + token}
    if key:
        headers["Idempotency-Key"] = key
    try:
        if combined():
            with service_client(token) as client:
                res = client.request(
                    "POST" if data is not None else "GET",
                    path,
                    headers=headers,
                    json=data,
                )
        else:
            res = httpx.request(
                "POST" if data is not None else "GET",
                origin + path,
                headers=headers,
                json=data,
                timeout=4,
            )
        if res.status_code != 200:
            fail(
                {403: "SCOPE_REVOKED", 409: "STALE_PLAN", 410: "DELETED"}.get(
                    res.status_code, "TEACHING_UNAVAILABLE"
                ),
                res.status_code
                if res.status_code in (401, 403, 404, 409, 410, 429)
                else 503,
            )
        return res.json()
    except (httpx.HTTPError, ValueError):
        fail("TEACHING_UNAVAILABLE", 503)


def begin(store, goal):
    origin = "" if combined() else os.getenv("TEACHING_ORIGIN", "").rstrip("/")
    callback = os.getenv("COMPANION_CALLBACK", "")
    if (
        (
            not combined()
            and (
                not origin.startswith("https://") or not callback.startswith("https://")
            )
        )
        or (combined() and callback != "/companion/callback")
        or not os.getenv("COMPANION_CLIENT_SECRET")
    ):
        fail("TEACHING_UNAVAILABLE", 503)
    state = secrets.token_urlsafe(32)
    store.put("oauth", {"id": state, "goal_id": goal, "expires": time.time() + 600})
    query = urlencode(
        {
            "client_id": "companion",
            "scope": "summary:read intent:resolve",
            "redirect_uri": callback,
            "state": state,
            "goal_id": goal,
        }
    )
    return {"url": origin + "/settings/integrations/companion?" + query}


def exchange(store, goal, body):
    result = request(
        "/integration/v1/token", os.getenv("COMPANION_CLIENT_SECRET"), data=body
    )
    try:
        # This token came directly from the authenticated HTTPS token endpoint.
        token = result["access_token"]
        claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
        if (
            claims["sub"] != store.owner
            or claims["aud"] != "teaching"
            or claims["client_id"] != "companion"
        ):
            fail("SUBJECT_MISMATCH", 403)
        request("/integration/v1/goals/" + quote(goal, safe="") + "/summary", token)
        return store.put(
            "delegations",
            {
                "id": goal,
                "grant": claims["grant_id"],
                "token": token,
                "refresh": result["refresh_token"],
                "expires": claims["exp"],
            },
        )
    except (KeyError, ValueError, IndexError, TypeError):
        fail("INVALID_TOKEN_RESPONSE", 502)


def finish(store, state, code):
    oauth = store.get("oauth", state)
    if oauth["expires"] < time.time():
        fail("STATE_EXPIRED", 410)
    exchange(
        store,
        oauth["goal_id"],
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": os.environ["COMPANION_CALLBACK"],
        },
    )
    store.remove("oauth", state)
    p = store.settings()
    return dict(
        store.put("settings", dict(p, teaching=True)),
        authorized_goal_id=oauth["goal_id"],
    )


def grants(store):
    interactive = {d["id"]: d["grant"] for d in store.all("delegations")}
    if combined():
        return interactive
    return (
        json.loads(os.getenv("TEACHING_GRANTS", "{}")).get(store.owner, {})
        | interactive
    )


def delegated(store, goal, path, **kwargs):
    entry = next((d for d in store.all("delegations") if d["id"] == goal), None)
    if not entry:
        if combined():
            fail("SCOPE_REVOKED", 403)
        return request(
            path,
            json.loads(os.getenv("TEACHING_TOKENS", "{}")).get(store.owner),
            **kwargs,
        )
    if entry["expires"] > time.time() + 15:
        try:
            return request(path, entry["token"], **kwargs)
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
    entry = exchange(
        store, goal, {"grant_type": "refresh_token", "refresh_token": entry["refresh"]}
    )
    return request(path, entry["token"], **kwargs)


def summary(store, goal):
    if not store.settings()["teaching"]:
        fail("SCOPE_REVOKED", 403)
    if demo():
        if goal != "g1":
            fail("NOT_FOUND", 404)
        data = json.loads(
            Path(__file__).with_name("demo.json").read_text(encoding="utf8")
        )
    else:
        allowed = grants(store)
        revoked = {x["id"] for x in store.all("revocations")}
        if not allowed.get(goal) or any(
            json.dumps([scope, allowed[goal]]) in revoked for scope in (goal, None)
        ):
            fail("SCOPE_REVOKED", 403)
        data = delegated(
            store, goal, "/integration/v1/goals/" + quote(goal, safe="") + "/summary"
        )
    if (
        not isinstance(data, dict)
        or data.get("goal_id") != goal
        or not isinstance(data.get("plan_version"), int)
    ):
        fail("INVALID_SUMMARY", 503)
    deleted = {r["id"] for r in store.all("deleted_refs")}
    if deleted:
        grant = grants(store).get(goal)
        data["recent_progress_evidence"] = [
            e
            for e in data.get("recent_progress_evidence", [])
            if json.dumps([goal, grant, e.get("evidence_id")]) not in deleted
        ]
    return data


def card(store, goal):
    s = summary(store, goal)
    evidence = []
    for e in s.get("recent_progress_evidence", []):
        assistance = {
            "independent": "独立",
            "hinted": "有提示",
            "guided": "有指导",
            "revealed": "看过答案",
        }.get(e.get("assistance"))
        if (
            e.get("result") == "passed"
            and assistance
            and e.get("level") in ("L1", "L2", "L3", "L4")
            and e.get("evidence_id")
        ):
            evidence.append(
                {
                    "id": e["evidence_id"],
                    "text": f"{e['label']} · {e['level']} · {assistance}通过",
                }
            )
    action = None
    if (
        s.get("goal_status") == "active"
        and s.get("next_task_id")
        and s.get("activity") == "idle"
    ):
        action = {
            "action": "open_task",
            "goal_id": goal,
            "target_id": s["next_task_id"],
            "plan_version": s["plan_version"],
        }
    return {
        "goal": s["goal_title"],
        "version": s["summary_version"],
        "evidence": evidence,
        "benefit": ("用一个短练习推进「" + s["next_task_title"] + "」")
        if action
        else "可以回顾这一轮遇到的问题。",
        "action": action,
        "demo": demo(),
    }


def resolve(store, intent):
    s = summary(store, intent["goal_id"])
    if s["plan_version"] != intent["plan_version"]:
        fail("STALE_PLAN", 409)
    if intent["action"] == "open_task" and (
        s["goal_status"] != "active" or intent["target_id"] != s["next_task_id"]
    ):
        fail("STALE_TASK", 409)
    if demo():
        return {"status": "demo", "path": None, "plan_version": s["plan_version"]}
    fields = {k: intent[k] for k in ("action", "goal_id", "target_id", "plan_version")}
    result = delegated(
        store,
        intent["goal_id"],
        "/integration/v1/intents/resolve",
        data=dict(fields, intent_id=intent["id"]),
        key=intent["id"],
    )
    path = result.get("path", "")
    if (
        result.get("status") != "ready"
        or result.get("plan_version") != s["plan_version"]
        or not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
        or any(ord(c) < 32 for c in path)
        or urlsplit(path).netloc
    ):
        fail("INVALID_DESTINATION", 502)
    origin = "" if combined() else os.environ["TEACHING_ORIGIN"].rstrip("/")
    return {"status": "ready", "path": origin + path}
