import json
import logging
import subprocess
import sys
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .db import init, tx, now, uid
from .extensions import enabled
from .learning import event, review


class Work(TypedDict):
    db: object
    goal: dict
    kind: str
    payload: dict


def project(state):
    if state["kind"] == "review":
        review(state["goal"], state["payload"]["run_id"])
    elif state["kind"] == "appeal":
        from .course import grade
        from .learning import find

        a = find(state["goal"]["attempts"], state["payload"]["attempt_id"])
        appeal = find(a["appeals"], state["payload"]["appeal_id"])
        checked = grade(a, a["answer"], a["external_help"])
        appeal.update(
            status="reviewed",
            reviewed_at=now(),
            revision=checked,
            decision="confirmed"
            if checked["criteria"] == a["result"]["criteria"]
            else "requires_manual_review",
        )
    elif state["kind"] == "diagnostic_appeal":
        from .learning import find

        diagnostic = find(
            state["goal"]["diagnostics"], state["payload"]["diagnostic_id"]
        )
        appeal = find(diagnostic["appeals"], state["payload"]["appeal_id"])
        if diagnostic.get("kind") == "reused_evidence":
            source = find(state["goal"]["attempts"], diagnostic["source"])
            passed = bool(
                source.get("result", {}).get("demonstrated")
                and source["result"]["level"] == diagnostic.get("level", "L3")
            )
        else:
            passed = diagnostic["answer"].strip() == "高"
        appeal.update(
            status="reviewed",
            reviewed_at=now(),
            decision="confirmed"
            if passed == diagnostic["passed"]
            else "requires_manual_review",
            explanation="等于 5 时不满足严格小于 5，走高分支。"
            if not diagnostic.get("source")
            else "复核原验收的独立性和层级。",
        )
    elif state["kind"] == "rebuild_memory":
        from .learning import project_memory

        for record in state["goal"]["reviews"]:
            project_memory(state["goal"], record)
    else:
        raise ValueError("Unknown job")
    return {}


graph = StateGraph(Work)
graph.add_node("project", project)
graph.add_edge(START, "project")
graph.add_edge("project", END)
workflow = graph.compile()


def tick():
    with tx(True) as db:
        # All writers acquire the account lock before reading or replacing a goal.
        ready = "(status='pending' OR (status='running' AND kind='index' AND id IN (SELECT id FROM index_lease WHERE expires<=?)))"
        cutoff = int(time.time())
        skip_index = "" if "documents" in enabled() else " AND kind<>'index'"
        row = db.sql(
            "SELECT id,owner,goal_id,kind,payload FROM job WHERE "
            + ready
            + skip_index
            + " ORDER BY created,id LIMIT 1",
            cutoff,
        ).fetchone()
        if not row:
            return False
        id, owner, gid, kind, raw = row
        if db.pg:
            db.sql("SELECT id FROM account WHERE id=? FOR UPDATE", owner)
        if (
            db.sql(
                "UPDATE job SET status='running' WHERE id=? AND " + ready, id, cutoff
            ).rowcount
            != 1
        ):
            return True
        if kind != "index":
            return commit_job(db, row)
        token = uid()
        db.sql(
            "INSERT INTO index_lease VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET token=excluded.token,expires=excluded.expires",
            id,
            token,
            int(time.time()) + 60,
        )
    return finish_index(id, owner, gid, raw, token)


def parse_document(raw):
    process = subprocess.run(
        [sys.executable, "-m", "teaching.document_parse"],
        input=raw.encode(),
        capture_output=True,
        check=True,
        timeout=25,
    )
    return json.loads(process.stdout)


def finish_index(id, owner, gid, raw, token):
    chunks = None
    try:
        chunks = parse_document(raw)
    except (ValueError, OSError, subprocess.SubprocessError):
        logging.warning("Document parsing failed for job %s", id)
    with tx(True) as db:
        if db.pg:
            db.sql("SELECT id FROM account WHERE id=? FOR UPDATE", owner)
        if not db.sql(
            "SELECT 1 FROM job JOIN index_lease USING(id) WHERE id=? AND status='running' AND token=?",
            id,
            token,
        ).fetchone():
            return True
        g = db.goal(owner, gid)
        from .learning import find

        doc = find(g["documents"], json.loads(raw)["id"])
        if chunks is None:
            doc["status"] = "failed_retryable"
            db.sql("UPDATE job SET status='failed_retryable' WHERE id=?", id)
        else:
            doc.update(chunks=chunks, status="indexed")
            db.sql("UPDATE job SET status='completed',payload='{}' WHERE id=?", id)
        db.sql("DELETE FROM index_lease WHERE id=?", id)
        g["version"] += 1
        db.save(g)
    return True


def commit_job(db, row):
    id, owner, gid, kind, raw = row
    if kind == "purge_goal":
        db.sql("DELETE FROM goal WHERE owner=? AND id=?", owner, json.loads(raw)["id"])
        db.sql("UPDATE job SET status='completed',payload='{}' WHERE id=?", id)
        return True
    if kind == "export":
        goals = db.all_goals(owner)
        for goal in goals:
            goal["source_citations"] = [
                {
                    "query_id": qid,
                    "document_id": doc,
                    "revision": rev,
                    "chunk_id": chunk,
                }
                for qid, doc, rev, chunk in db.sql(
                    "SELECT query_id,document_id,revision,chunk_id FROM source_citation WHERE owner=? AND goal_id=? ORDER BY query_id,position",
                    owner,
                    goal["id"],
                )
            ]
            goal["attachments"] = [
                {"id": r[0], "mime": r[1], "base64": r[2]}
                for r in db.sql(
                    "SELECT id,mime,encoded FROM attachment WHERE owner=? AND goal_id=?",
                    owner,
                    goal["id"],
                )
            ]
        profiles = [
            {"id": r[0], "fields": json.loads(r[1]), "created": r[2]}
            for r in db.sql(
                "SELECT id,fields,created FROM global_profile WHERE owner=? ORDER BY created",
                owner,
            )
        ]
        data = {"goals": goals, "global_profiles": profiles}
        if json.loads(raw)["format"] == "markdown":
            data = {
                "content": "# 通用画像\n"
                + json.dumps(profiles, ensure_ascii=False, indent=2)
                + "\n\n"
                + "\n\n".join(
                    "# "
                    + g["objective"]
                    + "\n\n"
                    + json.dumps(g, ensure_ascii=False, indent=2)
                    for g in goals
                )
            }
        db.sql(
            "UPDATE job SET status='completed',payload=? WHERE id=?",
            json.dumps({"expires": time.time() + 600, "data": data}),
            id,
        )
        return True
    g = db.goal(owner, gid)
    start_at = len(g["history"])
    try:
        workflow.invoke({"db": db, "goal": g, "kind": kind, "payload": json.loads(raw)})
    except Exception:
        logging.exception("Projection failed for job %s", id)
        db.sql("UPDATE job SET status='failed_retryable' WHERE id=?", id)
        return True
    g["version"] += 1
    from .integration import distribute

    distribute(db, g, start_at)
    db.save(g)
    db.sql("UPDATE job SET status='completed',payload='{}' WHERE id=?", id)
    return True


def due():
    if "reviews" not in enabled():
        return
    with tx() as db:
        keys = db.sql(
            "SELECT owner,id FROM goal WHERE id NOT IN (SELECT id FROM deleted_scope)"
        ).fetchall()
    for owner, id in keys:
        with tx(True) as db:
            if db.pg:
                db.sql("SELECT id FROM account WHERE id=? FOR UPDATE", owner)
            if not db.sql(
                "SELECT 1 FROM goal WHERE id=? AND owner=? AND id NOT IN (SELECT id FROM deleted_scope)",
                id,
                owner,
            ).fetchone():
                continue
            g = db.goal(owner, id)
            if g["status"] != "active":
                continue
            for s in g["schedules"]:
                if (
                    not s["paused"]
                    and s["due_at"] <= now()
                    and s.get("notified") != s["revision"]
                ):
                    s["notified"] = s["revision"]
                    g["version"] += 1
                    event(g, "review.due", s["id"])
                    from .integration import distribute

                    distribute(db, g, len(g["history"]) - 1)
                    db.save(g)


if __name__ == "__main__":
    init()
    scan = 0
    while True:
        if time.monotonic() >= scan:
            due()
            scan = time.monotonic() + 60
        if not tick():
            time.sleep(0.5)
