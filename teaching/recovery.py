"""Export privacy decisions and apply them to an offline restored database."""

import argparse
import json
import os
import tempfile
from pathlib import Path

from .db import init, tx
from .integration import forget_account, revoke
from .learning import memory_key


def ledger():
    with tx() as db:
        goals = [
            (gid, json.loads(raw))
            for gid, raw in db.sql("SELECT id,data FROM goal ORDER BY id")
        ]
        return {
            "version": 1,
            "deletions": list(
                map(
                    list,
                    db.sql("SELECT id,kind,deleted_at FROM deleted_scope ORDER BY id"),
                )
            ),
            "revoked": [
                r[0]
                for r in db.sql("SELECT id FROM delegation WHERE active=0 ORDER BY id")
            ],
            "suppression": [
                [gid, key] for gid, g in goals for key in g.get("suppressed", [])
            ],
            "memory_controls": [
                [
                    gid,
                    g.get("memory_enabled", True),
                    g.get("memory_categories", {}),
                    g.get("suppressed_items", []),
                ]
                for gid, g in goals
                if "memory_enabled" in g
                or "memory_categories" in g
                or g.get("suppressed_items")
            ],
        }


def replay(manifest):
    if manifest.get("version") != 1:
        raise ValueError("Unsupported privacy ledger")
    with tx(True) as db:
        for rid, kind, deleted_at in manifest["deletions"]:
            if kind not in ("goal", "account", "document", "memory"):
                raise ValueError("Unknown deletion scope")
            db.sql(
                "INSERT INTO deleted_scope VALUES(?,?,?) ON CONFLICT DO NOTHING",
                rid,
                kind,
                deleted_at,
            )
            if kind in ("goal", "account"):
                if kind == "account":
                    forget_account(db, rid)
                where = "owner=?" if kind == "account" else "id=?"
                for (raw,) in db.sql(
                    f"SELECT data FROM goal WHERE {where}", rid
                ).fetchall():
                    g = json.loads(raw)
                    revoke(db, g, "data.deleted")
                    db.sql(
                        "DELETE FROM job WHERE owner=? AND kind='export'", g["owner"]
                    )
                    db.sql("DELETE FROM goal WHERE id=?", g["id"])
                if kind == "account":
                    db.sql("DELETE FROM account WHERE id=?", rid)
            else:
                domain = "documents" if kind == "document" else "memories"
                row = db.sql(
                    "SELECT owner,goal_id FROM resource WHERE kind=? AND id=?",
                    domain,
                    rid,
                ).fetchone()
                if row:
                    owner, gid = row
                    db.sql("DELETE FROM job WHERE owner=? AND kind='export'", owner)
                    db.sql(
                        "DELETE FROM job WHERE goal_id=? AND kind='index' AND payload LIKE ?",
                        gid,
                        "%" + rid + "%",
                    )
                    db.sql("DELETE FROM receipt WHERE goal_id=?", gid)
                    table = "document_revision" if kind == "document" else "memory_item"
                    db.sql(f"DELETE FROM {table} WHERE owner=? AND id=?", owner, rid)
                    db.sql(
                        "DELETE FROM resource WHERE owner=? AND kind=? AND id=?",
                        owner,
                        domain,
                        rid,
                    )
        for grant in manifest["revoked"]:
            row = db.sql(
                "SELECT g.data FROM goal g JOIN delegation d ON g.id=d.goal_id AND g.owner=d.owner WHERE d.id=? AND d.active=1",
                grant,
            ).fetchone()
            if row:
                revoke(db, json.loads(row[0]), "consent.revoked", grant)
        for gid, key in manifest["suppression"]:
            row = db.sql("SELECT owner FROM goal WHERE id=?", gid).fetchone()
            if row:
                g = db.goal(row[0], gid)
                if key not in g["suppressed"]:
                    g["suppressed"].append(key)
                    g["memories"] = [m for m in g["memories"] if m["key"] != key]
                    g["version"] += 1
                    db.save(g)
                    db.sql("DELETE FROM job WHERE owner=? AND kind='export'", row[0])
        for gid, enabled, categories, suppressed in manifest.get("memory_controls", []):
            row = db.sql(
                "SELECT owner FROM goal WHERE id=? AND id NOT IN (SELECT id FROM deleted_scope)",
                gid,
            ).fetchone()
            if not row:
                continue
            g = db.goal(row[0], gid)
            merged = list(g.get("suppressed_items", []))
            for key in suppressed:
                if key not in merged:
                    merged.append(key)
            remaining = [m for m in g["memories"] if memory_key(m) not in merged]
            if (
                g.get("memory_enabled", True),
                g.get("memory_categories", {}),
                g.get("suppressed_items", []),
                g["memories"],
            ) != (enabled, categories, merged, remaining):
                g.update(
                    memory_enabled=enabled,
                    memory_categories=categories,
                    suppressed_items=merged,
                    memories=remaining,
                    version=g["version"] + 1,
                )
                db.save(g)
                db.sql("DELETE FROM receipt WHERE goal_id=?", gid)
                db.sql("DELETE FROM job WHERE owner=? AND kind='export'", row[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["export", "replay"])
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    init()
    if args.action == "replay":
        replay(json.loads(args.file.read_text(encoding="utf-8")))
        return
    data = ledger()
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=args.file.parent, delete=False
    ) as out:
        json.dump(data, out, ensure_ascii=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, args.file)


if __name__ == "__main__":
    main()
