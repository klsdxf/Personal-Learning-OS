"""Consume v1 events and deliver P2 reminders for the combined installation."""

import time

from companion.store import database, transaction
from companion.worker import cycle
from teaching.db import tx


def purge_deleted_accounts():
    with tx() as db:
        removed = db.sql("SELECT id FROM deleted_scope WHERE kind='account'").fetchall()
    if removed:
        with transaction(database()) as db:
            db.executemany("DELETE FROM records WHERE owner=?", removed)
            db.executemany("DELETE FROM receipts WHERE owner=?", removed)


if __name__ == "__main__":
    import logging

    while True:
        try:
            purge_deleted_accounts()
            cycle()
        except Exception:
            logging.exception("Combined companion worker cycle failed")
        time.sleep(10)
