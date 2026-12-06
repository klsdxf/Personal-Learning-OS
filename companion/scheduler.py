import json
import os
import smtplib
import ssl
import time
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException

from . import teaching
from .events import scan_idle
from .store import Store, database, fail, now, transaction

REASONS = {"appointment", "window", "review", "progress", "restore", "idle"}


def zone(name):
    try:
        return ZoneInfo(name)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        fail("INVALID_TIMEZONE")


def local_due(value, tzid, fold=None):
    if fold is not None and (type(fold) != int or fold not in (0, 1)):
        fail("INVALID_FOLD")
    try:
        wall = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        fail("INVALID_LOCAL_TIME")
    if wall.tzinfo is not None:
        fail("EXPECTED_LOCAL_TIME")
    tz = zone(tzid)
    choices = [wall.replace(tzinfo=tz, fold=i).astimezone(UTC) for i in (0, 1)]
    if any(t.astimezone(tz).replace(tzinfo=None) != wall for t in choices):
        fail("NONEXISTENT_LOCAL_TIME")
    if choices[0] != choices[1] and fold not in (0, 1):
        fail("AMBIGUOUS_LOCAL_TIME")
    return choices[fold or 0]


def schedule(store, data, at, old=None):
    channel = data.get("channel", "inbox")
    reason = data.get("reason", "appointment")
    if reason not in ("appointment", "window", "restore") or channel not in (
        "inbox",
        "email",
    ):
        fail("INVALID_REMINDER")
    setting = store.settings()
    if data.get("goal_id") is not None:
        if not isinstance(data["goal_id"], str):
            fail("INVALID_GOAL")
        teaching.summary(store, data["goal_id"])
    if reason not in setting["consents"].get(channel, []):
        fail("NO_CONSENT", 403)
    tz = data.get("tzid", setting["tzid"])
    due = local_due(data.get("local_datetime"), tz, data.get("fold"))
    if due <= at:
        fail("TIME_IN_PAST")
    row = dict(old or {})
    row.update(
        channel=channel,
        reason=reason,
        local_datetime=data["local_datetime"],
        tzid=tz,
        consent_version=setting.get("consent_versions", {}).get(channel, 0),
        fold=data.get("fold"),
        due=due.isoformat(),
        expires=(due + timedelta(hours=24)).isoformat(),
        generation=row.get("generation", 0) + 1,
        status="scheduled",
        goal_id=data.get("goal_id"),
        grant=setting["grant"],
    )
    return store.put("reminders", row)


def email_available(owner):
    return bool(
        os.getenv("SMTP_HOST")
        and os.getenv("SMTP_FROM")
        and json.loads(os.getenv("VERIFIED_EMAILS", "{}")).get(owner)
    )


def send_email(owner, message):
    mail = EmailMessage()
    mail["To"] = json.loads(os.environ["VERIFIED_EMAILS"])[owner]
    mail["From"] = os.environ["SMTP_FROM"]
    mail["Subject"] = "学习搭子提醒"
    mail.set_content(message)
    with smtplib.SMTP_SSL(
        os.environ["SMTP_HOST"],
        int(os.getenv("SMTP_PORT", "465")),
        timeout=5,
        context=ssl.create_default_context(),
    ) as client:
        if os.getenv("SMTP_USER"):
            client.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        client.send_message(mail)


def gate(store, r, at):
    p = store.settings()
    local = at.astimezone(zone(p["tzid"]))
    if at >= datetime.fromisoformat(r["expires"]):
        return "EXPIRED"
    if not p["enabled"] or r["reason"] not in p["consents"].get(r["channel"], []):
        return "NO_CONSENT"
    if r.get("consent_version", 0) != p.get("consent_versions", {}).get(
        r["channel"], 0
    ):
        return "NO_CONSENT"
    if p["pause_until"] and at < datetime.fromisoformat(p["pause_until"]):
        return "PAUSED"
    start, end = p["quiet_start"], p["quiet_end"]
    if (local.hour - start) % 24 < (end - start) % 24:
        return "QUIET_HOURS"
    if r.get("goal_id"):
        if any(
            row["status"] != "ready" for row in Store(store.db, "@consumer").all("sync")
        ):
            return "STALE_FACT"
        if r["grant"] != p["grant"]:
            return "SCOPE_REVOKED"
        try:
            s = teaching.summary(store, r["goal_id"])
        except HTTPException:
            return "STALE_FACT"
        if s.get("activity") != "idle" or s.get("goal_status") != "active":
            return "INACTIVE_OR_BUSY"
        if r["reason"] == "review" and not s.get("due_reviews"):
            return "STALE_FACT"
        if r.get("summary_version") and r["summary_version"] != s.get(
            "summary_version"
        ):
            return "STALE_FACT"
    if r["reason"] != "appointment" and not r.get("goal_id"):
        return "NO_VALUE"
    sent = [
        m
        for m in store.all("inbox")
        if m["status"] not in ("failed", "cancelled") and m["reminder_id"] != r["id"]
    ]
    times = [
        (datetime.fromisoformat(m["sent_at"]).astimezone(local.tzinfo), m["reason"])
        for m in sent
    ]
    if sum(t.date() == local.date() for t, _ in times) >= p["total_cap"]:
        return "TOTAL_CAP"
    if r["reason"] != "appointment":
        ordinary = [t for t, k in times if k != "appointment"]
        if sum(t.date() == local.date() for t in ordinary) >= p["daily_cap"]:
            return "DAILY_CAP"
        if (
            sum(t.isocalendar()[:2] == local.isocalendar()[:2] for t in ordinary)
            >= p["weekly_cap"]
        ):
            return "WEEKLY_CAP"
        if any(
            at - t.astimezone(UTC) < timedelta(hours=p["cooldown_hours"])
            for t in ordinary
        ):
            return "COOLDOWN"
    return None


def tick(path=None, at=None, send=send_email):
    path = path or database()
    at = at or now()
    with transaction(path) as db:
        owners = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT owner FROM records WHERE kind='settings'"
            )
        ]
    for owner in owners:
        with transaction(path) as db:
            store = Store(db, owner)
            scan_idle(store, store.settings(), at)
            due = [
                r
                for r in store.all("reminders")
                if r["status"] == "scheduled" and datetime.fromisoformat(r["due"]) <= at
            ]
            due.sort(key=lambda r: (r["reason"] != "appointment", r["due"]))
            ids = [r["id"] for r in due]
        for id in ids:
            with transaction(path) as db:
                store = Store(db, owner)
                r = store.get("reminders", id)
                if r["status"] != "scheduled" or datetime.fromisoformat(r["due"]) > at:
                    continue
                reason = gate(store, r, at)
                if reason in (None, "DAILY_CAP", "COOLDOWN", "TOTAL_CAP", "WEEKLY_CAP"):
                    same_window = next(
                        (
                            m
                            for m in store.all("inbox")
                            if m.get("due") == r["due"]
                            and m["status"] in ("available", "accepted_by_provider")
                        ),
                        None,
                    )
                    if same_window:
                        store.put(
                            "inbox",
                            dict(
                                same_window,
                                covered=same_window.get("covered", []) + [id],
                            ),
                        )
                        store.put(
                            "reminders",
                            dict(r, status="fired", merged_into=same_window["id"]),
                        )
                        continue
                if reason:
                    r["suppressed_reason"] = reason
                    if reason not in ("QUIET_HOURS", "PAUSED"):
                        r["status"] = "expired" if reason == "EXPIRED" else "suppressed"
                    if r != store.get("reminders", id):
                        store.put("reminders", r)
                    continue
                wording = {
                    "appointment": "你预约的学习时间到了。",
                    "review": "有一项到期复习可以查看。",
                    "progress": "有新的学习证据可以回顾。",
                    "idle": "要从一个短练习重新开始吗？",
                    "restore": "到了你选择的恢复时间。",
                    "window": "到了你确认的学习窗口。",
                }
                msg = store.put(
                    "inbox",
                    {
                        "reason": r["reason"],
                        "text": wording[r["reason"]],
                        "channel": r["channel"],
                        "reminder_id": id,
                        "due": r["due"],
                        "sent_at": at.isoformat(),
                        "status": "available" if r["channel"] == "inbox" else "unknown",
                    },
                )
                store.put("reminders", dict(r, status="fired", suppressed_reason=None))
            if r["channel"] == "email":
                # Reserve before I/O. A crash after SMTP acceptance leaves unknown, never an automatic resend.
                with transaction(path) as db:
                    store = Store(db, owner)
                    if not any(m["id"] == msg["id"] for m in store.all("inbox")):
                        continue
                    reason = gate(store, r, now() if send is send_email else at)
                    if reason or not email_available(owner):
                        status = "cancelled"
                    else:
                        try:
                            send(owner, msg["text"])
                            status = "accepted_by_provider"
                        except smtplib.SMTPRecipientsRefused:
                            status = "failed"
                        except (OSError, smtplib.SMTPException):
                            status = "unknown"
                    store.put("inbox", dict(msg, status=status))


if __name__ == "__main__":
    while True:
        tick()
        time.sleep(10)
