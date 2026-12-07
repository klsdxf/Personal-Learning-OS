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
CREATE TABLE IF NOT EXISTS deleted_scope(id TEXT PRIMARY KEY, kind TEXT NOT NULL, deleted_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS account(id TEXT PRIMARY KEY, login TEXT UNIQUE, password TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS global_profile(id TEXT PRIMARY KEY,owner TEXT REFERENCES account ON DELETE CASCADE, fields TEXT NOT NULL, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS global_profile_latest ON global_profile(owner,created);
CREATE TABLE IF NOT EXISTS session(token TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES account ON DELETE CASCADE, expires BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS goal(id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES account ON DELETE CASCADE, version INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attachment(id TEXT PRIMARY KEY, owner TEXT REFERENCES account ON DELETE CASCADE, goal_id TEXT REFERENCES goal ON DELETE CASCADE, mime TEXT, encoded TEXT);
CREATE INDEX IF NOT EXISTS goal_owner ON goal(owner,id);
CREATE TABLE IF NOT EXISTS resource(id TEXT, kind TEXT, owner TEXT REFERENCES account ON DELETE CASCADE, goal_id TEXT REFERENCES goal ON DELETE CASCADE, PRIMARY KEY(owner,kind,id));
CREATE TABLE IF NOT EXISTS receipt(owner TEXT REFERENCES account ON DELETE CASCADE, op TEXT, key TEXT, digest TEXT, result TEXT, goal_id TEXT REFERENCES goal ON DELETE CASCADE, PRIMARY KEY(owner,op,key));
CREATE TABLE IF NOT EXISTS job(id TEXT PRIMARY KEY, owner TEXT REFERENCES account ON DELETE CASCADE, goal_id TEXT REFERENCES goal ON DELETE CASCADE, kind TEXT, status TEXT, payload TEXT, created TEXT);
CREATE INDEX IF NOT EXISTS job_ready ON job(status,created);
CREATE TABLE IF NOT EXISTS index_lease(id TEXT PRIMARY KEY REFERENCES job ON DELETE CASCADE, token TEXT NOT NULL, expires BIGINT NOT NULL);
"""


# Per-domain records are ordered within a goal. Ownership is enforced by a
# composite foreign key even when a background job is the caller.
COLLECTIONS = {
    "profiles": "profile_revision",
    "diagnostics": "diagnostic",
    "plans": "plan_revision",
    "runs": "learning_run",
    "attempts": "attempt",
    "reviews": "review_record",
    "memories": "memory_item",
    "adjustments": "adjustment",
    "documents": "document_revision",
    "schedules": "review_schedule",
    "strategy_history": "selection_event",
    "history": "learning_event",
}


def migrate(db):
    db.sql("CREATE UNIQUE INDEX IF NOT EXISTS goal_identity ON goal(owner,id)")
    for table in COLLECTIONS.values():
        db.sql(f"""CREATE TABLE IF NOT EXISTS {table}(
               id TEXT PRIMARY KEY, owner TEXT NOT NULL, goal_id TEXT NOT NULL,
               position INTEGER NOT NULL, body TEXT NOT NULL,
               FOREIGN KEY(owner,goal_id) REFERENCES goal(owner,id) ON DELETE CASCADE)""")
        db.sql(
            f"CREATE INDEX IF NOT EXISTS {table}_page ON {table}(owner,goal_id,position)"
        )
    db.sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS document_identity ON document_revision(owner,goal_id,id)"
    )
    db.sql("""CREATE TABLE IF NOT EXISTS source_citation(
            query_id TEXT NOT NULL, position INTEGER NOT NULL, owner TEXT NOT NULL, goal_id TEXT NOT NULL,
            document_id TEXT NOT NULL, revision TEXT NOT NULL, chunk_id TEXT NOT NULL,
            PRIMARY KEY(query_id,position),
            FOREIGN KEY(owner,goal_id,document_id) REFERENCES document_revision(owner,goal_id,id) ON DELETE CASCADE)""")
    db.sql(
        "CREATE INDEX IF NOT EXISTS citation_document ON source_citation(owner,goal_id,document_id)"
    )
    db.sql("""CREATE TABLE IF NOT EXISTS checkpoint(
            wait_id TEXT PRIMARY KEY,owner TEXT NOT NULL,goal_id TEXT NOT NULL,run_id TEXT NOT NULL,
            version INTEGER NOT NULL,node TEXT NOT NULL,created TEXT NOT NULL,
            FOREIGN KEY(owner,goal_id) REFERENCES goal(owner,id) ON DELETE CASCADE)""")
    db.sql(
        "CREATE INDEX IF NOT EXISTS checkpoint_latest ON checkpoint(owner,goal_id,run_id,version)"
    )
    db.sql(
        "CREATE TABLE IF NOT EXISTS teaching_migration(version INTEGER PRIMARY KEY,applied TEXT NOT NULL)"
    )
    if not db.sql("SELECT 1 FROM teaching_migration WHERE version=1").fetchone():
        for row in db.sql("SELECT data FROM goal").fetchall():
            db.save(json.loads(row[0]))
        db.sql("INSERT INTO teaching_migration VALUES(1,?)", now())
    if not db.sql("SELECT 1 FROM teaching_migration WHERE version=2").fetchone():
        for id, owner, goal_id in db.sql(
            "SELECT id,owner,goal_id FROM adjustment"
        ).fetchall():
            db.sql(
                "INSERT INTO resource VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                id,
                "adjustments",
                owner,
                goal_id,
            )
        db.sql("INSERT INTO teaching_migration VALUES(2,?)", now())


class Store:
    def __init__(self, conn, pg):
        self.conn = conn
        self.pg = pg

    def sql(self, query, *args):
        return self.conn.execute(query.replace("?", "%s") if self.pg else query, args)

    def goal(self, owner, id):
        row = self.sql(
            "SELECT data FROM goal WHERE owner=? AND id=? AND id NOT IN (SELECT id FROM deleted_scope)",
            owner,
            id,
        ).fetchone()
        if not row:
            fail("NOT_FOUND", 404)
        g = json.loads(row[0])
        for key, table in COLLECTIONS.items():
            g[key] = [
                json.loads(r[0])
                for r in self.sql(
                    f"SELECT body FROM {table} WHERE owner=? AND goal_id=? ORDER BY position",
                    owner,
                    id,
                )
            ]
        return g

    def all_goals(self, owner):
        return [
            self.goal(owner, r[0])
            for r in self.sql(
                "SELECT id FROM goal WHERE owner=? AND id NOT IN (SELECT id FROM deleted_scope) ORDER BY id",
                owner,
            ).fetchall()
        ]

    def save(self, g):
        owner, gid = g["owner"], g["id"]
        meta = {k: v for k, v in g.items() if k not in COLLECTIONS}
        self.sql(
            "UPDATE goal SET version=?,data=? WHERE id=? AND owner=?",
            g["version"],
            json.dumps(meta),
            gid,
            owner,
        )
        for key, table in COLLECTIONS.items():
            old = {
                r[0]: (r[1], r[2])
                for r in self.sql(
                    f"SELECT id,position,body FROM {table} WHERE owner=? AND goal_id=?",
                    owner,
                    gid,
                )
            }
            for position, row in enumerate(g.get(key, [])):
                body = json.dumps(row)
                previous = old.pop(row["id"], None)
                if previous == (position, body):
                    continue
                self.sql(
                    f"""INSERT INTO {table} VALUES(?,?,?,?,?) ON CONFLICT(id)
                          DO UPDATE SET position=excluded.position,body=excluded.body
                          WHERE {table}.owner=excluded.owner AND {table}.goal_id=excluded.goal_id""",
                    row["id"],
                    owner,
                    gid,
                    position,
                    body,
                )
                if key in (
                    "plans",
                    "profiles",
                    "runs",
                    "attempts",
                    "adjustments",
                    "memories",
                    "documents",
                    "schedules",
                ):
                    self.sql(
                        "INSERT INTO resource VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                        row["id"],
                        key,
                        owner,
                        gid,
                    )
                if key == "plans":
                    for task in row["tasks"]:
                        self.sql(
                            "INSERT INTO resource VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                            task["id"],
                            "tasks",
                            owner,
                            gid,
                        )
                if key == "runs":
                    self.sql(
                        "INSERT INTO checkpoint VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                        row["wait_id"],
                        owner,
                        gid,
                        row["id"],
                        row["version"],
                        row["node"],
                        now(),
                    )
            for id in old:
                self.sql(
                    f"DELETE FROM {table} WHERE id=? AND goal_id=? AND owner=?",
                    id,
                    gid,
                    owner,
                )

    def enqueue(self, g, kind, payload):
        id = uid()
        self.sql(
            "INSERT INTO job VALUES(?,?,?,?,?,?,?)",
            id,
            g["owner"],
            g["id"],
            kind,
            "pending",
            json.dumps(payload),
            now(),
        )
        return id


@contextmanager
def tx(write=False):
    url = os.getenv("DATABASE_URL")
    if url:
        import psycopg

        conn = psycopg.connect(url)
        if not write:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    else:
        from pathlib import Path

        path = Path(os.getenv("LEARNING_DB", ".local/teaching.db"))
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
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
        if db.pg:
            db.sql("SELECT pg_advisory_xact_lock(7350101)")
        from .integration import SCHEMA as delegation_schema
        from .execution import SCHEMA as execution_schema

        for s in (SCHEMA + delegation_schema + execution_schema).split(";"):
            if s.strip():
                db.sql(s)
        migrate(db)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()
