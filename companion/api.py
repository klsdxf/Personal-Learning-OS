import json
import os
import secrets
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import teaching
from .conversation import dialogue
from .scheduler import REASONS, email_available, local_due, schedule, zone
from .store import Store, database, fail, now, transaction, uid, version

app = FastAPI(title="学习搭子", version="1.0")
PREFIX = "/api/v1/companion"


def identity(authorization: str = Header(default="")):
    if authorization.startswith("Bearer "):
        raw = authorization[7:].encode()
        for owner, token in json.loads(os.getenv("COMPANION_USERS", "{}")).items():
            if token and secrets.compare_digest(raw, token.encode()):
                return owner
    fail("UNAUTHORIZED", 401)


@app.exception_handler(HTTPException)
async def errors(request, exc):
    return JSONResponse(
        {
            "code": exc.detail,
            "retryable": exc.status_code in (429, 503),
            "trace_id": uid(),
        },
        status_code=exc.status_code,
    )


def string(data, k, n=200):
    v = data.get(k)
    if not isinstance(v, str) or not 0 < len(v.strip()) <= n:
        fail("INVALID_" + k.upper())
    return v.strip()


def pause_today(store, p):
    tz = zone(p["tzid"])
    tomorrow = now().astimezone(tz).date() + timedelta(days=1)
    p["pause_until"] = (
        datetime.combine(tomorrow, time.min, tz).astimezone(UTC).isoformat()
    )
    return store.put("settings", p)


def update_settings(store, p, data):
    version(p, data)
    for k in data.keys() - {"expected_version"}:
        v = data[k]
        if k in ("teaching", "enabled", "paused_chat"):
            if type(v) != bool:
                fail("INVALID_SETTING")
        elif k == "tzid":
            zone(v)
            if v != p[k]:
                for r in store.all("reminders"):
                    if r["status"] == "scheduled" and r["reason"] in (
                        "appointment",
                        "restore",
                        "window",
                    ):
                        due = local_due(r["local_datetime"], v, r["fold"])
                        store.put(
                            "reminders",
                            dict(
                                r,
                                tzid=v,
                                due=due.isoformat(),
                                generation=r["generation"] + 1,
                                expires=(due + timedelta(hours=24)).isoformat(),
                            ),
                        )
        elif k in (
            "daily_cap",
            "weekly_cap",
            "total_cap",
            "cooldown_hours",
            "quiet_start",
            "quiet_end",
        ):
            if type(v) != int or not 0 <= v <= (23 if k.startswith("quiet_") else 168):
                fail("INVALID_LIMIT")
        elif k == "pause_until":
            if v is not None:
                try:
                    dt = datetime.fromisoformat(v)
                    if dt.tzinfo is None:
                        fail("OFFSET_REQUIRED")
                    v = dt.astimezone(UTC).isoformat()
                except (TypeError, ValueError):
                    fail("INVALID_DATE")
        else:
            fail("INVALID_SETTING")
        if k == "teaching" and v != p[k]:
            p["grant"] = uid()
        p[k] = v
    return store.put("settings", p)


def read(s, route, query):
    p = s.settings()
    if route in ("settings", "notification-policy"):
        return dict(p, demo=teaching.demo(), email_available=email_available(s.owner))
    if route == "value-cards":
        return teaching.card(s, query.get("goal_id", "g1"))
    bits = route.split("/")
    if len(bits) == 2 and bits[0] == "evidence":
        snap = teaching.summary(s, query.get("goal_id", "g1"))
        for e in snap.get("recent_progress_evidence", []):
            if e["evidence_id"] == bits[1]:
                return {
                    k: e.get(k)
                    for k in (
                        "evidence_id",
                        "task_id",
                        "result",
                        "assistance",
                        "level",
                        "label",
                    )
                }
        fail("NOT_FOUND", 404)
    if len(bits) == 3 and bits[0] == "sessions" and bits[2] == "messages":
        s.get("sessions", bits[1])
        rows = [m for m in s.all("messages") if m["session_id"] == bits[1]]
    elif route in (
        "personas",
        "sessions",
        "inbox",
        "reminders",
        "memories",
        "feedback",
    ):
        rows = s.all(route)
    elif len(bits) == 2 and bits[0] in ("memories", "jobs", "personas"):
        return s.get(*bits)
    else:
        fail("NOT_FOUND", 404)
    cursor = query.get("cursor")
    if cursor:
        for i, row in enumerate(rows):
            if row["id"] == cursor:
                rows = rows[i + 1 :]
                break
        else:
            fail("INVALID_CURSOR")
    return {
        "items": rows[:100],
        "next_cursor": rows[99]["id"] if len(rows) > 100 else None,
    }


def write(s, method, route, d):
    p = s.settings()
    bits = route.split("/")
    kind = bits[0]
    if route in ("settings", "notification-policy") and method == "PATCH":
        return update_settings(s, p, d)
    if route == "teaching-authorization" and method == "POST":
        return teaching.begin(s, string(d, "goal_id"))
    if route == "teaching-callback" and method == "POST":
        return teaching.finish(s, string(d, "state", 512), string(d, "code", 512))
    if route == "personas" and method == "POST":
        return s.put(
            kind,
            {
                "name": string(d, "name", 40),
                "style": string(d, "style", 80),
                "profile": str(d.get("profile", ""))[:500],
                "address": string(d, "address", 40),
            },
        )
    if kind == "personas" and len(bits) == 2 and method == "PATCH":
        version(p, d)
        row = s.get(kind, bits[1])
        return s.put("settings", dict(p, persona_id=row["id"]))
    if kind == "consents" and (
        method == "POST" and len(bits) == 1 or method == "DELETE" and len(bits) == 2
    ):
        version(p, d)
        ch = d.get("channel") if method == "POST" else bits[1]
        reasons = d.get("reasons") if method == "POST" else []
        if (
            ch not in ("email", "inbox")
            or not isinstance(reasons, list)
            or not all(isinstance(v, str) and v in REASONS for v in reasons)
        ):
            fail("INVALID_CONSENT")
        if ch == "email" and reasons and not email_available(s.owner):
            fail("CHANNEL_UNAVAILABLE", 409)
        generations = p.setdefault("consent_versions", {})
        generations[ch] = generations.get(ch, 0) + 1
        p["consents"][ch] = reasons
        for r in s.all("reminders"):
            if r["channel"] == ch and r["status"] == "scheduled":
                if r["reason"] not in reasons:
                    s.put(
                        "reminders",
                        dict(r, status="cancelled", suppressed_reason="NO_CONSENT"),
                    )
                else:
                    s.put("reminders", dict(r, consent_version=generations[ch]))
        return s.put("settings", p)
    if route == "sessions" and method == "POST":
        return s.put(kind, {"persona_id": p["persona_id"]})
    if route == "memories" and method == "POST":
        source = s.get("messages", string(d, "source"))
        if source["role"] != "user" or "请记住" not in source["text"]:
            fail("EXPLICIT_SOURCE_REQUIRED")
        return s.put(
            kind,
            {
                "text": string(d, "text", 500),
                "source": source["id"],
                "persona_id": source["persona_id"],
            },
        )
    if kind == "memories" and len(bits) == 2:
        row = s.get(kind, bits[1])
        version(row, d)
        if method == "PATCH":
            return s.put(kind, dict(row, text=string(d, "text", 500)))
        if method == "DELETE":
            s.remove(kind, row["id"])
            return {"status": "deleted"}
    if route == "reminders" and method == "POST":
        return schedule(s, d, now())
    if kind == "reminders" and len(bits) == 2 and method in ("PATCH", "DELETE"):
        r = s.get(kind, bits[1])
        version(r, d)
        if r["status"] != "scheduled":
            fail("ALREADY_FINISHED", 409)
        if method == "DELETE":
            return s.put(
                kind, dict(r, status="cancelled", generation=r["generation"] + 1)
            )
        return schedule(s, r | d, now(), old=r)
    if (
        kind == "messages"
        and len(bits) == 3
        and bits[2] == "feedback"
        and method == "POST"
    ):
        m = s.get("inbox", bits[1])
        feedback = d.get("kind")
        if feedback not in (
            "helpful",
            "too_frequent",
            "stop",
            "shorter",
            "rest_today",
            "undo",
        ):
            fail("INVALID_FEEDBACK")
        previous = {k: p[k] for k in ("pause_until", "strategy")}
        if feedback == "undo":
            prior = s.get("feedback", string(d, "feedback_id"))
            if (
                prior["message_id"] != m["id"]
                or prior["applied_version"] != p["version"]
                or prior["kind"] == "undo"
            ):
                fail("STALE_VERSION", 409)
            p.update(prior["previous"])
            p = s.put("settings", p)
        elif feedback == "rest_today":
            p = pause_today(s, p)
        elif feedback in ("too_frequent", "stop", "shorter"):
            if feedback != "shorter":
                p["pause_until"] = (
                    now() + timedelta(days=7 if feedback == "too_frequent" else 36500)
                ).isoformat()
            p["strategy"] = "short"
            p = s.put("settings", p)
        return s.put(
            "feedback",
            {
                "message_id": m["id"],
                "kind": feedback,
                "previous": previous,
                "applied_version": p["version"],
            },
        )
    if route == "teaching-intents" and method == "POST":
        action = string(d, "action")
        if action not in teaching.ACTIONS:
            fail("INVALID_ACTION")
        goal = string(d, "goal_id")
        snap = teaching.summary(s, goal)
        if snap["plan_version"] != d.get("plan_version"):
            fail("STALE_PLAN", 409)
        return s.put(
            kind,
            {
                "action": action,
                "goal_id": goal,
                "target_id": string(d, "target_id"),
                "plan_version": snap["plan_version"],
                "grant": p["grant"],
            },
        )
    if (
        kind == "teaching-intents"
        and len(bits) == 3
        and bits[2] == "confirm"
        and method == "POST"
    ):
        row = s.get(kind, bits[1])
        if row["grant"] != p["grant"]:
            fail("SCOPE_REVOKED", 403)
        dest = teaching.resolve(s, row)
        s.put(kind, dict(row, confirmed_at=now().isoformat()))
        return dest
    history = (
        "sessions",
        "messages",
        "memories",
        "feedback",
        "inbox",
        "teaching-intents",
        "reminders",
        "jobs",
        "runs",
    )
    if route == "export" and method == "POST":
        return {k: s.all(k) for k in (*history, "personas", "settings")}
    if route == "history" and method == "DELETE":
        version(p, d)
        for k in history:
            s.db.execute("DELETE FROM records WHERE owner=? AND kind=?", (s.owner, k))
        s.db.execute("DELETE FROM receipts WHERE owner=?", (s.owner,))
        s.put("settings", dict(p, strategy="normal"))
        return s.put("jobs", {"status": "completed", "operation": "clear_history"})
    fail("NOT_FOUND", 404)


def chat_command(owner, session, key, data):
    route = "POST sessions/" + session + "/messages"
    with transaction(database()) as db:
        s = Store(db, owner)
        s.get("sessions", session)
        p = s.settings()

        def accept():
            if not p["enabled"] or p["paused_chat"]:
                fail("CHAT_PAUSED", 409)
            msg = s.put(
                "messages",
                {
                    "role": "user",
                    "text": string(data, "text", 4000),
                    "session_id": session,
                    "persona_id": p["persona_id"],
                },
            )
            return s.put("runs", {"source": msg["id"], "reply": None})

        run = s.get("runs", s.command(key, route, data, accept)["id"])
        if run["reply"]:
            return s.get("messages", run["reply"])
        msg = s.get("messages", run["source"])
        persona = s.get("personas", msg["persona_id"])
        if p["strategy"] == "short":
            persona["style"] = "简洁"
        preferences = [
            m["text"] for m in s.all("memories") if m["persona_id"] == persona["id"]
        ]
    result = dialogue.invoke(
        {"text": msg["text"], "persona": persona, "preferences": preferences[-3:]}
    )
    with transaction(database()) as db:
        s = Store(db, owner)
        run = s.get("runs", run["id"])
        if run["reply"]:
            return s.get("messages", run["reply"])
        p = s.settings()
        if not p["enabled"] or p["paused_chat"]:
            fail("CHAT_PAUSED", 409)
        if result["intent"] in ("rest", "support"):
            pause_today(s, p)
        reply = s.put(
            "messages",
            {
                "session_id": session,
                "persona_id": persona["id"],
                "role": "assistant",
                "text": result["reply"],
                "intent": result["intent"],
                "source": msg["id"],
            },
        )
        s.put("runs", dict(run, reply=reply["id"]))
        return reply


@app.get(PREFIX + "/sessions/{session_id}/events")
def message_events(
    session_id: str,
    owner: str = Depends(identity),
    last_event_id: str = Header(default=""),
):
    with transaction(database()) as db:
        page = read(
            Store(db, owner),
            "sessions/" + session_id + "/messages",
            {"cursor": last_event_id},
        )
    events = ["retry: 3000\n\n"]
    for msg in page["items"]:
        events.append(
            "id: "
            + msg["id"]
            + "\nevent: message\ndata: "
            + json.dumps(msg, ensure_ascii=False)
            + "\n\n"
        )
    return Response(
        "".join(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store"},
    )


@app.get(PREFIX + "/{route:path}")
def get(route: str, request: Request, owner: str = Depends(identity)):
    with transaction(database()) as db:
        return read(Store(db, owner), route, request.query_params)


@app.api_route(PREFIX + "/{route:path}", methods=["POST", "PATCH", "DELETE"])
def command(
    route: str,
    request: Request,
    data: Annotated[dict | None, Body()] = None,
    owner: str = Depends(identity),
    idempotency_key: str = Header(default=""),
):
    data = data or {}
    parts = route.split("/")
    if (
        request.method == "POST"
        and len(parts) == 3
        and parts[0] == "sessions"
        and parts[2] == "messages"
    ):
        return chat_command(owner, parts[1], idempotency_key, data)
    with transaction(database()) as db:
        s = Store(db, owner)
        # Re-authorize every navigation, even a replay. The upstream intent ID is stable.
        if route.startswith("teaching-intents/") and route.endswith("/confirm"):
            row = s.get("teaching-intents", route.split("/")[1])
            if row["grant"] != s.settings()["grant"]:
                fail("SCOPE_REVOKED", 403)
            snap = teaching.summary(s, row["goal_id"])
            if snap["plan_version"] != row["plan_version"]:
                fail("STALE_PLAN", 409)
        return s.command(
            idempotency_key,
            request.method + " " + route,
            data,
            lambda: write(s, request.method, route, data),
        )


@app.get("/callback", include_in_schema=False)
def callback():
    return FileResponse(
        Path(__file__).with_name("web") / "index.html",
        headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"},
    )


app.mount(
    "/", StaticFiles(directory=Path(__file__).with_name("web"), html=True), name="web"
)
