import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from .db import digest, fail, init, now, tx, uid
from .extensions import (
    STRATEGIES,
    STRATEGY_REVISION,
    analytics,
    edge,
    enabled,
    feature,
    schedule,
    search,
    source_passages,
)
from .learning import (
    MEMORY_SECTIONS,
    active,
    attempt_run,
    adjust,
    decision,
    demonstrated_skills,
    event,
    find,
    latest_wait,
    memory_key,
    new_goal,
    profile,
    propose,
    propose_question,
    recover_run,
    revise,
    run_action,
    start,
    string,
    task_for,
    valid_wait,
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
async def error(request, exc):
    return JSONResponse(
        {
            "code": exc.detail,
            "trace_id": request.state.trace_id,
            "retryable": exc.status_code >= 500,
        },
        exc.status_code,
        headers=exc.headers,
    )


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return JSONResponse(
        {
            "code": "INVALID_REQUEST",
            "trace_id": request.state.trace_id,
            "retryable": False,
        },
        422,
    )


@app.middleware("http")
async def origin_guard(request, call_next):
    started = time.perf_counter()
    trace_id = uid()
    request.state.trace_id = trace_id
    origin = request.headers.get("origin")
    if (
        request.method not in ("GET", "HEAD", "OPTIONS")
        and origin
        and urlsplit(origin).netloc != request.headers.get("host")
    ):
        response = JSONResponse(
            {"code": "INVALID_ORIGIN", "trace_id": trace_id, "retryable": False}, 403
        )
    else:
        try:
            response = await call_next(request)
        except Exception as exc:
            logging.getLogger("uvicorn.error").error(
                "teaching failure trace_id=%s exception=%s",
                trace_id,
                type(exc).__name__,
            )
            response = JSONResponse(
                {"code": "INTERNAL_ERROR", "trace_id": trace_id, "retryable": True}, 500
            )
    response.headers["X-Trace-Id"] = trace_id
    if request.url.path.startswith(("/api/", "/integration/")):
        response.headers["Cache-Control"] = "no-store"
        operation = getattr(request.state, "operation", None) or getattr(
            request.scope.get("route"), "name", "unmatched"
        )
        logging.getLogger("uvicorn.error").info(
            json.dumps(
                {
                    "event": "teaching.request",
                    "at": now(),
                    "trace_id": trace_id,
                    "operation": operation,
                    "replayed": getattr(request.state, "replayed", False),
                    "run_id": getattr(request.state, "run_id", None),
                    "status": response.status_code,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                }
            )
        )
    return response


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
            "companion_path": "/companion/"
            if os.getenv("LEARNING_OS_COMBINED") == "1"
            else None,
            "strategy_options": STRATEGIES if "strategies" in enabled() else {},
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


@app.get(API + "/runs/{run_id}/sources/{query_id}")
def cited_passages(run_id: str, query_id: str, req: Request):
    with tx() as db:
        goal = owned(db, identity(db, req), "runs", run_id)
        return source_passages(db, goal, run_id, query_id)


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


@app.get(API + "/attachments/{id}")
def attachment(id: str, req: Request):
    with tx() as db:
        row = db.sql(
            "SELECT mime,encoded FROM attachment WHERE owner=? AND id=? AND goal_id NOT IN (SELECT id FROM deleted_scope)",
            identity(db, req),
            id,
        ).fetchone()
        if not row:
            fail("NOT_FOUND", 404)
        return Response(
            base64.b64decode(row[1]),
            media_type=row[0],
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )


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
                for run in g["runs"]:
                    if run.get("node") != "completed" and not valid_wait(
                        run, latest_wait(db, g, run)
                    ):
                        run["recovery_required"] = True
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
        if (
            domain == "runs"
            and view == "events"
            and "text/event-stream" in req.headers.get("accept", "")
        ):
            # Each response ends at the current durable watermark. EventSource
            # reconnects with Last-Event-ID and a newly authenticated request.
            from fastapi.responses import StreamingResponse

            try:
                after = int(req.headers.get("last-event-id", cursor))
            except ValueError:
                fail("INVALID_CURSOR")
            rows = db.sql(
                "SELECT version,wait_id,node,created FROM checkpoint WHERE owner=? AND goal_id=? AND run_id=? AND version>? ORDER BY version LIMIT 100",
                owner,
                g["id"],
                id,
                after,
            ).fetchall()

            def stream():
                yield "retry: 2000\n\n"
                for version, wait_id, node, created in rows:
                    payload = json.dumps(
                        {
                            "run_id": id,
                            "wait_id": wait_id,
                            "version": version,
                            "node": node,
                            "at": created,
                        }
                    )
                    yield f"id: {version}\nevent: checkpoint\ndata: {payload}\n\n"

            return StreamingResponse(
                stream(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-store"},
            )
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
            row = profile(g, p)
            if p.get("use_global") is True:
                saved = db.sql(
                    "SELECT id,fields FROM global_profile WHERE owner=? ORDER BY created DESC,id DESC LIMIT 1",
                    g["owner"],
                ).fetchone()
                if not saved:
                    fail("NO_GLOBAL_PROFILE", 404)
                row["fields"] = json.loads(saved[1])
                for field in row["fields"].values():
                    if field["value"]:
                        field.update(source="confirmed_profile", source_id=saved[0])
            return row
        if act == "rebuild-memory":
            return {"job_id": db.enqueue(g, "rebuild_memory", {})}
        if act == "memory-settings":
            if type(p.get("enabled")) != bool:
                fail("INVALID_SETTING")
            if "category" in p:
                category = string(p, "category")
                if category not in MEMORY_SECTIONS:
                    fail("INVALID_CATEGORY")
                g.setdefault("memory_categories", {})[category] = p["enabled"]
                return {"category": category, "enabled": p["enabled"]}
            g["memory_enabled"] = p["enabled"]
            return {"enabled": g["memory_enabled"]}
        if act == "timing-authorization":
            if type(p.get("enabled")) != bool:
                fail("INVALID_SETTING")
            authorization = {"id": uid(), "enabled": p["enabled"], "at": now()}
            g["timing_authorization"] = authorization
            return authorization
        if act == "diagnostics":
            level = (
                find(g["profiles"], g["profile_id"]).get("target_level", "L3")
                if g.get("profile_id")
                else "L3"
            )
            row = {
                "id": uid(),
                "level": level,
                "concept": "单阈值判断",
                "appeals": [],
                "answer": string(p, "answer", False),
                "prompt": "若 x < 5 走低，否则走高。x=5 走哪一支？",
            }
            row["passed"] = row["answer"] == "高"
            prior = next(
                (
                    a
                    for a in reversed(g["attempts"])
                    if a.get("result", {}).get("demonstrated")
                    and a["result"]["level"] == level
                    and task_for(g, a["task_id"])["key"] == "branch-0"
                ),
                None,
            )
            if prior and not row["answer"]:
                row.update(passed=True, source=prior["id"], kind="reused_evidence")
            g["diagnostics"].append(row)
            return row
        if act == "diagnostic-appeals":
            diagnostic = find(g["diagnostics"], string(p, "diagnostic_id"))
            row = {
                "id": uid(),
                "reason": string(p, "reason"),
                "original_passed": diagnostic["passed"],
                "created_at": now(),
                "status": "open",
            }
            diagnostic.setdefault("appeals", []).append(row)
            row["job_id"] = db.enqueue(
                g,
                "diagnostic_appeal",
                {"diagnostic_id": diagnostic["id"], "appeal_id": row["id"]},
            )
            return row
        if act == "plans":
            if "base_plan" in p:
                return revise(g, p)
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
            if status in ("completed", "archived"):
                demonstrated = demonstrated_skills(g)
                g["unmet"] = (
                    [
                        t["title"]
                        for t in active(g)["tasks"]
                        if t.get("required", True)
                        and (t["key"], t["rubric"]["level"]) not in demonstrated
                    ]
                    if g.get("active_plan_id")
                    else []
                )
                if status == "completed" and g["unmet"] and not p.get("end_early"):
                    fail("UNMET_TASKS")
                for r in g["runs"]:
                    if r["node"] != "completed":
                        from .learning import wait

                        if r.get("attempt_id"):
                            a = find(g["attempts"], r["attempt_id"])
                            if a["status"] == "awaiting_answer":
                                a["status"] = "invalidated"
                        if not r.get("schedule_id"):
                            task_for(g, r["task_id"])["status"] = "ended"
                        r["ended_at"] = now()
                        wait(r, "completed")
                        r["review_job"] = db.enqueue(g, "review", {"run_id": r["id"]})
                        event(g, "task.ended", r["id"])
            g["status"] = status
            event(g, "goal." + status, g["id"])
            return {"status": status}
    if domain == "profiles" and act == "decision":
        row = find(g["profiles"], id)
        ok = decision(row, p)
        row["status"] = "confirmed" if ok else "rejected"
        if ok:
            g["profile_id"] = id
            if p.get("save_global") is True:
                db.sql(
                    "INSERT INTO global_profile VALUES(?,?,?,?)",
                    uid(),
                    g["owner"],
                    json.dumps(row["fields"]),
                    now(),
                )
        return row
    if domain == "plans" and act == "decision":
        row = find(g["plans"], id)
        if decision(row, p):
            if any(r["node"] != "completed" for r in g["runs"]):
                fail("OPEN_RUN", 409)
            if g.get("active_plan_id"):
                if "base_task_states" in row and (
                    row["parent_id"] != g["active_plan_id"]
                    or row["base_task_states"]
                    != {t["id"]: t["status"] for t in active(g)["tasks"]}
                ):
                    fail("STALE_PLAN", 409)
                active(g)["status"] = "superseded"
            else:
                event(g, "goal.confirmed", g["id"])
            for field in ("objective", "deadline"):
                if field in row:
                    g[field] = row[field]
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
    if domain == "schedules" and act == "runs":
        feature("reviews")
        scheduled = find(g["schedules"], id)
        if scheduled["paused"] or scheduled["revision"] != p.get("due_revision"):
            fail("STALE_REVIEW", 409)
        if any(
            r.get("schedule_id") == id and r["node"] != "completed" for r in g["runs"]
        ):
            fail("REVIEW_ALREADY_OPEN", 409)
        run = start(g, scheduled["task_id"], {}, review_schedule=scheduled)
        if run["node"] == "teach":
            return run_action(
                db, g, run, {"action": "assess", "wait_id": run["wait_id"]}
            )
        return run
    if domain == "tasks" and act == "runs":
        return start(g, id, p)
    if domain == "runs" and act == "recover":
        return recover_run(db, g, find(g["runs"], id))
    if domain == "runs" and act == "propose-question":
        return propose_question(
            g, find(g["runs"], id), p.get("message_index"), p.get("task_id")
        )
    if (domain, act) in (("attempts", "submit"), ("runs", "actions")):
        if domain == "attempts":
            a = find(g["attempts"], id)
            r = attempt_run(g, a)
            if r.get("attempt_id") != id:
                fail("STALE_ATTEMPT", 409)
            p = {"action": "submit", "payload": p, "wait_id": p.get("wait_id")}
        else:
            r = find(g["runs"], id)
        if not valid_wait(r, latest_wait(db, g, r)):
            fail("RECOVERY_REQUIRED", 409)
        result = run_action(db, g, r, p)
        if p.get("action") == "submit":
            schedule(g, find(g["attempts"], r["attempt_id"]))
        return result
    if domain == "runs" and act == "heartbeat":
        r = find(g["runs"], id)
        if not valid_wait(r, latest_wait(db, g, r)):
            fail("RECOVERY_REQUIRED", 409)
        if g["status"] != "active" or r["node"] in ("paused", "completed"):
            fail("INACTIVE_RUN", 409)
        r["heartbeat_at"] = now()
        return {"node": r["node"], "heartbeat_at": r["heartbeat_at"]}
    if domain == "attempts" and act == "attachments":
        a = find(g["attempts"], id)
        if a["status"] != "awaiting_answer" or attempt_run(g, a)["node"] != "assess":
            fail("ATTEMPT_CLOSED", 409)
        encoded = string(p, "base64", limit=4_000_000)
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError:
            fail("INVALID_ATTACHMENT")
        if raw.startswith(bytes.fromhex("89504e470d0a1a0a")):
            mime = "image/png"
        elif raw.startswith(bytes.fromhex("ffd8ff")):
            mime = "image/jpeg"
        else:
            fail("UNSUPPORTED_IMAGE")
        items = a.setdefault("attachments", [])
        if len(items) >= 3:
            fail("ATTACHMENT_LIMIT")
        ref = {
            "id": uid(),
            "kind": "self_report",
            "title": string(p, "title", limit=200),
            "mime": mime,
        }
        db.sql(
            "INSERT INTO attachment VALUES(?,?,?,?,?)",
            ref["id"],
            g["owner"],
            g["id"],
            mime,
            encoded,
        )
        items.append(ref)
        return ref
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
            db.sql(
                "INSERT INTO deleted_scope VALUES(?,?,?) ON CONFLICT DO NOTHING",
                id,
                "memory",
                now(),
            )
            key = memory_key(row)
            if key not in g.setdefault("suppressed_items", []):
                g["suppressed_items"].append(key)
            g["memories"].remove(row)
            return {"deleted": id}
        else:
            fail("INVALID_ACTION")
        return row
    if domain == "documents" and method == "DELETE":
        feature("documents")
        db.sql(
            "INSERT INTO deleted_scope VALUES(?,?,?) ON CONFLICT DO NOTHING",
            id,
            "document",
            now(),
        )
        doc = find(g["documents"], id)
        g["documents"].remove(doc)
        integration.forget_reference(db, g, id, "document")
        db.sql(
            "DELETE FROM job WHERE goal_id=? AND kind='index' AND id=?",
            g["id"],
            doc["job_id"],
        )
        return {"deleted": id}
    if domain == "goals" and act == "documents":
        feature("documents")
        title = string(p, "title")
        fmt = p.get("format", "text")
        if fmt not in ("pdf", "markdown", "text", "code", "web"):
            fail("INVALID_FORMAT")
        if fmt == "web" and p.get("licensed") is not True:
            fail("LICENSE_REQUIRED")
        content = (
            string(p, "base64", limit=4_000_000)
            if fmt == "pdf"
            else string(p, "text", limit=500000)
        )
        doc = {
            "id": uid(),
            "title": title,
            "revision": uid(),
            "status": "queued",
            "chunks": [],
        }
        g["documents"].append(doc)
        doc["job_id"] = db.enqueue(
            g, "index", {"id": doc["id"], "format": fmt, "content": content}
        )
        return doc
    if domain == "goals" and act == "concept-edges":
        return edge(g, p)
    if domain == "goals" and act == "strategies":
        feature("strategies")
        history = g["strategy_history"]
        decision_kind = p.get("decision", "accept")
        if decision_kind not in ("accept", "reject", "undo"):
            fail("INVALID_DECISION")
        strategy = p.get("strategy")
        template = None
        revision = STRATEGY_REVISION
        if decision_kind == "undo":
            latest = next(
                (r for r in reversed(history) if r.get("decision") != "reject"), None
            )
            if (
                not latest
                or latest["id"] != p.get("selection_id")
                or latest.get("decision") == "undo"
            ):
                fail("STALE_SELECTION", 409)
            strategy = latest["previous"]
            template = latest.get("previous_template")
            revision = latest.get("previous_revision", STRATEGY_REVISION)
        if not isinstance(strategy, str) or strategy not in STRATEGIES:
            fail("INVALID_STRATEGY")
        row = {
            "id": uid(),
            "previous": g["strategy"],
            "strategy": strategy,
            "template": template or STRATEGIES[strategy],
            "template_revision": revision,
            "previous_template": g.get("strategy_template", STRATEGIES[g["strategy"]]),
            "previous_revision": g.get("strategy_revision", STRATEGY_REVISION),
            "decision": decision_kind,
            "at": now(),
        }
        if decision_kind == "undo":
            row["undoes"] = latest["id"]
        history.append(row)
        if decision_kind != "reject":
            g.update(
                strategy=strategy,
                strategy_template=row["template"],
                strategy_revision=revision,
            )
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


@app.post(API + "/{path:path}", operation_id="teaching_post_command")
@app.patch(API + "/{path:path}", operation_id="teaching_patch_command")
@app.delete(API + "/{path:path}", operation_id="teaching_delete_command")
def command(
    path: str, req: Request, response: Response, p: dict = Body(default_factory=dict)
):
    parts = path.split("/")
    domain, id, act = (parts + ["", ""])[:3]
    if domain == "runs" and act == "recover":
        req.state.operation = "recover_run"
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
            req.state.replayed = True
            return json.loads(old[1])
        if path == "account" and req.method == "DELETE":
            integration.forget_account(db, owner)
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
            if domain == "executions" and act == "retry" and req.method == "POST":
                feature("executions")
                if (
                    db.sql(
                        "UPDATE execution SET status='pending',result=NULL WHERE owner=? AND id=? AND status='environment_error'",
                        owner,
                        id,
                    ).rowcount
                    != 1
                ):
                    fail("NOT_RETRYABLE", 409)
                return {"id": id, "status": "pending"}
            if domain == "jobs" and act in ("cancel", "retry") and req.method == "POST":
                row = db.sql(
                    "SELECT kind,status,goal_id,payload FROM job WHERE id=? AND owner=?",
                    id,
                    owner,
                ).fetchone()
                if not row:
                    fail("NOT_FOUND", 404)
                kind, status, gid, raw = row
                if act == "cancel":
                    if kind != "index" or status not in (
                        "pending",
                        "running",
                        "failed_retryable",
                    ):
                        fail("NOT_CANCELLABLE", 409)
                    status = "cancelled"
                    db.sql("DELETE FROM index_lease WHERE id=?", id)
                    db.sql(
                        "UPDATE job SET status=?,payload='{}' WHERE id=?", status, id
                    )
                else:
                    if status != "failed_retryable":
                        fail("NOT_RETRYABLE", 409)
                    status = "pending"
                    db.sql("UPDATE job SET status=? WHERE id=?", status, id)
                if kind == "index":
                    feature("documents")
                    goal = db.goal(owner, gid)
                    find(goal["documents"], json.loads(raw)["id"])["status"] = (
                        "queued" if status == "pending" else status
                    )
                    goal["version"] += 1
                    db.save(goal)
                result = {"id": id, "status": status}
                db.sql(
                    "INSERT INTO receipt VALUES(?,?,?,?,?,?)",
                    owner,
                    op,
                    key,
                    fingerprint,
                    json.dumps(result),
                    gid,
                )
                return result
            if not id and domain in ("concept-edges", "documents", "executions"):
                domain, id, act = "goals", p.get("goal_id", ""), domain
            g = owned(db, owner, domain, id)
            version = g["version"]
            if domain == "runs":
                version = find(g["runs"], id)["version"]
                req.state.run_id = id
            if version != p.get("expected_version"):
                return JSONResponse(
                    {
                        "code": "STALE_VERSION",
                        "retryable": False,
                        "trace_id": req.state.trace_id,
                        "current_version": version,
                        "state_path": API + "/goals/" + g["id"],
                    },
                    409,
                )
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
            heartbeat = (domain, act) == ("runs", "heartbeat")
            if not heartbeat:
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
            if not heartbeat:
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
