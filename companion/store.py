"""All user data and command receipts participate in the same SQLite transaction."""

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException


def fail(code, status=422):
    raise HTTPException(status, code)


def now():
    return datetime.now(UTC)


def uid():
    return uuid.uuid4().hex


@contextmanager
def transaction(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=20, isolation_level=None)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS records (
            owner TEXT, kind TEXT, id TEXT, body TEXT NOT NULL,
            PRIMARY KEY(owner,kind,id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS receipts (
            owner TEXT, key TEXT, digest TEXT, response TEXT,
            PRIMARY KEY(owner,key))""")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


class Store:
    def __init__(self, db, owner):
        self.db, self.owner = db, owner

    def all(self, kind):
        return [
            json.loads(r[0])
            for r in self.db.execute(
                "SELECT body FROM records WHERE owner=? AND kind=? ORDER BY rowid",
                (self.owner, kind),
            )
        ]

    def get(self, kind, id):
        row = self.db.execute(
            "SELECT body FROM records WHERE owner=? AND kind=? AND id=?",
            (self.owner, kind, id),
        ).fetchone()
        if row is None:
            fail("NOT_FOUND", 404)
        return json.loads(row[0])

    def put(self, kind, data):
        data = dict(data)
        data.setdefault("id", uid())
        data.setdefault("created_at", now().isoformat())
        data["version"] = data.get("version", 0) + 1
        self.db.execute(
            """INSERT INTO records VALUES(?,?,?,?)
            ON CONFLICT(owner,kind,id) DO UPDATE SET body=excluded.body""",
            (self.owner, kind, data["id"], json.dumps(data, ensure_ascii=False)),
        )
        return data

    def remove(self, kind, id):
        self.db.execute(
            "DELETE FROM records WHERE owner=? AND kind=? AND id=?",
            (self.owner, kind, id),
        )

    def settings(self):
        rows = self.all("settings")
        if rows:
            return rows[0]
        persona = self.put(
            "personas",
            {
                "name": "小禾",
                "style": "温和",
                "profile": "",
                "address": "你",
                "active": True,
            },
        )
        return self.put(
            "settings",
            {
                "id": "current",
                "persona_id": persona["id"],
                "enabled": True,
                "teaching": False,
                "grant": uid(),
                "tzid": "Asia/Shanghai",
                "quiet_start": 22,
                "quiet_end": 8,
                "pause_until": None,
                "daily_cap": 1,
                "weekly_cap": 3,
                "total_cap": 5,
                "cooldown_hours": 12,
                "consents": {},
                "strategy": "normal",
                "paused_chat": False,
            },
        )

    def command(self, key, route, payload, run):
        if not key or len(key) > 160:
            fail("IDEMPOTENCY_KEY_REQUIRED", 400)
        digest = hashlib.sha256(
            json.dumps([route, payload], sort_keys=True).encode()
        ).hexdigest()
        row = self.db.execute(
            "SELECT digest,response FROM receipts WHERE owner=? AND key=?",
            (self.owner, key),
        ).fetchone()
        if row:
            if row[0] != digest:
                fail("IDEMPOTENCY_CONFLICT", 409)
            saved = json.loads(row[1])
            if route == "POST export":
                return run()
            if route.startswith(("POST memories", "PATCH memories")):
                return self.get("memories", saved["id"])
            return saved
        result = run()
        receipt = {} if route == "POST export" else result
        if route.startswith(("POST memories", "PATCH memories")):
            receipt = {"id": result["id"]}
        self.db.execute(
            "INSERT INTO receipts VALUES(?,?,?,?)",
            (self.owner, key, digest, json.dumps(receipt)),
        )
        return result


def version(row, payload):
    if payload.get("expected_version") != row["version"]:
        fail("STALE_VERSION", 409)


def database():
    return os.environ.get("COMPANION_DB", ".local/companion.db")
