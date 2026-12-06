"""Deterministic teaching provider for the condition-routing course."""

from .db import uid, fail

CONCEPTS = ["单阈值判断", "区间判断"]
RUBRIC = {
    "revision": "branch-v1",
    "level": "L3",
    "threshold": 80,
    "criteria": [
        {"id": "below", "label": "下界之前", "weight": 0.3},
        {"id": "equal", "label": "边界值", "weight": 0.4},
        {"id": "above", "label": "上界之后", "weight": 0.3},
    ],
    "required": ["below", "equal", "above"],
    "allowed_evidence": ["submitted_labels"],
}


def plan(g, assumptions):
    tasks = []
    for i, concept in enumerate(CONCEPTS):
        tasks.append(
            {
                "id": uid(),
                "key": f"branch-{i}",
                "concept": concept,
                "domain": "条件路由",
                "title": concept + "的条件路由",
                "depends_on": [tasks[0]["id"]] if i else [],
                "minutes": 15 + 5 * i,
                "definition": "独立给出三个输入的正确分支",
                "rubric": RUBRIC,
                "goal_id": g["id"],
                "status": "pending",
            }
        )
    return {
        "id": uid(),
        "stage": "独立应用",
        "tasks": tasks,
        "status": "pending_confirmation",
        "assumptions": assumptions,
        "base_version": g["version"],
        "diff": [t["title"] for t in tasks],
    }


def validate_plan(p):
    deps = {t["id"]: set(t["depends_on"]) for t in p["tasks"]}
    for t in p["tasks"]:
        if (
            not t["definition"]
            or not t["goal_id"]
            or abs(sum(x["weight"] for x in t["rubric"]["criteria"]) - 1) > 1e-8
        ):
            fail("INVALID_PLAN")
    while deps:
        roots = {k for k, v in deps.items() if not v}
        if not roots:
            fail("INVALID_DEPENDENCY")
        deps = {k: v - roots for k, v in deps.items() if k not in roots}


def labels(n, two, inputs):
    return ["低" if x < n else "高" if not two or x > n + 5 else "中" for x in inputs]


def problem(task, practice=False, used=()):
    # Identifier determines the thresholds, so the exact question can be audited.
    id = uid()
    n = 5 + int(id[:2], 16) % 12 if practice else 20 + int(id[:4], 16) % 180
    while n in used:
        n += 1
    two = task["key"] == "branch-1"
    inputs = [n - 1, n, n + 6]
    if not practice:
        offset = int(id[-1], 16) % 3
        inputs = inputs[offset:] + inputs[:offset]
    rule = f"低于 {n} 记为低，" + (
        f"{n} 至 {n + 5}（含端点）记为中，更高记为高。" if two else "其余记为高。"
    )
    return {
        "id": id,
        "family": task["key"],
        "threshold": n,
        "two": two,
        "inputs": inputs,
        "prompt": f"为传感器读数选择报警分支。{rule} 按顺序给出 {inputs} 的标签，以空格分隔。",
        "rubric": RUBRIC,
    }


def lesson(task, factory=problem):
    for _ in range(3):
        q = factory(task, practice=True)
        if (
            isinstance(q, dict)
            and isinstance(q.get("threshold"), int)
            and isinstance(q.get("inputs"), list)
            and all(isinstance(x, int) for x in q["inputs"])
            and q.get("two") == (task["key"] == "branch-1")
            and q.get("family") == task["key"]
            and len(set(q.get("inputs", []))) == 3
            and q.get("prompt")
            and q.get("rubric") == RUBRIC
        ):
            return {
                **q,
                "example": labels(q["threshold"], q["two"], q["inputs"]),
                "quality": {
                    "version": "rules-1",
                    "checked": ["概念匹配", "三项样例", "评分规则"],
                    "unverified": ["实际设备"],
                },
            }
    fail("CASE_REVIEW_FAILED")


def grade(a, answer, external):
    q = a["question"]
    values = answer.replace("，", " ").replace(",", " ").split()
    expected = labels(q["threshold"], q["two"], q["inputs"])
    evidence = []
    for i, x in enumerate(q["inputs"]):
        key = (
            "below"
            if x < q["threshold"]
            else "equal"
            if x == q["threshold"]
            else "above"
        )
        evidence.append(
            {
                "criterion_id": key,
                "input": x,
                "submitted": values[i] if i < len(values) else None,
                "score": 100 if i < len(values) and values[i] == expected[i] else 0,
                "evidence_ref": a["id"],
                "missing": i >= len(values),
                "uncertainty": 0 if i < len(values) else 1,
            }
        )
    return evaluate(a, evidence, len(values) == len(q["inputs"]), external)


def evaluate(a, evidence, complete, external):
    q = a["question"]
    weights = {c["id"]: c["weight"] for c in q["rubric"]["criteria"]}
    valid = (
        len(evidence) == len(weights)
        and {e.get("criterion_id") for e in evidence} == set(weights)
        and all(
            e.get("evidence_ref") == a["id"]
            and isinstance(e.get("score"), (int, float))
            and 0 <= e["score"] <= 100
            for e in evidence
        )
    )
    if not valid:
        evidence = []
        complete = False
    score = sum(weights[e["criterion_id"]] * e["score"] for e in evidence)
    status = (
        "insufficient_evidence"
        if not complete
        else "passed"
        if score >= q["rubric"]["threshold"]
        and all(
            e["score"] for e in evidence if e["criterion_id"] in q["rubric"]["required"]
        )
        else "not_passed"
    )
    assistance = (
        a["assistance"] if not external or a["assistance"] == "revealed" else "guided"
    )
    return {
        "id": uid(),
        "attempt_id": a["id"],
        "status": status,
        "score": score,
        "assistance": assistance,
        "level": q["rubric"]["level"],
        "rubric_revision": q["rubric"]["revision"],
        "demonstrated": status == "passed" and assistance == "independent",
        "criteria": evidence,
    }
