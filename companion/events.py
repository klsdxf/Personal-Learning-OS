"""Durable v1 pull subscription. Only configured user/goal grant generations are accepted."""

import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException

from . import teaching
from .store import Store, database, now, transaction

CONTROL = {"consent.revoked", "data.deleted"}
TYPES = {
    "review.due": "review",
    "assessment.completed": "progress",
    "review.committed": "progress",
}


def bindings():
    # Per-user grants registered when delegated credentials are provisioned.
    return json.loads(os.getenv("TEACHING_GRANTS", "{}"))


def candidate(s, p, goal, reason, key, snapshot, at):
    ch = next(
        (c for c in ("inbox", "email") if reason in p["consents"].get(c, [])), None
    )
    if (
        not ch
        or snapshot.get("activity") != "idle"
        or snapshot.get("goal_status") != "active"
    ):
        return
    if reason == "review" and not snapshot.get("due_reviews"):
        return
    if reason == "progress" and not any(
        e.get("evidence_id") == key
        for e in snapshot.get("recent_progress_evidence", [])
    ):
        return
    if reason in ("idle", "restore"):
        ignored = [
            m
            for m in s.all("inbox")
            if m["reason"] in ("idle", "restore")
            and m["status"] in ("available", "accepted_by_provider")
        ]
        feedback = {f["message_id"] for f in s.all("feedback")}
        if len(ignored) >= 2 and all(
            m["id"] not in feedback
            and at - datetime.fromisoformat(m["sent_at"]) >= timedelta(days=1)
            for m in ignored[-2:]
        ):
            return
    ident = json.dumps([goal, p["grant"], reason, key])
    if any(r.get("semantic_key") == ident for r in s.all("reminders")):
        return
    s.put(
        "reminders",
        {
            "reason": reason,
            "goal_id": goal,
            "grant": p["grant"],
            "channel": ch,
            "semantic_key": ident,
            "generation": 1,
            "consent_version": p.get("consent_versions", {}).get(ch, 0),
            "summary_version": snapshot["summary_version"],
            "due": at.isoformat(),
            "local_datetime": at.astimezone(ZoneInfo(p["tzid"]))
            .replace(tzinfo=None)
            .isoformat(),
            "tzid": p["tzid"],
            "fold": None,
            "expires": (at + timedelta(days=1)).isoformat(),
            "status": "scheduled",
        },
    )


def scan_idle(s, p, at):
    goals = {"g1": "demo"} if teaching.demo() else teaching.grants(s)
    if not p["teaching"] or not any("idle" in v for v in p["consents"].values()):
        return
    for goal in goals:
        try:
            snap = teaching.summary(s, goal)
            last = datetime.fromisoformat(snap["last_learning_at"])
        except (HTTPException, KeyError, ValueError, TypeError):
            continue
        if at - last >= timedelta(days=3):
            candidate(s, p, goal, "idle", last.isoformat(), snap, at)


def apply_event(db, event, at):
    owner, goal, kind = event["user_id"], event.get("goal_id"), event["event_type"]
    grant = event.get("grant_id")
    s = Store(db, owner)
    grants = teaching.grants(s)
    if event.get("schema_version") != 1 or not grant or grant not in grants.values():
        return
    if any(e["id"] == event["event_id"] for e in s.all("seen_events")):
        return
    s.put("seen_events", {"id": event["event_id"]})
    p = s.settings()
    if kind in CONTROL:
        if (
            kind == "consent.revoked"
            or not event.get("payload_ref")
            or event.get("payload_ref") == goal
        ):
            s.put("revocations", {"id": json.dumps([goal, grant])})
        else:
            s.put(
                "deleted_refs", {"id": json.dumps([goal, grant, event["payload_ref"]])}
            )
        for r in s.all("reminders"):
            if (
                (not goal or r.get("goal_id") == goal)
                and r["status"] == "scheduled"
                and r.get("goal_id")
            ):
                s.put("reminders", dict(r, status="cancelled", suppressed_reason=kind))
        return
    if grants.get(goal) != grant or not p["teaching"]:
        return
    if any(
        row["id"] in (json.dumps([goal, grant]), json.dumps([None, grant]))
        for row in s.all("revocations")
    ):
        return
    if any(
        row["id"] == json.dumps([goal, grant, event.get("payload_ref")])
        for row in s.all("deleted_refs")
    ):
        return
    if kind not in TYPES:
        return
    occurred = datetime.fromisoformat(event["occurred_at"])
    if at - occurred >= timedelta(days=1) or occurred > at:
        return
    try:
        snap = teaching.summary(s, goal)
    except HTTPException as exc:
        if exc.status_code in (403, 404, 410):
            return
        raise
    if snap["summary_version"] == event["aggregate_version"]:
        candidate(s, p, goal, TYPES[kind], event["payload_ref"], snap, occurred)


def poll(path=None, at=None):
    token = os.getenv("TEACHING_CONSUMER_TOKEN")
    if not token or teaching.demo():
        return
    path, at = path or database(), at or now()
    base = os.environ["TEACHING_ORIGIN"].rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("HTTPS teaching origin required")
    with httpx.Client(
        base_url=base, headers={"Authorization": "Bearer " + token}, timeout=4
    ) as client:
        with transaction(path) as db:
            meta = Store(db, "@consumer")
            states = meta.all("cursor")
            cursor = states[0]["cursor"] if states else None
        if cursor is not None:
            response = client.post(
                "/integration/v1/events/ack", json={"cursor": cursor}
            )
            if response.status_code != 410:
                response.raise_for_status()
                response = client.get(
                    "/integration/v1/events", params={"cursor": cursor, "limit": 100}
                )
        if cursor is None or response.status_code == 410:
            with transaction(path) as db:
                Store(db, "@consumer").put(
                    "sync", {"id": "current", "status": "resynchronizing"}
                )
            watermark = client.get("/integration/v1/events/watermark")
            watermark.raise_for_status()
            start = watermark.json()["cursor"]
            with transaction(path) as db:
                owners = set(bindings()) | {
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT owner FROM records WHERE kind='delegations'"
                    )
                }
                for owner in owners:
                    s = Store(db, owner)
                    goals = teaching.grants(s)
                    for r in s.all("reminders"):
                        if r.get("goal_id") and r["status"] == "scheduled":
                            s.put(
                                "reminders",
                                dict(r, status="cancelled", suppressed_reason="RESYNC"),
                            )
                    if s.settings()["teaching"]:
                        for goal in goals:
                            try:
                                teaching.summary(s, goal)
                            except HTTPException as exc:
                                if exc.status_code not in (403, 404, 410):
                                    raise
                Store(db, "@consumer").put("cursor", {"id": "cursor", "cursor": start})
                Store(db, "@consumer").put("sync", {"id": "current", "status": "ready"})
            return
        response.raise_for_status()
        page = response.json()
        with transaction(path) as db:
            meta = Store(db, "@consumer")
            if meta.get("cursor", "cursor")["cursor"] != cursor:
                return
            for event in sorted(
                page["events"], key=lambda e: e["event_type"] not in CONTROL
            ):
                apply_event(db, event, at)
            meta.put("cursor", {"id": "cursor", "cursor": page["next_cursor"]})
        client.post(
            "/integration/v1/events/ack", json={"cursor": page["next_cursor"]}
        ).raise_for_status()
