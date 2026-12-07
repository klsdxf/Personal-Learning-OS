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


LEVELS = {
    "L1": "辨认数值与边界的关系",
    "L2": "解释条件与分支的因果关系",
    "L3": "独立给出三个输入的正确分支",
    "L4": "在新场景中建立条件路由",
}


def rubric_for(level):
    if level not in LEVELS:
        fail("INVALID_LEVEL")
    rubric = {**RUBRIC, "level": level}
    if level != "L3":
        rubric.update(
            revision=f"branch-{level.lower()}-1",
            allowed_evidence=[
                {
                    "L1": "relation_symbols",
                    "L2": "rule_explanations",
                    "L4": "transfer_decisions",
                }[level]
            ],
        )
    return rubric


def plan(g, assumptions, level="L3"):
    rubric = rubric_for(level)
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
                "definition": LEVELS[level],
                "rubric": rubric,
                "goal_id": g["id"],
                "status": "pending",
            }
        )
    return {
        "id": uid(),
        "stage": LEVELS[level],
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
    rubric = task.get("rubric", RUBRIC)
    level = rubric["level"]
    instruction = "按顺序输入三个分支标签，用空格分隔。"
    prompt = (
        f"为传感器读数选择报警分支。{rule} 按顺序给出 {inputs} 的标签，以空格分隔。"
    )
    reserved = 0
    if level == "L1":
        instruction = "依次输入小于、等于或大于三个关系词。"
        prompt = f"仪表以 {n} 为基准。读数 {inputs} 分别位于基准哪一侧？{instruction}"
    elif level == "L2":
        instruction = (
            "每项写成“读数小于/等于/大于阈值，所以走低/中/高”，三项以分号隔开。"
        )
        prompt = f"{rule} 解释输入 {inputs} 分别为何走相应分支。{instruction} 将读数和阈值替换成实际数字。"
    elif level == "L4":
        reserved = 2 + int(id[-2:], 16) % 9
        inputs = [x + reserved for x in inputs]
        scenario = "库存调度" if practice else "班车调度"
        resource = "库存件数" if practice else "剩余座位"
        prompt = f"{scenario}按可分配量决策。三次记录的{resource}分别是 {inputs}，每次均需预留 {reserved}。针对扣除预留后的数量，{rule}{instruction}"
    return {
        "id": id,
        "reserved": reserved,
        "instruction": instruction,
        "family": task["key"],
        "threshold": n,
        "two": two,
        "inputs": inputs,
        "prompt": prompt,
        "rubric": rubric,
    }


def expected_answers(q):
    n = q["threshold"]
    values = [x - q.get("reserved", 0) for x in q["inputs"]]
    outcomes = labels(n, q["two"], values)
    relations = ["小于" if x < n else "等于" if x == n else "大于" for x in values]
    if q["rubric"]["level"] == "L1":
        return relations
    if q["rubric"]["level"] == "L2":
        return [
            f"{x}{rel}{n}，所以走{out}"
            for x, rel, out in zip(values, relations, outcomes)
        ]
    return outcomes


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
            and q.get("rubric") == task.get("rubric", RUBRIC)
        ):
            return {
                **q,
                "example": expected_answers(q),
                "quality": {
                    "version": "rules-1",
                    "checked": ["概念匹配", "三项样例", "评分规则"],
                    "unverified": ["实际设备"],
                },
            }
    fail("CASE_REVIEW_FAILED")


def normalize(text):
    for source, target in (
        ("因此", "所以"),
        ("所以", ""),
        ("走", ""),
        ("因为", ""),
        ("，", ""),
        (",", ""),
        (" ", ""),
        ("。", ""),
        ("<", "小于"),
        ("=", "等于"),
        (">", "大于"),
    ):
        text = text.replace(source, target)
    return text


def grade(a, answer, external):
    q = a["question"]
    values = answer.replace("，", " ").replace(",", " ").split()
    expected = expected_answers(q)
    if q["rubric"]["level"] == "L2":
        values = [v.strip() for v in answer.replace(";", "；").split("；") if v.strip()]
    evidence = []
    for i, x in enumerate(q["inputs"]):
        effective = x - q.get("reserved", 0)
        key = (
            "below"
            if effective < q["threshold"]
            else "equal"
            if effective == q["threshold"]
            else "above"
        )
        evidence.append(
            {
                "criterion_id": key,
                "input": x,
                "submitted": values[i] if i < len(values) else None,
                "score": 100
                if i < len(values) and normalize(values[i]) == normalize(expected[i])
                else 0,
                "evidence_ref": a["id"],
                "missing": i >= len(values),
                "uncertainty": 0 if i < len(values) else 1,
            }
        )
    complete = len(values) == len(q["inputs"])
    if q["rubric"]["level"] == "L2":
        import re

        complete = complete and all(
            re.fullmatch(r"[0-9]+(?:小于|等于|大于)[0-9]+[低中高]", normalize(v))
            for v in values
        )
    return evaluate(a, evidence, complete, external)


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
