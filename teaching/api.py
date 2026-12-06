import base64
import hashlib
import hmac
import io
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from .db import digest, fail, init, now, tx, uid
from .extensions import STRATEGIES, analytics, edge, enabled, feature, schedule, search
from .learning import (
    active,
    adjust,
    decision,
    event,
    find,
    new_goal,
    profile,
    propose,
    run_action,
    start,
    string,
    task_for,
)


@asynccontextmanager
async def lifespan(_):
    init()
    yield


app = FastAPI(title="Personal Learning OS", version="0.1", lifespan=lifespan)
from . import execution, integration

app.include_router(integration.routes)
API = "/api/v1"


@app.exception_handler(HTTPException)
async def error(_, exc):
    return JSONResponse(
        {"code": exc.detail, "trace_id": uid(), "retryable": exc.status_code >= 500},
        exc.status_code,
    )


@app.middleware("http")
async def origin_guard(request, call_next):
    origin = request.headers.get("origin")
    if (
        request.method not in ("GET", "HEAD", "OPTIONS")
        and origin
        and urlsplit(origin).netloc != request.headers.get("host")
    ):
        return JSONResponse({"code": "INVALID_ORIGIN"}, 403)
    return await call_next(request)


def identity(db, req, lock=False):
    token = req.cookies.get("learning_session", "")
    row = db.sql(
        "SELECT owner FROM session WHERE token=? AND expires>?",
        digest(token),
        int(time.time()),
    ).fetchone()
    if not row:
        fail("LOGIN_REQUIRED", 401)
    if lock and db.pg:
        db.sql("SELECT id FROM account WHERE id=? FOR UPDATE", row[0])
        if not db.sql("SELECT 1 FROM session WHERE token=?", digest(token)).fetchone():
            fail("LOGIN_REQUIRED", 401)
    return row[0]


class Credentials(BaseModel):
    login: str = Field(min_length=2, max_length=120)
    password: str = Field(min_length=10, max_length=256)


def password(value, salt):
    return hashlib.scrypt(
        value.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1
    ).hex()


@app.post(API + "/auth/logout")
def logout(req: Request, response: Response):
    with tx(True) as db:
        db.sql(
            "DELETE FROM session WHERE token=?",
            digest(req.cookies.get("learning_session", "")),
        )
    response.delete_cookie("learning_session")
    return {"logged_out": True}


@app.post(API + "/auth/{operation}")
def auth(
    operation: str, req: Request, response: Response, body: Credentials | None = None
):
    with tx(True) as db:
        if operation not in ("register", "login") or not body:
            fail("INVALID_AUTH")
        login = body.login.strip().casefold()
        if len(login) < 2:
            fail("INVALID_LOGIN")
        row = db.sql("SELECT id,password FROM account WHERE login=?", login).fetchone()
        if operation == "register":
            owner, salt = uid(), secrets.token_hex(16)
            count = db.sql(
                "INSERT INTO account VALUES(?,?,?) ON CONFLICT(login) DO NOTHING",
                owner,
                login,
                salt + ":" + password(body.password, salt),
            ).rowcount
            if not count:
                fail("LOGIN_UNAVAILABLE", 409)
        else:
            salt, stored = row[1].split(":") if row else ("00" * 16, "")
            if (
                not hmac.compare_digest(password(body.password, salt), stored)
                or not row
            ):
                fail("INVALID_CREDENTIALS", 401)
            owner = row[0]
        token = secrets.token_urlsafe(32)
        db.sql(
            "INSERT INTO session VALUES(?,?,?)",
            digest(token),
            owner,
            int(time.time()) + 86400 * 7,
        )
        response.set_cookie(
            "learning_session",
            token,
            httponly=True,
            samesite="strict",
            secure=os.getenv("COOKIE_SECURE") == "1",
            max_age=604800,
        )
        return {"user_id": owner}


@app.get("/health")
def health():
    with tx() as db:
        db.sql("SELECT 1")
    return {"status": "ok"}


@app.get(API + "/goals")
def goals(req: Request, cursor: str = "", limit: int = 50):
    with tx() as db:
        owner = identity(db, req)
        rows = db.sql(
            "SELECT data FROM goal WHERE owner=? AND id>? AND id NOT IN (SELECT id FROM deleted_scope) ORDER BY id LIMIT ?",
            owner,
            cursor,
            max(1, min(100, limit)) + 1,
        ).fetchall()
        data = [json.loads(row[0]) for row in rows]
        page = data[: max(1, min(100, limit))]
        return {
            "items": [
                {k: g[k] for k in ("id", "objective", "status", "version")}
                for g in page
            ],
            "next_cursor": page[-1]["id"] if len(page) < len(data) else None,
            "features": sorted(enabled()),
        }


def owned(db, owner, domain, id):
    if domain == "goals":
        return db.goal(owner, id)
    row = db.sql(
        "SELECT goal_id FROM resource WHERE owner=? AND kind=? AND id=?",
        owner,
        domain,
        id,
    ).fetchone()
    if not row:
        fail("NOT_FOUND", 404)
    return db.goal(owner, row[0])


def refs(db, g):
    for domain in (
        "plans",
        "profiles",
        "runs",
        "attempts",
        "adjustments",
        "memories",
        "documents",
        "schedules",
    ):
        for row in g[domain]:
            db.sql(
                "INSERT INTO resource VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                row["id"],
                domain,
                g["owner"],
                g["id"],
            )
    for p in g["plans"]:
        for t in p["tasks"]:
            db.sql(
                "INSERT INTO resource VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                t["id"],
                "tasks",
                g["owner"],
                g["id"],
            )


@app.get(API + "/jobs/{id}")
def job(id: str, req: Request):
    with tx() as db:
        row = db.sql(
            "SELECT kind,status,payload FROM job WHERE owner=? AND id=?",
            identity(db, req),
            id,
        ).fetchone()
        if not row:
            fail("NOT_FOUND", 404)
        value = {"id": id, "kind": row[0], "status": row[1]}
        if row[0] == "export" and row[1] == "completed":
            export = json.loads(row[2])
            if export["expires"] < time.time():
                fail("EXPORT_EXPIRED", 410)
            value["data"] = export["data"]
        return value


@app.get(API + "/memories")
def memories(req: Request):
    with tx() as db:
        return [m for g in db.all_goals(identity(db, req)) for m in g["memories"]]


@app.get(API + "/{domain}/{id}")
@app.get(API + "/{domain}/{id}/{view}")
def read(
    domain: str,
    id: str,
    req: Request,
    view: str = "",
    q: str = "",
    cursor: int = 0,
    limit: int = 50,
):
    with tx() as db:
        owner = identity(db, req)
        if domain == "executions":
            feature("executions")
            row = db.sql(
                "SELECT status,result FROM execution WHERE owner=? AND id=?", owner, id
            ).fetchone()
            if not row:
                fail("NOT_FOUND", 404)
            return {
                "id": id,
                "status": row[0],
                "result": json.loads(row[1]) if row[1] else None,
            }
        g = owned(db, owner, domain, id)
        if domain == "goals":
            if not view:
                return g
            if view == "grants":
                return [
                    r[0]
                    for r in db.sql(
                        "SELECT id FROM delegation WHERE owner=? AND goal_id=? AND active=1",
                        owner,
                        id,
                    )
                ]
            if view == "analytics":
                return analytics(g)
            if view == "search":
                return search(g, q)
            if view == "concepts":
                feature("concepts")
                return {
                    "nodes": [
                        {"domain": "条件路由", "name": t["concept"], "task_id": t["id"]}
                        for t in active(g)["tasks"]
                    ],
                    "edges": g["concept_edges"],
                }
            if view == "history":
                since = req.query_params.get("since", "")
                until = req.query_params.get("until", "9999")
                items = [
                    e
                    for e in reversed(g["history"])
                    if since <= e["at"] <= until
                    and q.casefold() in json.dumps(e, ensure_ascii=False).casefold()
                ]
                return items[max(0, cursor) : max(0, cursor) + max(1, min(100, limit))]
        if domain == "tasks" and view == "reviews":
            return [r for r in g["reviews"] if r["task_id"] == id]
        if domain == "runs" and view == "events":
            return [e for e in g["history"][max(0, cursor) :] if e["ref"] == id]
        if domain in ("attempts", "runs", "plans", "profiles") and not view:
            return find(g[domain], id)
        fail("NOT_FOUND", 404)


def mutate(db, g, domain, id, act, p, method):
    if domain == "goals":
        if act == "executions":
            return execution.enqueue(db, g, p)
        if act == "authorize":
            return integration.authorize(db, g, p)
        if act == "revoke":
            integration.revoke(db, g, "consent.revoked", string(p, "grant_id"))
            return {"revoked": True}
        if act == "profiles":
            return profile(g, p)
        if act == "memory-settings":
            if type(p.get("enabled")) != bool:
                fail("INVALID_SETTING")
            g["memory_enabled"] = p["enabled"]
            return {"enabled": g["memory_enabled"]}
        if act == "diagnostics":
            row = {
                "id": uid(),
                "answer": string(p, "answer", False),
                "prompt": "若 x < 5 走低，否则走高。x=5 走哪一支？",
            }
            row["passed"] = row["answer"] == "高"
            prior = next(
                (
                    a
                    for a in reversed(g["attempts"])
                    if a.get("result", {}).get("demonstrated")
                    and task_for(g, a["task_id"])["key"] == "branch-0"
                ),
                None,
            )
            if prior and not row["answer"]:
                row.update(passed=True, source=prior["id"], kind="reused_evidence")
            g["diagnostics"].append(row)
            return row
        if act == "plans":
            return propose(g)
        if method == "PATCH":
            status = p.get("status")
            if status not in {
                "active": ["paused", "completed", "archived"],
                "paused": ["active", "archived"],
                "draft": ["archived"],
                "completed": ["archived"],
            }.get(g["status"], []):
                fail("INVALID_TRANSITION")
            g["status"] = status
            event(g, "goal." + status, g["id"])
            return {"status": status}
    if domain == "profiles" and act == "decision":
        row = find(g["profiles"], id)
        ok = decision(row, p)
        row["status"] = "confirmed" if ok else "rejected"
        if ok:
            g["profile_id"] = id
        return row
    if domain == "plans" and act == "decision":
        row = find(g["plans"], id)
        if decision(row, p):
            if any(r["node"] != "completed" for r in g["runs"]):
                fail("OPEN_RUN", 409)
            if g.get("active_plan_id"):
                active(g)["status"] = "superseded"
            row["status"] = "active"
            g.update(
                active_plan_id=id,
                status="active",
                plan_version=g.get("plan_version", 0) + 1,
            )
            event(g, "plan.confirmed", id)
        else:
            row["status"] = "rejected"
        return row
    if domain == "tasks" and act == "runs":
        return start(g, id, p)
    if (domain, act) in (("attempts", "submit"), ("runs", "actions")):
        if domain == "attempts":
            a = find(g["attempts"], id)
            r = find(g["runs"], a["run_id"])
            if r.get("attempt_id") != id:
                fail("STALE_ATTEMPT", 409)
            p = {"action": "submit", "payload": p, "wait_id": p.get("wait_id")}
        else:
            r = find(g["runs"], id)
        result = run_action(db, g, r, p)
        if p.get("action") == "submit":
            schedule(g, find(g["attempts"], r["attempt_id"]))
        return result
    if domain == "runs" and act == "heartbeat":
        r = find(g["runs"], id)
        r["heartbeat_at"] = now()
        return {"node": r["node"], "heartbeat_at": r["heartbeat_at"]}
    if domain == "attempts" and act == "appeals":
        a = find(g["attempts"], id)
        if "result" not in a:
            fail("UNGRADED")
        row = {
            "id": uid(),
            "result_id": a["result"]["id"],
            "reason": string(p, "reason"),
            "status": "open",
        }
        row["job_id"] = db.enqueue(
            g, "appeal", {"attempt_id": a["id"], "appeal_id": row["id"]}
        )
        a["appeals"].append(row)
        return row
    if domain == "adjustments" and act == "decision":
        row = find(g["adjustments"], id)
        return adjust(g, row, p.get("decision"))
    if domain == "memories":
        row = find(g["memories"], id)
        if method == "PATCH":
            row.update(
                value=string(p, "value"), corrected=True, reason=string(p, "reason")
            )
        elif method == "DELETE":
            g["suppressed"].append(row["key"])
            g["memories"].remove(row)
            return {"deleted": id}
        else:
            fail("INVALID_ACTION")
        return row
    if domain == "documents" and method == "DELETE":
        feature("documents")
        g["documents"].remove(find(g["documents"], id))
        db.sql(
            "DELETE FROM job WHERE goal_id=? AND kind='index' AND payload LIKE ?",
            g["id"],
            "%" + id + "%",
        )
        return {"deleted": id}
    if domain == "goals" and act == "documents":
        feature("documents")
        title = string(p, "title")
        if p.get("format") == "pdf":
            from pypdf import PdfReader

            try:
                pdf = PdfReader(
                    io.BytesIO(
                        base64.b64decode(
                            string(p, "base64", limit=4_000_000), validate=True
                        )
                    )
                )
                pages = [page.extract_text() or "" for page in pdf.pages[:200]]
            except Exception:
                fail("INVALID_PDF")
        else:
            pages = [string(p, "text", limit=500000)]
        doc = {
            "id": uid(),
            "title": title,
            "revision": uid(),
            "status": "queued",
            "chunks": [],
        }
        g["documents"].append(doc)
        doc["job_id"] = db.enqueue(g, "index", {"id": doc["id"], "pages": pages})
        return doc
    if domain == "goals" and act == "concept-edges":
        return edge(g, p)
    if domain == "goals" and act == "strategies":
        feature("strategies")
        strategy = p.get("strategy")
        if strategy not in STRATEGIES:
            fail("INVALID_STRATEGY")
        row = {
            "id": uid(),
            "previous": g["strategy"],
            "strategy": strategy,
            "template": STRATEGIES[strategy],
            "at": now(),
        }
        g["strategy_history"].append(row)
        g["strategy"] = strategy
        return row
    if domain == "schedules" and method == "PATCH":
        feature("reviews")
        s = find(g["schedules"], id)
        if "due_at" in p:
            try:
                dt = datetime.fromisoformat(p["due_at"])
                if dt.tzinfo is None:
                    raise ValueError()
            except (ValueError, TypeError):
                fail("INVALID_DATE")
            s["due_at"] = dt.astimezone(timezone.utc).isoformat()
        if "paused" in p:
            if type(p["paused"]) != bool:
                fail("INVALID_PAUSE")
            s["paused"] = p["paused"]
        s["revision"] += 1
        return s
    fail("INVALID_ACTION")


@app.api_route(API + "/{path:path}", methods=["POST", "PATCH", "DELETE"])
def command(
    path: str, req: Request, response: Response, p: dict = Body(default_factory=dict)
):
    parts = path.split("/")
    domain, id, act = (parts + ["", ""])[:3]
    if len(parts) > 3:
        fail("NOT_FOUND", 404)
    key = req.headers.get("idempotency-key", "")
    if not key or len(key) > 128:
        fail("IDEMPOTENCY_KEY_REQUIRED")
    op = req.method + "/" + path
    fingerprint = digest(json.dumps(p, sort_keys=True))
    with tx(True) as db:
        owner = identity(db, req, True)
        old = db.sql(
            "SELECT digest,result FROM receipt WHERE owner=? AND op=? AND key=?",
            owner,
            op,
            key,
        ).fetchone()
        if old:
            if old[0] != fingerprint:
                fail("IDEMPOTENCY_CONFLICT", 409)
            return json.loads(old[1])
        if path == "account" and req.method == "DELETE":
            for (raw,) in db.sql(
                "SELECT data FROM goal WHERE owner=?", owner
            ).fetchall():
                integration.revoke(db, json.loads(raw), "data.deleted")
            db.sql(
                "INSERT INTO deleted_scope VALUES(?,?,?) ON CONFLICT DO NOTHING",
                owner,
                "account",
                now(),
            )
            db.sql("DELETE FROM account WHERE id=?", owner)
            response.delete_cookie("learning_session")
            return {"deleted": True}
        if path == "exports" and req.method == "POST":
            fmt = p.get("format", "json")
            if fmt not in ("json", "markdown"):
                fail("INVALID_FORMAT")
            job_id = db.enqueue({"id": None, "owner": owner}, "export", {"format": fmt})
            result = {"job_id": job_id, "status": "pending"}
            db.sql(
                "INSERT INTO receipt VALUES(?,?,?,?,?,NULL)",
                owner,
                op,
                key,
                fingerprint,
                json.dumps(result),
            )
            response.status_code = 202
            return result
        if path == "goals" and req.method == "POST":
            g = new_goal(owner, string(p, "objective"), string(p, "constraints", False))
            db.sql("INSERT INTO goal VALUES(?,?,?,?)", g["id"], owner, 1, json.dumps(g))
            db.save(g)
            result = g
            response.status_code = 201
        else:
            if domain == "jobs" and act == "retry":
                if (
                    db.sql(
                        "UPDATE job SET status='pending' WHERE id=? AND owner=? AND status='failed_retryable'",
                        id,
                        owner,
                    ).rowcount
                    != 1
                ):
                    fail("NOT_FOUND", 404)
                return {"id": id, "status": "pending"}
            if not id and domain in ("concept-edges", "documents", "executions"):
                domain, id, act = "goals", p.get("goal_id", ""), domain
            g = owned(db, owner, domain, id)
            version = g["version"]
            if domain == "runs":
                version = find(g["runs"], id)["version"]
            if version != p.get("expected_version"):
                fail("STALE_VERSION", 409)
            if domain == "goals" and req.method == "DELETE" and not act:
                integration.revoke(db, g, "data.deleted")
                db.sql("INSERT INTO deleted_scope VALUES(?,?,?)", id, "goal", now())
                db.sql(
                    "DELETE FROM job WHERE owner=? AND (goal_id=? OR kind='export')",
                    owner,
                    id,
                )
                db.sql("DELETE FROM receipt WHERE owner=? AND goal_id=?", owner, id)
                db.sql("DELETE FROM execution WHERE owner=? AND goal_id=?", owner, id)
                job_id = db.enqueue(
                    {"id": None, "owner": owner}, "purge_goal", {"id": id}
                )
                result = {"job_id": job_id, "status": "pending"}
                db.sql(
                    "INSERT INTO receipt VALUES(?,?,?,?,?,NULL)",
                    owner,
                    op,
                    key,
                    fingerprint,
                    json.dumps(result),
                )
                response.status_code = 202
                return result
            if (
                g["status"] == "archived"
                and act != "revoke"
                and domain not in ("memories", "documents")
            ):
                fail("GOAL_ARCHIVED", 409)
            g["version"] += 1
            start_at = len(g["history"])
            allowed_method = (
                "DELETE"
                if req.method == "DELETE"
                and domain in ("memories", "documents")
                and not act
                else "PATCH"
                if domain in ("goals", "memories", "schedules") and not act
                else "POST"
            )
            if req.method != allowed_method:
                fail("METHOD_NOT_ALLOWED", 405)
            result = mutate(db, g, domain, id, act, p, req.method)
            event(g, act or req.method, id)
            if domain in ("documents", "memories") and req.method in (
                "DELETE",
                "PATCH",
            ):
                db.sql("DELETE FROM job WHERE owner=? AND kind='export'", owner)
                db.sql(
                    "DELETE FROM receipt WHERE owner=? AND goal_id=? AND op LIKE ?",
                    owner,
                    g["id"],
                    "%/" + domain + "/" + id + "%",
                )
            integration.distribute(db, g, start_at)
            db.save(g)
            refs(db, g)
        db.sql(
            "INSERT INTO receipt VALUES(?,?,?,?,?,?)",
            owner,
            op,
            key,
            fingerprint,
            json.dumps(result),
            g["id"],
        )
        return result


if Path("web/dist").exists():
    from fastapi.responses import FileResponse

    @app.get("/settings/integrations/companion")
    def grant_page():
        return FileResponse("web/dist/index.html")

    app.mount("/", StaticFiles(directory="web/dist", html=True), name="web")
