"""Teaching-side OAuth delegation and per-consumer, commit-ordered event feed."""

import base64
import hmac
import json
import os
import secrets
import time
from urllib.parse import urlencode
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from .db import digest, fail, now, tx, uid
from .contracts import EventPage, LearningSummary, Navigation
from .extensions import enabled
from .learning import active, find, task_for

routes = APIRouter()
CLIENT = "companion"
SCOPES = {"summary:read", "intent:resolve"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS delegation(id TEXT PRIMARY KEY, owner TEXT, goal_id TEXT, consumer TEXT, scope TEXT, code TEXT UNIQUE, refresh TEXT UNIQUE, expires BIGINT, active INTEGER);
CREATE INDEX IF NOT EXISTS delegation_goal ON delegation(owner,goal_id,active);
CREATE TABLE IF NOT EXISTS stream(consumer TEXT PRIMARY KEY, head BIGINT, ack BIGINT);
CREATE TABLE IF NOT EXISTS user_control(owner TEXT PRIMARY KEY, version BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS delivery(consumer TEXT, seq BIGINT, grant_id TEXT, control INTEGER, body TEXT, PRIMARY KEY(consumer,seq));
CREATE TABLE IF NOT EXISTS intent_receipt(grant_id TEXT, key TEXT, fingerprint TEXT, result TEXT, PRIMARY KEY(grant_id,key));
"""


def secret(name):
    s = os.getenv(name, "")
    if len(s) < 32:
        fail("INTEGRATION_UNCONFIGURED", 503)
    return s.encode()


def pack(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def sign(value):
    return pack(hmac.digest(secret("TEACHING_TOKEN_SECRET"), value.encode(), "sha256"))


def jwt(claims):
    header = pack(b'{"alg":"HS256","typ":"JWT"}')
    value = header + "." + pack(json.dumps(claims).encode())
    return value + "." + sign(value)


def bearer(req):
    val = req.headers.get("authorization", "")
    if not val.startswith("Bearer "):
        fail("INVALID_TOKEN", 401)
    return val[7:]


def verify(db, req, scope, gid):
    try:
        h, b, s = bearer(req).split(".")
        if not hmac.compare_digest(sign(h + "." + b), s):
            raise ValueError()
        c = json.loads(base64.urlsafe_b64decode(b + "==="))
        if (
            c["exp"] <= time.time()
            or c["aud"] != "teaching"
            or c["client_id"] != CLIENT
            or c["iss"] != "teaching"
            or scope not in c["scope"].split()
        ):
            raise ValueError()
    except (KeyError, ValueError, TypeError):
        fail("INVALID_TOKEN", 401)
    row = db.sql(
        "SELECT owner,goal_id,scope,active FROM delegation WHERE id=?", c["grant_id"]
    ).fetchone()
    if not row or not row[3] or row[0] != c["sub"] or scope not in row[2].split():
        fail("SCOPE_REVOKED", 403)
    if gid != row[1]:
        fail("NOT_FOUND", 404)
    return c, db.goal(row[0], gid)


def authorize(db, g, p):
    if p.get("goal_id", g["id"]) != g["id"]:
        fail("GOAL_MISMATCH")
    callback = os.getenv("COMPANION_CALLBACK", "")
    if (
        not (
            callback.startswith("https://")
            or (
                os.getenv("LEARNING_OS_COMBINED") == "1"
                and callback == "/companion/callback"
            )
        )
        or p.get("redirect_uri") != callback
        or p.get("client_id") != CLIENT
    ):
        fail("INVALID_CLIENT")
    state = p.get("state")
    if not isinstance(state, str) or not 8 <= len(state) <= 512:
        fail("INVALID_STATE")
    scope = p.get("scope", "summary:read")
    if (
        not isinstance(scope, str)
        or not scope.split()
        or not set(scope.split()) <= SCOPES
    ):
        fail("INVALID_SCOPE")
    secret("TEACHING_TOKEN_SECRET")
    code = secrets.token_urlsafe(32)
    gid = uid()
    db.sql(
        "INSERT INTO delegation VALUES(?,?,?,?,?,?,?,?,?)",
        gid,
        g["owner"],
        g["id"],
        CLIENT,
        scope,
        digest(code),
        None,
        int(time.time()) + 120,
        1,
    )
    return {
        "grant_id": gid,
        "redirect": callback
        + ("&" if "?" in callback else "?")
        + urlencode({"state": state, "code": code}),
    }


@routes.post("/integration/v1/token")
def token(req: Request, p: dict):
    if not hmac.compare_digest(bearer(req).encode(), secret("COMPANION_CLIENT_SECRET")):
        fail("INVALID_CLIENT", 401)
    mode = p.get("grant_type")
    if mode == "authorization_code":
        if p.get("redirect_uri") != os.getenv("COMPANION_CALLBACK"):
            fail("INVALID_REDIRECT")
        column = "code"
    elif mode == "refresh_token":
        column = "refresh"
    else:
        fail("INVALID_GRANT")
    raw = p.get("code" if column == "code" else "refresh_token", "")
    if not isinstance(raw, str):
        fail("INVALID_GRANT")
    with tx(True) as db:
        row = db.sql(
            f"SELECT id,owner,scope FROM delegation WHERE {column}=? AND active=1 AND expires>?"
            + (" FOR UPDATE" if db.pg else ""),
            digest(raw),
            int(time.time()),
        ).fetchone()
        if not row:
            fail("INVALID_GRANT", 401)
        refresh = secrets.token_urlsafe(40)
        db.sql(
            "UPDATE delegation SET code=NULL,refresh=?,expires=? WHERE id=?",
            digest(refresh),
            int(time.time()) + 2592000,
            row[0],
        )
        access = jwt(
            {
                "sub": row[1],
                "scope": row[2],
                "grant_id": row[0],
                "exp": int(time.time()) + 300,
                "client_id": CLIENT,
                "aud": "teaching",
                "iss": "teaching",
            }
        )
        return JSONResponse(
            {
                "access_token": access,
                "expires_in": 300,
                "token_type": "Bearer",
                "refresh_token": refresh,
            },
            headers={"Cache-Control": "no-store"},
        )


EVENTS = {
    "goal.confirmed",
    "plan.confirmed",
    "task.started",
    "task.ended",
    "assessment.completed",
    "review.committed",
    "review.due",
    "goal.paused",
    "goal.archived",
}


def emit(db, g, kind, ref, grant, control=False, scope="goal"):
    db.sql("INSERT INTO stream VALUES(?,0,0) ON CONFLICT DO NOTHING", CLIENT)
    seq = db.sql(
        "UPDATE stream SET head=head+1 WHERE consumer=? RETURNING head", CLIENT
    ).fetchone()[0]
    db.sql("DELETE FROM delivery WHERE consumer=? AND seq<=?", CLIENT, seq - 4096)
    body = {
        "event_id": uid(),
        "event_type": kind,
        "schema_version": 1,
        "goal_id": g["id"],
        "user_id": g["owner"],
        "occurred_at": now(),
        "aggregate_version": g["version"],
        "payload_ref": ref,
        "grant_id": grant,
    }
    if control:
        body["scope"] = scope
    db.sql(
        "INSERT INTO delivery VALUES(?,?,?,?,?)",
        CLIENT,
        seq,
        grant,
        int(control),
        json.dumps(body),
    )


def distribute(db, g, start):
    for e in g["history"][start:]:
        if e["type"] in EVENTS:
            for (grant,) in db.sql(
                "SELECT id FROM delegation WHERE owner=? AND goal_id=? AND active=1 AND scope LIKE ? AND expires>?",
                g["owner"],
                g["id"],
                "%summary:read%",
                int(time.time()),
            ):
                emit(db, g, e["type"], e["ref"], grant)


def revoke(db, g, kind, grant=None):
    rows = db.sql(
        "SELECT id FROM delegation WHERE owner=? AND goal_id=?"
        + ("" if kind == "data.deleted" else " AND active=1"),
        g["owner"],
        g["id"],
    ).fetchall()
    for (id,) in rows:
        if grant and id != grant:
            continue
        db.sql("DELETE FROM delivery WHERE grant_id=? AND control=0", id)
        db.sql("DELETE FROM intent_receipt WHERE grant_id=?", id)
        db.sql("UPDATE delegation SET active=0,code=NULL,refresh=NULL WHERE id=?", id)
        emit(db, g, kind, g["id"], id, True)


def forget_account(db, owner):
    grants = db.sql("SELECT id FROM delegation WHERE owner=?", owner).fetchall()
    if not grants:
        return
    version = db.sql(
        "INSERT INTO user_control VALUES(?,1) ON CONFLICT(owner) DO UPDATE SET version=user_control.version+1 RETURNING version",
        owner,
    ).fetchone()[0]
    for (grant,) in grants:
        db.sql("DELETE FROM delivery WHERE grant_id=? AND control=0", grant)
        db.sql("DELETE FROM intent_receipt WHERE grant_id=?", grant)
        emit(
            db,
            {"id": None, "owner": owner, "version": version},
            "data.deleted",
            None,
            grant,
            True,
            "account",
        )
    db.sql("DELETE FROM delegation WHERE owner=?", owner)


def forget_reference(db, g, ref, scope):
    for (grant,) in db.sql(
        "SELECT id FROM delegation WHERE owner=? AND goal_id=?", g["owner"], g["id"]
    ).fetchall():
        emit(db, g, "data.deleted", ref, grant, True, scope)


def service(req):
    if not hmac.compare_digest(bearer(req).encode(), secret("COMPANION_EVENT_SECRET")):
        fail("INVALID_CONSUMER", 401)


def cursor(n):
    return str(n) + "." + sign(CLIENT + ":" + str(n))


def number(value):
    try:
        n = int(value.split(".")[0])
        if n < 0 or not hmac.compare_digest(value, cursor(n)):
            raise ValueError()
        return n
    except (ValueError, AttributeError):
        fail("RESYNC_REQUIRED", 410)


@routes.get("/integration/v1/events/watermark")
def watermark(req: Request):
    service(req)
    with tx() as db:
        row = db.sql("SELECT head FROM stream WHERE consumer=?", CLIENT).fetchone()
        return {"cursor": cursor(row[0] if row else 0)}


@routes.get(
    "/integration/v1/events",
    response_model=EventPage,
    response_model_exclude_unset=True,
)
def events(req: Request, cursor: str = "", limit: int = 100):
    service(req)
    with tx() as db:
        return page(db, number(cursor) if cursor else 0, limit)


def page(db, n, limit):
    head = db.sql("SELECT head FROM stream WHERE consumer=?", CLIENT).fetchone()
    if head and (n < max(0, head[0] - 4096) or n > head[0]):
        fail("RESYNC_REQUIRED", 410)
    rows = db.sql(
        "SELECT seq,body FROM delivery WHERE consumer=? AND seq>? AND (control=1 OR EXISTS (SELECT 1 FROM delegation g WHERE g.id=delivery.grant_id AND g.active=1 AND g.expires>?)) ORDER BY seq LIMIT ?",
        CLIENT,
        n,
        int(time.time()),
        min(100, max(1, limit)),
    ).fetchall()
    return {
        "events": [json.loads(r[1]) for r in rows],
        "next_cursor": cursor(rows[-1][0] if rows else n),
    }


@routes.post("/integration/v1/events/ack")
def ack(req: Request, p: dict):
    service(req)
    n = number(p.get("cursor"))
    with tx(True) as db:
        db.sql(
            "UPDATE stream SET ack=? WHERE consumer=? AND ack<? AND head>=?",
            n,
            CLIENT,
            n,
            n,
        )
        return {"acknowledged": True}


def summary(g):
    p = active(g) if g.get("active_plan_id") else None
    task = (
        next(
            (
                t
                for t in p["tasks"]
                if t["status"] in ("pending", "in_progress", "paused")
            ),
            None,
        )
        if p and g["status"] == "active"
        else None
    )
    evidence = []
    for a in g["attempts"]:
        if "result" in a:
            r = a["result"]
            evidence.append(
                {
                    "evidence_id": a["id"],
                    "task_id": a["task_id"],
                    "result": r["status"],
                    "assistance": r["assistance"],
                    "level": r["level"],
                    "label": task_for(g, a["task_id"])["title"],
                }
            )
    current = next(
        (r for r in g["runs"] if r["node"] not in ("completed", "paused")), None
    )
    activity = "idle" if not current else "unknown"
    if current and current.get("heartbeat_at") and g["status"] == "active":
        fresh = datetime.now(timezone.utc) - datetime.fromisoformat(
            current["heartbeat_at"]
        ) < timedelta(minutes=3)
        if fresh:
            activity = "assessing" if current["node"] == "assess" else "learning"
    return {
        "goal_id": g["id"],
        "goal_title": g["objective"],
        "goal_status": g["status"],
        "confirmed_constraints": [g["constraints"]] if p and g["constraints"] else [],
        "next_task_id": task and task["id"],
        "next_task_title": task and task["title"],
        "estimated_minutes": task and task["minutes"],
        "mastery_summary": [
            {
                "concept_id": task_for(g, e["task_id"])["key"],
                "level": e["level"],
                "status": "demonstrated",
                "evidence_id": e["evidence_id"],
            }
            for e in evidence
            if e["result"] == "passed" and e["assistance"] == "independent"
        ][-10:],
        "recent_progress_evidence": evidence[-8:],
        "last_learning_at": next(
            (
                x["at"]
                for x in reversed(g["history"])
                if x["type"] in EVENTS
                and x["type"].startswith(("assessment.", "task."))
            ),
            None,
        ),
        "updated_at": g["history"][-1]["at"] if g["history"] else g["created_at"],
        "summary_version": g["version"],
        "plan_version": g.get("plan_version", 0),
        "activity": activity,
        "due_reviews": [
            {"review_id": s["id"], "task_id": s["task_id"], "due_at": s["due_at"]}
            for s in g["schedules"]
            if not s["paused"] and s["due_at"] <= now()
        ][:10]
        if "reviews" in enabled() and g["status"] == "active"
        else [],
    }


@routes.get("/integration/v1/goals/{id}/summary", response_model=LearningSummary)
def get_summary(req: Request, id: str):
    with tx() as db:
        _, g = verify(db, req, "summary:read", id)
        return summary(g)


@routes.post("/integration/v1/intents/resolve", response_model=Navigation)
def resolve(req: Request, p: dict):
    with tx(True) as db:
        c, g = verify(db, req, "intent:resolve", p.get("goal_id"))
        if db.pg:
            db.sql("SELECT id FROM account WHERE id=? FOR UPDATE", c["sub"])
            c, g = verify(db, req, "intent:resolve", p.get("goal_id"))
        if g.get("plan_version", 0) != p.get("plan_version"):
            fail("STALE_PLAN", 409)
        key = req.headers.get("idempotency-key")
        if not key or len(key) > 128:
            fail("IDEMPOTENCY_KEY_REQUIRED")
        fp = digest(json.dumps(p, sort_keys=True))
        old = db.sql(
            "SELECT fingerprint,result FROM intent_receipt WHERE grant_id=? AND key=?",
            c["grant_id"],
            key,
        ).fetchone()
        if old:
            if old[0] != fp:
                fail("IDEMPOTENCY_CONFLICT", 409)
            return json.loads(old[1])
        action = p.get("action")
        target = p.get("target_id")
        tab = "工作台"
        if action == "open_task":
            find(active(g)["tasks"], target)
        elif action == "open_review":
            find(g["reviews"] + g["schedules"], target)
            tab = "扩展" if any(s["id"] == target for s in g["schedules"]) else "档案"
        elif action == "request_plan_adjustment":
            tab = "档案"
        elif action != "resume_goal":
            fail("INVALID_ACTION")
        result = {
            "status": "ready",
            "path": "/?"
            + urlencode(
                {
                    "goal": g["id"],
                    "tab": tab,
                    "target": target or "",
                    "plan_version": g.get("plan_version", 0),
                }
            ),
            "plan_version": p["plan_version"],
        }
        db.sql(
            "INSERT INTO intent_receipt VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
            c["grant_id"],
            key,
            fp,
            json.dumps(result),
        )
        return result
