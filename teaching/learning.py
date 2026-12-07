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

MEMORY_SECTIONS = {"performance": "学生表现", "route_fit": "路线适配"}


def memory_key(memory):
    return [
        memory.get("category", "performance"),
        memory["key"],
        memory.get("level", "L3"),
    ]


def memory_enabled(g, category):
    return g.get("memory_enabled", True) and g.get("memory_categories", {}).get(
        category, category == "performance"
    )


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
        "memory_categories": {"performance": True, "route_fit": True},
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
    level = find(g["profiles"], g["profile_id"]).get("target_level", "L3")
    assessments = [d for d in g["diagnostics"] if d.get("level", "L3") == level]
    assumptions = (
        [] if assessments and assessments[-1]["passed"] else ["单阈值判断尚待验证"]
    )
    row = plan(g, assumptions, level)
    validate_plan(row)
    for prior in g["plans"]:
        if prior["status"] == "pending_confirmation":
            prior["status"] = "superseded"
    g["plans"].append(row)
    return row


def revise(g, p):
    from .course import rubric_for
    from datetime import date

    prior = active(g)
    if p.get("base_plan") != prior["id"]:
        fail("STALE_PLAN", 409)
    if any(r["node"] != "completed" for r in g["runs"]):
        fail("OPEN_RUN", 409)
    row = deepcopy(prior)
    changes = []
    for key in ("objective", "deadline"):
        before = g.get(key, "")
        after = string(p, key, required=key == "objective") if key in p else before
        if key == "deadline" and after:
            try:
                date.fromisoformat(after)
            except ValueError:
                fail("INVALID_DEADLINE")
        row[key] = after
        if before != after:
            changes.append({"field": key, "from": before, "to": after})
    edits = p.get("tasks", {})
    if not isinstance(edits, dict) or set(edits) - {t["id"] for t in row["tasks"]}:
        fail("INVALID_TASKS")
    mapping = {t["id"]: uid() for t in row["tasks"]}
    for task in row["tasks"]:
        edit = edits.get(task["id"], {})
        if not isinstance(edit, dict) or set(edit) - {
            "required",
            "depends_on",
            "level",
        }:
            fail("INVALID_TASK_EDIT")
        for field, value in edit.items():
            old = task["rubric"]["level"] if field == "level" else task.get(field, True)
            if field == "level":
                if not isinstance(value, str) or value not in LEVELS:
                    fail("INVALID_LEVEL")
                task.update(rubric=rubric_for(value), definition=LEVELS[value])
                if value != old:
                    task["status"] = "pending"
            elif field == "required":
                if type(value) != bool:
                    fail("INVALID_TASK_EDIT")
                task[field] = value
            else:
                if not isinstance(value, list) or any(
                    not isinstance(i, str) or i not in mapping for i in value
                ):
                    fail("INVALID_DEPENDENCY")
                task[field] = list(dict.fromkeys(value))
            if value != old:
                changes.append(
                    {"task": task["title"], "field": field, "from": old, "to": value}
                )
        task["depends_on"] = [mapping[i] for i in task["depends_on"]]
        task["id"] = mapping[task["id"]]
    if not changes:
        fail("NO_CHANGES")
    row.update(
        id=uid(),
        parent_id=prior["id"],
        base_task_states={t["id"]: t["status"] for t in prior["tasks"]},
        status="pending_confirmation",
        diff=changes,
    )
    validate_plan(row)
    for draft in g["plans"]:
        if draft["status"] == "pending_confirmation":
            draft["status"] = "superseded"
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


def latest_wait(db, g, run):
    return db.sql(
        "SELECT wait_id,version,node FROM checkpoint WHERE owner=? AND goal_id=? AND run_id=? ORDER BY version DESC LIMIT 1",
        g["owner"],
        g["id"],
        run["id"],
    ).fetchone()


def valid_wait(run, checkpoint):
    return bool(
        checkpoint
        and tuple(checkpoint)
        == (run.get("wait_id"), run.get("version"), run.get("node"))
        and run.get("node") in ACTIONS
        and run.get("next_actions") == ACTIONS[run["node"]]
    )


def attempt_run(g, attempt):
    run = find(g["runs"], attempt["run_id"])
    while run.get("replaced_by"):
        run = find(g["runs"], run["replaced_by"])
    return run


def recover_run(db, g, old):
    checkpoint = latest_wait(db, g, old)
    if (
        valid_wait(old, checkpoint)
        or old.get("replaced_by")
        or g["status"] != "active"
        or old["plan_id"] != g.get("active_plan_id")
    ):
        fail("RECOVERY_UNAVAILABLE", 409)
    checkpoints = db.sql(
        "SELECT wait_id,version,node FROM checkpoint WHERE owner=? AND goal_id=? AND run_id=? ORDER BY version DESC",
        g["owner"],
        g["id"],
        old["id"],
    ).fetchall()
    source = next((cp for cp in checkpoints if cp[2] in ACTIONS), None)
    if not source or source[2] == "completed":
        fail("NO_RECOVERABLE_WAIT", 409)
    origins = [*old.get("prior_run_ids", []), old["id"]]
    attempt = next(
        (
            a
            for a in reversed(g["attempts"])
            if a["run_id"] in origins and a["task_id"] == old["task_id"]
        ),
        None,
    )
    node = source[2]
    resumed_node = (
        next(
            (
                cp[2]
                for cp in checkpoints
                if cp[2] in ("teach", "assess", "report", "case_failed")
            ),
            None,
        )
        if node == "paused"
        else node
    )
    if resumed_node in ("assess", "report"):
        if not attempt or attempt["status"] not in ("graded", "awaiting_answer"):
            fail("NO_RECOVERABLE_ATTEMPT", 409)
        resumed_node = "report" if "result" in attempt else "assess"
    if resumed_node is None:
        fail("NO_RECOVERABLE_WAIT", 409)
    replacement = deepcopy(old)
    replacement.update(
        id=uid(), version=0, prior_run_ids=origins, recovered_checkpoint_id=source[0]
    )
    if attempt:
        replacement["attempt_id"] = attempt["id"]
    if node == "paused":
        replacement["resume_node"] = resumed_node
    wait(replacement, "paused" if node == "paused" else resumed_node)
    old["version"] = max(old["version"], source[1])
    old["replaced_by"] = replacement["id"]
    old["interrupted_node"] = old.get("node")
    wait(old, "completed")
    g["runs"].append(replacement)
    return replacement


def adjust(g, row, choice):
    prior = active(g)
    if choice == "reject" and row["status"] == "pending_confirmation":
        row["status"] = "rejected"
        return row
    undo = choice == "undo" and row["status"] == "accepted"
    base = row.get("applied_plan_id") if undo else row["plan_id"]
    if prior["id"] != base or any(r["node"] != "completed" for r in g["runs"]):
        fail("STALE_PLAN", 409)
    old = find(prior["tasks"], row.get("applied_task_id") if undo else row["task_id"])
    if old["status"] != "pending":
        fail("TASK_STARTED", 409)
    if not undo:
        decision(row, {"decision": choice})
    revised = deepcopy(prior)
    field = row.get("field", "minutes")
    new_value = row["from"] if undo else row["to"]
    mapping = {t["id"]: uid() for t in revised["tasks"]}
    for t in revised["tasks"]:
        if t["id"] == old["id"]:
            t[field] = new_value
        t["depends_on"] = [mapping[k] for k in t["depends_on"]]
        t["id"] = mapping[t["id"]]
    revised.update(
        id=uid(),
        parent_id=prior["id"],
        base_version=g["version"] - 1,
        diff=[
            {
                "task": old["key"],
                "field": field,
                "from": old.get(field),
                "to": new_value,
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
    from .course import CaseReviewFailed

    try:
        return lesson(task), "teach"
    except CaseReviewFailed as exc:
        return {
            "id": uid(),
            "quality": {
                "version": "routing-review-2",
                "status": "failed",
                "attempts": len(exc.reasons),
                "previous_failures": exc.reasons,
            },
        }, "case_failed"


def propose_question(g, run, index, task_id):
    if type(index) != int or not 0 <= index < len(run["messages"]):
        fail("UNKNOWN_QUESTION")
    message = run["messages"][index]
    if message["kind"] != "ask" or not message["text"]:
        fail("UNKNOWN_QUESTION")
    target = find(active(g)["tasks"], task_id)
    if target["status"] != "pending":
        fail("TASK_STARTED", 409)
    source = {"run_id": run["id"], "message_index": index, "text": message["text"]}
    before = target.get("questions", [])
    if source in before:
        fail("QUESTION_ALREADY_PLANNED", 409)
    row = {
        "id": uid(),
        "plan_id": g["active_plan_id"],
        "task_id": task_id,
        "field": "questions",
        "from": before,
        "to": [*before, source],
        "status": "pending_confirmation",
    }
    g["adjustments"].append(row)
    return row


def start(g, task_id, p, review_schedule=None):
    t = task_for(g, task_id) if review_schedule else find(active(g)["tasks"], task_id)
    if g["status"] != "active" or any(
        r["node"] not in ("paused", "completed") for r in g["runs"]
    ):
        fail("GOAL_BUSY", 409)
    if not review_schedule and t["status"] == "paused":
        fail("RESUME_EXISTING_RUN", 409)
    if (
        not review_schedule
        and any(task_for(g, k)["status"] != "ended" for k in t["depends_on"])
        and not p.get("accept_risk")
    ):
        fail("PREREQUISITE_RISK")
    relevant_keys = {t["key"], *(task_for(g, dep)["key"] for dep in t["depends_on"])}
    records = [
        a
        for a in g["attempts"]
        if "result" in a
        and a["status"] == "graded"
        and task_for(g, a["task_id"])["key"] in relevant_keys
        and a["result"]["level"] == t["rubric"]["level"]
    ]
    context = {
        "profile_id": g.get("profile_id"),
        "plan_id": g["active_plan_id"],
        "rubric_revision": t["rubric"]["revision"],
        "provider": "routing-local",
        "prompt_revision": "routing-prompts-1",
        "model_tokens": 0,
        "evidence_ids": [a["id"] for a in records[-4:]],
        "memory_ids": [
            m["id"]
            for m in g["memories"]
            if m["key"] == t["concept"]
            and m.get("level", "L3") == t["rubric"]["level"]
            and memory_enabled(g, m.get("category", "performance"))
        ],
        "omitted_count": max(0, len(records) - 4),
        "trim_reason": "保留当前任务及直接先修任务最近四次同层级验收",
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
    if review_schedule:
        r.update(
            schedule_id=review_schedule["id"], due_revision=review_schedule["revision"]
        )
    else:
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
            "assessment_kind": "review" if r.get("schedule_id") else "task",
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
        message = {
            "kind": action,
            "text": string(data, "text", False),
            "reply": answer,
            "at": now(),
        }
        if action == "ask" and data.get("use_documents") is True:
            from .extensions import cite_sources

            query_id, count = cite_sources(db, g, string(data, "text"))
            message.update(
                source_query_id=query_id,
                source_count=count,
                reply="请展开引用，核对原文与资料版本。"
                if count
                else "当前目标资料中未找到可引用的片段，暂时无法从资料确认答案。",
            )
        r["messages"].append(message)
    elif action == "switch_case":
        r.setdefault("prior_lessons", []).append(r["lesson"])
        r["lesson"], node = choose_lesson(t)
    elif action == "pause":
        r["resume_node"] = node
        if not r.get("schedule_id"):
            t["status"] = "paused"
        node = "paused"
    elif action == "resume":
        if any(
            other["id"] != r["id"] and other["node"] not in ("completed", "paused")
            for other in g["runs"]
        ):
            fail("GOAL_BUSY", 409)
        node = r["resume_node"]
        if not r.get("schedule_id"):
            t["status"] = "in_progress"
    elif action == "submit":
        a = find(g["attempts"], r["attempt_id"])
        if a["status"] != "awaiting_answer" or "result" in a:
            fail("ATTEMPT_CLOSED", 409)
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
        if not r.get("schedule_id"):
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
    for category, section_name in MEMORY_SECTIONS.items():
        key = [category, concept, level]
        if not memory_enabled(g, category) or key in g.get("suppressed_items", []):
            continue
        section = next((s for s in row["sections"] if s["name"] == section_name), None)
        if section is None:
            continue
        memory = next((m for m in g["memories"] if memory_key(m) == key), None)
        if memory is None:
            memory = {"id": uid(), "key": concept, "level": level, "category": category}
            g["memories"].append(memory)
        if not memory.get("corrected"):
            memory.update(
                value=section["text"],
                basis=section["kind"],
                source=row["source"],
                review_id=row["id"],
            )
    g["memory_watermark"] = row["id"]


def review(g, run_id):
    r = find(g["runs"], run_id)
    if any(x["run_id"] == run_id for x in g["reviews"]):
        return
    sources = {*r.get("prior_run_ids", []), run_id}
    attempts = [a for a in g["attempts"] if a["run_id"] in sources and "result" in a]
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
    if (
        not result.get("demonstrated")
        and not r.get("schedule_id")
        and r["plan_id"] == g.get("active_plan_id")
        and g["status"] == "active"
    ):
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
            authorization = g.get("timing_authorization")
            if (
                authorization
                and authorization["enabled"]
                and all(item["node"] == "completed" for item in g["runs"])
            ):
                suggestion = g["adjustments"][-1]
                suggestion["authorization_id"] = authorization["id"]
                adjust(g, suggestion, "accept")
    event(g, "review.committed", row["id"])
