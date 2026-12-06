"""Transactions serialize commands on a user's aggregate, including their receipts."""
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException


def uid():
    return uuid4().hex


def now():
    return datetime.now(timezone.utc).isoformat()


def fail(code, status=422):
    raise HTTPException(status, code)


SCHEMA = """
CREATE TABLE IF NOT EXISTS account(id TEXT PRIMARY KEY, login TEXT UNIQUE, password TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS session(token TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES account ON DELETE CASCADE, expires BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS goal(id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES account ON DELETE CASCADE, version INTEGER NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS goal_owner ON goal(owner,id);
CREATE TABLE IF NOT EXISTS resource(id TEXT, kind TEXT, owner TEXT REFERENCES account ON DELETE CASCADE, goal_id TEXT REFERENCES goal ON DELETE CASCADE, PRIMARY KEY(owner,kind,id));
CREATE TABLE IF NOT EXISTS receipt(owner TEXT REFERENCES account ON DELETE CASCADE, op TEXT, key TEXT, digest TEXT, result TEXT, goal_id TEXT REFERENCES goal ON DELETE CASCADE, PRIMARY KEY(owner,op,key));
CREATE TABLE IF NOT EXISTS job(id TEXT PRIMARY KEY, owner TEXT REFERENCES account ON DELETE CASCADE, goal_id TEXT REFERENCES goal ON DELETE CASCADE, kind TEXT, status TEXT, payload TEXT, created TEXT);
CREATE INDEX IF NOT EXISTS job_ready ON job(status,created);
"""


class Store:
    def __init__(self, conn, pg):
        self.conn = conn
        self.pg = pg

    def sql(self, query, *args):
        return self.conn.execute(query.replace("?", "%s") if self.pg else query, args)

    def goal(self, owner, id):
        row = self.sql("SELECT data FROM goal WHERE owner=? AND id=?", owner, id).fetchone()
        if not row:
            fail("NOT_FOUND", 404)
        return json.loads(row[0])

    def save(self, g):
        self.sql("UPDATE goal SET version=?,data=? WHERE id=? AND owner=?", g["version"], json.dumps(g), g["id"], g["owner"])

    def enqueue(self, g, kind, payload):
        id = uid()
        self.sql("INSERT INTO job VALUES(?,?,?,?,?,?,?)", id, g["owner"], g["id"], kind, "pending", json.dumps(payload), now())
        return id


@contextmanager
def tx(write=False):
    url = os.getenv("DATABASE_URL")
    if url:
        import psycopg
        conn = psycopg.connect(url)
    else:
        conn = sqlite3.connect(os.getenv("LEARNING_DB", "learning.sqlite3"), timeout=30)
        conn.execute("PRAGMA foreign_keys=ON")
        if write:
            conn.execute("BEGIN IMMEDIATE")
    try:
        yield Store(conn, bool(url))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def init():
    with tx(True) as db:
        from .integration import SCHEMA as delegation_schema
        from .execution import SCHEMA as execution_schema
        for s in (SCHEMA+delegation_schema+execution_schema).split(";"):
            if s.strip():
                db.sql(s)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

