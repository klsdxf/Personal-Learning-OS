"""Read-only teaching contract. Credentials belong to the authenticated subject."""
import json
import os
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException

from .store import fail

ACTIONS = {"open_task","open_review","resume_goal","request_plan_adjustment"}


def demo():
    return os.getenv("COMPANION_MODE","local") == "demo"


def teaching(path, owner, *, data=None, key=None):
    origin = os.getenv("TEACHING_ORIGIN","").rstrip("/")
    tokens = json.loads(os.getenv("TEACHING_TOKENS","{}"))
    if not origin.startswith("https://") or not tokens.get(owner):
        fail("TEACHING_UNAVAILABLE",503)
    headers = {"Authorization":"Bearer "+tokens[owner]}
    if key:
        headers["Idempotency-Key"] = key
    try:
        res = httpx.request("POST" if data is not None else "GET",origin+path,
                            headers=headers,json=data,timeout=4)
        if res.status_code != 200:
            fail({403:"SCOPE_REVOKED",409:"STALE_PLAN",410:"DELETED"}.get(res.status_code,"TEACHING_UNAVAILABLE"),
                 res.status_code if res.status_code in (401,403,404,409,410,429) else 503)
        return res.json()
    except (httpx.HTTPError,ValueError):
        fail("TEACHING_UNAVAILABLE",503)


def summary(store, goal):
    if not store.settings()["teaching"]:
        fail("SCOPE_REVOKED",403)
    if demo():
        if goal!="g1":
            fail("NOT_FOUND",404)
        data = json.loads(Path(__file__).with_name("demo.json").read_text(encoding="utf8"))
    else:
        grants = json.loads(os.getenv("TEACHING_GRANTS","{}")).get(store.owner,{})
        revoked = {x["id"] for x in store.all("revocations")}
        if not grants.get(goal) or any(json.dumps([scope,grants[goal]]) in revoked for scope in (goal,None)):
            fail("SCOPE_REVOKED",403)
        data = teaching("/integration/v1/goals/"+quote(goal,safe="")+"/summary",store.owner)
    if not isinstance(data,dict) or data.get("goal_id")!=goal or not isinstance(data.get("plan_version"),int):
        fail("INVALID_SUMMARY",503)
    return data


def card(store, goal):
    s = summary(store,goal)
    evidence = []
    for e in s.get("recent_progress_evidence",[]):
        assistance = {"independent":"独立","hinted":"有提示","guided":"有指导","revealed":"看过答案"}.get(e.get("assistance"))
        if e.get("result")=="passed" and assistance and e.get("level") in ("L1","L2","L3","L4") and e.get("evidence_id"):
            evidence.append({"id":e["evidence_id"],"text":f"{e['label']} · {e['level']} · {assistance}通过"})
    action = None
    if s.get("goal_status")=="active" and s.get("next_task_id") and s.get("activity")=="idle":
        action = {"action":"open_task","goal_id":goal,"target_id":s["next_task_id"],"plan_version":s["plan_version"]}
    return {"goal":s["goal_title"],"version":s["summary_version"],"evidence":evidence,
            "benefit":("用一个短练习推进「"+s["next_task_title"]+"」") if action else "可以回顾这一轮遇到的问题。",
            "action":action,"demo":demo()}


def resolve(store, intent):
    s = summary(store,intent["goal_id"])
    if s["plan_version"]!=intent["plan_version"]:
        fail("STALE_PLAN",409)
    if intent["action"]=="open_task" and (s["goal_status"]!="active" or intent["target_id"]!=s["next_task_id"]):
        fail("STALE_TASK",409)
    if demo():
        return {"status":"demo","path":None,"plan_version":s["plan_version"]}
    fields = {k:intent[k] for k in ("action","goal_id","target_id","plan_version")}
    result = teaching("/integration/v1/intents/resolve",store.owner,data=dict(fields,intent_id=intent["id"]),key=intent["id"])
    path = result.get("path","")
    if (result.get("status")!="ready" or result.get("plan_version")!=s["plan_version"] or
        not path.startswith("/") or path.startswith("//") or "\\" in path or
        any(ord(c)<32 for c in path) or urlsplit(path).netloc):
        fail("INVALID_DESTINATION",502)
    return {"status":"ready","path":os.environ["TEACHING_ORIGIN"].rstrip("/")+path}
