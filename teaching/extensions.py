import os
import re
from datetime import datetime, timedelta, timezone

from .db import fail, uid
from .learning import active, demonstrated_skills, find, string, task_for

FEATURES = {"documents", "concepts", "reviews", "strategies", "analytics", "executions"}
STRATEGIES = {
    "案例优先": "从给定的输入输出开始，对照规则找出边界。",
    "概念优先": "先解释严格小于与小于等于的区别，再处理输入。",
    "项目驱动": "把规则当作报警器的一项验收要求，逐项核对。",
    "苏格拉底式": "等于阈值的读数应该落入哪一个分支？",
    "错题补救": "回看最近一次失败的分项，再代入边界值。",
}
DAYS = [1, 3, 7, 14, 30]


def enabled():
    return (
        set(
            os.getenv(
                "TEACHING_FEATURES", "documents,concepts,reviews,strategies,analytics"
            ).split(",")
        )
        & FEATURES
    )


def feature(name):
    if name not in enabled():
        fail("FEATURE_DISABLED", 404)


def edge(g, p):
    feature("concepts")
    src, dst = string(p, "from"), string(p, "to")
    kind = p.get("kind")
    concepts = {t["concept"] for t in active(g)["tasks"]}
    if (
        src not in concepts
        or dst not in concepts
        or src == dst
        or kind not in {"required", "recommended", "related"}
    ):
        fail("INVALID_EDGE")
    edges = g["concept_edges"]
    row = {"from": src, "to": dst, "kind": kind}
    if row in edges:
        return row
    if kind == "required":
        stack, seen = [dst], set()
        while stack:
            n = stack.pop()
            if n == src:
                fail("PREREQUISITE_CYCLE")
            if n not in seen:
                seen.add(n)
                stack.extend(
                    e["to"] for e in edges if e["from"] == n and e["kind"] == "required"
                )
    edges.append(row)
    return row


def index_document(g, p):
    doc = find(g["documents"], p["id"])
    chunks = []
    pages = p.get("pages")
    if pages is None:
        if p.get("format") == "pdf":
            import base64
            import io
            from pypdf import PdfReader

            reader = PdfReader(
                io.BytesIO(base64.b64decode(p["content"], validate=True))
            )
            if len(reader.pages) > 200:
                fail("PAGE_LIMIT")
            pages = [page.extract_text() or "" for page in reader.pages]
        else:
            pages = [p["content"]]
    for page, body in enumerate(pages, 1):
        for offset in range(0, len(body), 800):
            chunks.append(
                {
                    "id": uid(),
                    "page": page,
                    "offset": offset,
                    "text": body[offset : offset + 800],
                }
            )
    doc.update(chunks=chunks, status="indexed")


def search(g, query):
    feature("documents")
    terms = re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]", query.lower())
    hits = []
    for doc in g["documents"]:
        for c in doc.get("chunks", []):
            score = sum(c["text"].lower().count(t) for t in set(terms))
            if score:
                hits.append(
                    (
                        score,
                        {
                            "document_id": doc["id"],
                            "title": doc["title"],
                            "revision": doc["revision"],
                            **c,
                        },
                    )
                )
    return [item for _, item in sorted(hits, key=lambda x: -x[0])[:8]]


def schedule(g, a):
    if "reviews" not in enabled():
        return
    task = task_for(g, a["task_id"])
    key = task["key"]
    level = a["result"]["level"]
    s = next(
        (s for s in g["schedules"] if s["key"] == key and s["level"] == level), None
    )
    run = find(g["runs"], a["run_id"])
    if run.get("schedule_id") and (
        not s or run["schedule_id"] != s["id"] or run["due_revision"] != s["revision"]
    ):
        return
    if s is None:
        if a["result"]["demonstrated"]:
            g["schedules"].append(
                {
                    "id": uid(),
                    "key": key,
                    "level": level,
                    "task_id": task["id"],
                    "step": 0,
                    "due_at": (
                        datetime.now(timezone.utc) + timedelta(days=1)
                    ).isoformat(),
                    "paused": False,
                    "revision": 1,
                    "eligible_at": (
                        datetime.fromisoformat(a["submitted_at"]) + timedelta(days=1)
                    ).isoformat(),
                    "retained": False,
                    "source": a["id"],
                }
            )
    elif (
        not s["paused"]
        and max(s["due_at"], s.get("eligible_at", s["due_at"]))
        <= a.get("created_at", a["submitted_at"])
        and a["assistance"] == "independent"
        and not a["external_help"]
        and a["result"]["status"] in ("passed", "not_passed")
    ):
        passed = a["result"]["demonstrated"]
        s["step"] = max(0, min(4, s["step"] + (1 if passed else -1)))
        s.update(
            eligible_at=(
                datetime.fromisoformat(a["submitted_at"]) + timedelta(days=1)
            ).isoformat(),
            retained=passed,
            tested=True,
            source=a["id"],
            revision=s["revision"] + 1,
            due_at=(
                datetime.now(timezone.utc) + timedelta(days=DAYS[s["step"]])
            ).isoformat(),
        )


def analytics(g):
    feature("analytics")
    graded = [a for a in g["attempts"] if "result" in a]
    rows = [a for a in graded if a.get("assessment_kind", "task") == "task"]
    groups = {}
    weeks = {}
    seen = set()
    observed = set()
    for a in sorted(rows, key=lambda item: item["submitted_at"]):
        r = a["result"]
        skill = (task_for(g, a["task_id"])["key"], r["level"])
        observed.add(skill)
        day = datetime.fromisoformat(a["submitted_at"]).astimezone(timezone.utc).date()
        monday = (day - timedelta(days=day.weekday())).isoformat()
        week = weeks.setdefault(
            monday, {"attempt_ids": [], "first_independent_attempt_ids": []}
        )
        week["attempt_ids"].append(a["id"])
        if r["demonstrated"] and skill not in seen:
            seen.add(skill)
            week["first_independent_attempt_ids"].append(a["id"])
        name = r["level"] + "/" + r["rubric_revision"]
        group = groups.setdefault(
            name,
            {
                "attempt_ids": [],
                "independent_pass": 0,
                "assisted_pass": 0,
                "scorable_independent": 0,
                "insufficient": 0,
            },
        )
        group["attempt_ids"].append(a["id"])
        group["independent_pass"] += int(r["demonstrated"])
        group["assisted_pass"] += int(r["status"] == "passed" and not r["demonstrated"])
        group["scorable_independent"] += int(
            r["assistance"] == "independent" and r["status"] != "insufficient_evidence"
        )
        group["insufficient"] += int(r["status"] == "insufficient_evidence")
    planned = (
        {(t["key"], t["rubric"]["level"]) for t in active(g)["tasks"]}
        if g.get("active_plan_id")
        else set()
    )
    return {
        "metric_version": "2",
        "weeks": weeks,
        "evidence_completeness": {
            "complete": sum(
                a["result"]["status"] != "insufficient_evidence" for a in rows
            ),
            "submitted": len(rows),
        },
        "groups": groups,
        "sample": len(rows),
        "review_attempt_ids": [
            a["id"] for a in graded if a.get("assessment_kind") == "review"
        ],
        "retests": len(rows) - len(observed),
        "coverage": {
            "demonstrated": len(demonstrated_skills(g) & planned),
            "planned": len(planned),
        },
        "estimated_minutes": sum(t["minutes"] for t in active(g)["tasks"])
        if g.get("active_plan_id")
        else 0,
        "retention": {
            "retained": sum(s["retained"] for s in g["schedules"]),
            "tested": sum(
                s["revision"] > 1 and s.get("tested", False) for s in g["schedules"]
            ),
        },
    }
