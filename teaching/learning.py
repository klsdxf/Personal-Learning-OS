from copy import deepcopy

from .course import (
    LEVELS,
    expected_answers,
    grade,
    lesson,
    plan,
    problem,
    validate_plan,
)
from .db import fail, now, uid


def new_goal(owner, objective, constraints):
    return {
        "id": uid(),
        "created_at": now(),
        "owner": owner,
        "objective": objective,
        "constraints": constraints,
        "version": 1,
        "status": "draft",
        "profiles": [],
        "diagnostics": [],
        "plans": [],
        "runs": [],
        "attempts": [],
        "reviews": [],
        "memories": [],
        "suppressed": [],
        "adjustments": [],
        "history": [],
        "concept_edges": [],
        "schedules": [],
        "documents": [],
        "strategy": "案例优先",
        "strategy_history": [],
    }


def find(rows, id):
    for row in rows:
        if row["id"] == id:
            return row
    fail("NOT_FOUND", 404)


def active(g):
    return find(g["plans"], g.get("active_plan_id"))


def demonstrated_skills(g):
    return {
        (task_for(g, a["task_id"])["key"], a["result"]["level"])
        for a in g["attempts"]
        if a.get("result", {}).get("demonstrated")
    }


def task_for(g, id):
    for p in g["plans"]:
        for t in p["tasks"]:
            if t["id"] == id:
                return t
    fail("NOT_FOUND", 404)


def string(data, key, required=True, limit=4000):
    v = data.get(key, "")
    if not isinstance(v, str) or len(v) > limit or (required and not v.strip()):
        fail("INVALID_" + key.upper())
    return v.strip()


def event(g, kind, ref):
    g["history"].append(
        {"id": uid(), "type": kind, "ref": ref, "at": now(), "version": g["version"]}
    )


def profile(g, p):
    fields = {
        k: {
            "value": string(p, k, False),
            "source": "self_report" if p.get(k) else "unknown",
        }
        for k in ("level", "standard")
    }
    target = p.get("target_level", "L3")
    if not isinstance(target, str) or target not in LEVELS:
        fail("INVALID_LEVEL")
    row = {"id": uid(), "fields": fields, "target_level": target, "status": "draft"}
    g["profiles"].append(row)
    return row


def decision(row, p):
    if row["status"] not in ("draft", "pending_confirmation") or p.get(
        "decision"
    ) not in ("accept", "reject"):
        fail("INVALID_DECISION")
    return p["decision"] == "accept"


def propose(g):
    if not g.get("profile_id"):
        fail("PROFILE_REQUIRED")
    assumptions = (
        []
        if g["diagnostics"] and g["diagnostics"][-1]["passed"]
        else ["单阈值判断尚待验证"]
    )
    row = plan(
        g, assumptions, find(g["profiles"], g["profile_id"]).get("target_level", "L3")
    )
    validate_plan(row)
    for prior in g["plans"]:
        if prior["status"] == "pending_confirmation":
            prior["status"] = "superseded"
    g["plans"].append(row)
    return row


ACTIONS = {
    "teach": ["ask", "hint", "reveal", "switch_case", "assess", "pause", "skip", "end"],
    "assess": ["submit", "clarify", "hint", "guide", "reveal", "pause", "end"],
    "case_failed": ["switch_case", "skip", "end"],
    "paused": ["resume"],
    "report": ["assess", "relearn", "end"],
    "completed": [],
}


def wait(run, node):
    run.update(
        heartbeat_at=now(),
        node=node,
        wait_id=uid(),
        next_actions=ACTIONS[node],
        version=run["version"] + 1,
    )


def adjust(g, row, choice):
    prior = active(g)
    undo = choice == "undo" and row["status"] == "accepted"
    base = row.get("applied_plan_id") if undo else row["plan_id"]
    if prior["id"] != base or any(r["node"] != "completed" for r in g["runs"]):
        fail("STALE_PLAN", 409)
    old = find(prior["tasks"], row.get("applied_task_id") if undo else row["task_id"])
    if old["status"] != "pending":
        fail("TASK_STARTED", 409)
    if not undo and not decision(row, {"decision": choice}):
        row["status"] = "rejected"
        return row
    revised = deepcopy(prior)
    mapping = {t["id"]: uid() for t in revised["tasks"]}
    for t in revised["tasks"]:
        if t["id"] == old["id"]:
            t["minutes"] = row["from"] if undo else row["to"]
        t["depends_on"] = [mapping[k] for k in t["depends_on"]]
        t["id"] = mapping[t["id"]]
    revised.update(
        id=uid(),
        parent_id=prior["id"],
        base_version=g["version"] - 1,
        diff=[
            {
                "task": old["key"],
                "from": old["minutes"],
                "to": row["from"] if undo else row["to"],
            }
        ],
    )
    validate_plan(revised)
    prior["status"] = "superseded"
    g["plans"].append(revised)
    g.update(active_plan_id=revised["id"], plan_version=g.get("plan_version", 0) + 1)
    for s in g["schedules"]:
        s["task_id"] = mapping.get(s["task_id"], s["task_id"])
    row.update(
        status="undone" if undo else "accepted",
        applied_plan_id=revised["id"],
        applied_task_id=mapping[old["id"]],
    )
    event(g, "plan.confirmed", revised["id"])
    return row


def choose_lesson(task):
    from fastapi import HTTPException

    try:
        return lesson(task), "teach"
    except HTTPException as exc:
        if exc.detail != "CASE_REVIEW_FAILED":
            raise
        return {"quality": {"status": "failed", "attempts": 3}}, "case_failed"


def start(g, task_id, p):
    t = find(active(g)["tasks"], task_id)
    if g["status"] != "active" or any(
        r["node"] not in ("paused", "completed") for r in g["runs"]
    ):
        fail("GOAL_BUSY", 409)
    if t["status"] == "paused":
        fail("RESUME_EXISTING_RUN", 409)
    if any(task_for(g, k)["status"] != "ended" for k in t["depends_on"]) and not p.get(
        "accept_risk"
    ):
        fail("PREREQUISITE_RISK")
    records = [
        a
        for a in g["attempts"]
        if "result" in a
        and task_for(g, a["task_id"])["key"] == t["key"]
        and a["result"]["level"] == t["rubric"]["level"]
    ]
    context = {
        "profile_id": g.get("profile_id"),
        "plan_id": g["active_plan_id"],
        "rubric_revision": t["rubric"]["revision"],
        "evidence_ids": [a["id"] for a in records[-4:]],
        "memory_ids": [
            m["id"]
            for m in g["memories"]
            if m["key"] == t["concept"]
            and m.get("level", "L3") == t["rubric"]["level"]
            and g.get("memory_enabled", True)
        ],
        "omitted_count": max(0, len(records) - 4),
        "trim_reason": "保留最近四次同概念验收",
        "strategy": g["strategy"],
    }
    material, node = choose_lesson(t)
    r = {
        "context": context,
        "id": uid(),
        "task_id": task_id,
        "plan_id": g["active_plan_id"],
        "lesson": material,
        "messages": [],
        "version": 0,
        "risk_accepted": bool(p.get("accept_risk")),
    }
    wait(r, node)
    t["status"] = "in_progress"
    g["runs"].append(r)
    event(g, "task.started", r["id"])
    return r


def run_action(db, g, r, p):
    action = p.get("action")
    if p.get("wait_id") != r["wait_id"] or r["plan_id"] != g.get("active_plan_id"):
        fail("STALE_WAIT", 409)
    if g["status"] != "active" or action not in r["next_actions"]:
        fail("INVALID_ACTION")
    t = task_for(g, r["task_id"])
    node = r["node"]
    data = p.get("payload", {})
    if not isinstance(data, dict):
        fail("INVALID_PAYLOAD")
    if action == "assess":
        used = {
            a["question"]["threshold"]
            for a in g["attempts"]
            if a["question"]["family"] == t["key"]
        }
        a = {
            "id": uid(),
            "run_id": r["id"],
            "task_id": t["id"],
            "question": problem(t, used=used),
            "assistance": "independent",
            "hints": [],
            "created_at": now(),
            "status": "awaiting_answer",
            "appeals": [],
        }
        g["attempts"].append(a)
        r["attempt_id"] = a["id"]
        node = "assess"
    elif action in ("ask", "clarify", "hint", "guide", "reveal"):
        q = r["lesson"]
        if node == "assess":
            a = find(g["attempts"], r["attempt_id"])
            q = a["question"]
            a["hints"].append({"kind": action, "at": now()})
            levels = ["independent", "hinted", "guided", "revealed"]
            level = {"clarify": 0, "hint": 1, "guide": 2, "reveal": 3}[action]
            a["assistance"] = levels[max(level, levels.index(a["assistance"]))]
        answer = "先定位包含等号的分支，再逐个代入读数。"
        if action == "clarify":
            answer = q.get("instruction", "请按题面所列顺序输入三个标签，用空格分隔。")
        if action == "guide":
            answer = f"先比较第一个读数 {q['inputs'][0]} 和阈值 {q['threshold']}，如果严格小于阈值就选低。"
        if action == "reveal":
            answer = ("；" if q["rubric"]["level"] == "L2" else " ").join(
                expected_answers(q)
            )
        r["messages"].append(
            {
                "kind": action,
                "text": string(data, "text", False),
                "reply": answer,
                "at": now(),
            }
        )
    elif action == "switch_case":
        r.setdefault("prior_lessons", []).append(r["lesson"])
        r["lesson"], node = choose_lesson(t)
    elif action == "pause":
        r["resume_node"] = node
        t["status"] = "paused"
        node = "paused"
    elif action == "resume":
        if any(
            other["id"] != r["id"] and other["node"] not in ("completed", "paused")
            for other in g["runs"]
        ):
            fail("GOAL_BUSY", 409)
        node = r["resume_node"]
        t["status"] = "in_progress"
    elif action == "submit":
        a = find(g["attempts"], r["attempt_id"])
        answer = string(data, "answer")
        external = string(data, "external_help", False)
        a.update(
            answer=answer,
            external_help=external,
            status="graded",
            result=grade(a, answer, external),
            submitted_at=now(),
        )
        event(g, "assessment.completed", a["id"])
        node = "report"
    elif action == "relearn":
        node = "teach"
    elif action in ("skip", "end"):
        if node == "assess":
            find(g["attempts"], r["attempt_id"])["status"] = "invalidated"
        t["status"] = "skipped" if action == "skip" else "ended"
        node = "completed"
        r["ended_at"] = now()
        r["review_job"] = db.enqueue(g, "review", {"run_id": r["id"]})
        event(g, "task.ended", r["id"])
    wait(r, node)
    return r


def project_memory(g, row):
    task = task_for(g, row["task_id"])
    concept, level = task["concept"], task["rubric"]["level"]
    if not g.get("memory_enabled", True) or concept in g["suppressed"]:
        return
    memory = next(
        (
            m
            for m in g["memories"]
            if m["key"] == concept and m.get("level", "L3") == level
        ),
        None,
    )
    if not memory:
        memory = {"id": uid(), "key": concept, "level": level}
        g["memories"].append(memory)
    if not memory.get("corrected"):
        memory.update(
            value=row["sections"][0]["text"], source=row["source"], review_id=row["id"]
        )
    g["memory_watermark"] = row["id"]


def review(g, run_id):
    r = find(g["runs"], run_id)
    if any(x["run_id"] == run_id for x in g["reviews"]):
        return
    attempts = [a for a in g["attempts"] if a["run_id"] == run_id and "result" in a]
    result = attempts[-1]["result"] if attempts else {}
    source = result.get("attempt_id", run_id)
    row = {
        "id": uid(),
        "run_id": run_id,
        "task_id": r["task_id"],
        "source": source,
        "sections": [
            {
                "name": "学生表现",
                "kind": "事实",
                "text": result.get("status", "not_assessed"),
            },
            {
                "name": "教学质量",
                "kind": "事实",
                "text": f"已记录 {len(r['messages'])} 条教学互动",
            },
            {
                "name": "路线适配",
                "kind": "推断",
                "text": "可继续下一任务"
                if result.get("demonstrated")
                else "建议再练一次边界判断",
            },
        ],
    }
    g["reviews"].append(row)
    project_memory(g, row)
    if not result.get("demonstrated"):
        target = next((t for t in active(g)["tasks"] if t["status"] == "pending"), None)
        if target:
            g["adjustments"].append(
                {
                    "id": uid(),
                    "status": "pending_confirmation",
                    "plan_id": r["plan_id"],
                    "task_id": target["id"],
                    "from": target["minutes"],
                    "to": target["minutes"] + 5,
                }
            )
    event(g, "review.committed", row["id"])
