import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teaching.db import init, now, tx, uid
from teaching.learning import new_goal
from teaching.recovery import ledger, replay


class RecoveryTest(unittest.TestCase):
    def test_replay_on_pre_deletion_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            live, replica = [Path(folder) / name for name in ("live.db", "backup.db")]
            with patch.dict(os.environ, {"DATABASE_URL": "", "LEARNING_DB": str(live)}):
                init()
                owner, other, grant, document = (uid() for _ in range(4))
                with tx(True) as db:
                    for person in (owner, other):
                        db.sql(
                            "INSERT INTO account VALUES(?,?,?)",
                            person,
                            person,
                            "fixture",
                        )
                    removed, kept, unrelated = [
                        new_goal(person, "条件路由", "")
                        for person in (owner, owner, other)
                    ]
                    kept["documents"].append(
                        {"id": document, "chunks": [{"text": "deleted source"}]}
                    )
                    kept["memories"].append(
                        {"id": uid(), "key": "边界", "value": "old inference"}
                    )
                    kept["memories"].extend(
                        [
                            {
                                "id": uid(),
                                "key": "区间",
                                "category": "route_fit",
                                "value": "old suggestion",
                            },
                            {
                                "id": uid(),
                                "key": "区间",
                                "category": "performance",
                                "value": "durable fact",
                            },
                        ]
                    )
                    for g in (removed, kept, unrelated):
                        db.sql(
                            "INSERT INTO goal VALUES(?,?,1,'{}')", g["id"], g["owner"]
                        )
                        db.save(g)
                    db.enqueue(
                        {"owner": owner, "id": None}, "export", {"format": "json"}
                    )
                    db.sql(
                        "INSERT INTO source_citation VALUES(?,?,?,?,?,?,?)",
                        uid(),
                        0,
                        owner,
                        kept["id"],
                        document,
                        uid(),
                        uid(),
                    )
                    db.sql(
                        "INSERT INTO delegation VALUES(?,?,?,?,?,?,?,?,?)",
                        grant,
                        owner,
                        kept["id"],
                        "companion",
                        "summary:read",
                        None,
                        None,
                        0,
                        1,
                    )
                import contextlib

                with (
                    contextlib.closing(sqlite3.connect(live)) as source,
                    contextlib.closing(sqlite3.connect(replica)) as target,
                ):
                    source.backup(target)
                with tx(True) as db:
                    for rid, kind in ((document, "document"), (removed["id"], "goal")):
                        db.sql(
                            "INSERT INTO deleted_scope VALUES(?,?,?)", rid, kind, now()
                        )
                    db.sql("UPDATE delegation SET active=0 WHERE id=?", grant)
                    kept["suppressed"].append("边界")
                    kept["suppressed_items"] = [["route_fit", "区间", "L3"]]
                    kept["memory_categories"]["route_fit"] = False
                    db.save(kept)
                manifest = ledger()
            with patch.dict(
                os.environ, {"DATABASE_URL": "", "LEARNING_DB": str(replica)}
            ):
                replay(manifest)
                replay(manifest)
                with tx() as db:
                    self.assertIsNone(
                        db.sql(
                            "SELECT id FROM goal WHERE id=?", removed["id"]
                        ).fetchone()
                    )
                    restored = db.goal(owner, kept["id"])
                    self.assertEqual(restored["documents"], [])
                    self.assertEqual(
                        [m["value"] for m in restored["memories"]], ["durable fact"]
                    )
                    self.assertFalse(restored["memory_categories"]["route_fit"])
                    self.assertEqual(restored["suppressed"], ["边界"])
                    self.assertEqual(
                        db.sql("SELECT count(*) FROM source_citation").fetchone()[0], 0
                    )
                    self.assertFalse(
                        db.sql(
                            "SELECT active FROM delegation WHERE id=?", grant
                        ).fetchone()[0]
                    )
                    self.assertEqual(
                        db.sql(
                            "SELECT count(*) FROM job WHERE kind='export'"
                        ).fetchone()[0],
                        0,
                    )
                    self.assertEqual(
                        db.goal(other, unrelated["id"])["objective"], "条件路由"
                    )
