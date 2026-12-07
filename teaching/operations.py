"""Read-only operational snapshot and recovery metrics for the teaching service."""

import argparse
import json
import sys
from datetime import datetime

from .db import now, tx


def snapshot():
    observed = now()
    backlog = {}
    projection_lag = 0
    with tx() as db:
        for kind, status, count, oldest in db.sql(
            "SELECT kind,status,COUNT(*),MIN(created) FROM job WHERE status IN ('pending','running','failed_retryable') GROUP BY kind,status"
        ):
            age = datetime.fromisoformat(observed) - datetime.fromisoformat(oldest)
            backlog.setdefault(kind, {})[status] = {
                "count": count,
                "oldest_seconds": max(0, int(age.total_seconds())),
            }
            if kind in ("review", "rebuild_memory"):
                projection_lag += count
        started = set()
        assessed = {}
        cases = {}
        for owner, raw in db.sql(
            "SELECT owner,body FROM learning_run WHERE goal_id NOT IN (SELECT id FROM deleted_scope)"
        ):
            run = json.loads(raw)
            started.add(owner)
            for lesson in [*run.get("prior_lessons", []), run.get("lesson", {})]:
                report = lesson.get("quality", {})
                if lesson.get("id") and "attempts" in report:
                    cases[lesson["id"]] = (
                        report["attempts"],
                        len(report.get("previous_failures", [])),
                    )
        for owner, id, raw in db.sql(
            "SELECT owner,id,body FROM attempt WHERE goal_id NOT IN (SELECT id FROM deleted_scope)"
        ):
            attempt = json.loads(raw)
            if (
                attempt.get("result")
                and attempt.get("assessment_kind", "task") == "task"
            ):
                assessed[id] = owner
        closed = set()
        for owner, raw in db.sql(
            "SELECT owner,body FROM review_record WHERE goal_id NOT IN (SELECT id FROM deleted_scope)"
        ):
            if assessed.get(json.loads(raw)["source"]) == owner:
                closed.add(owner)
    return {
        "metric_version": 1,
        "observed_at": observed,
        "jobs": backlog,
        "outstanding_projection_jobs": projection_lag,
        "first_loop": {
            "started_learners": len(started),
            "assessed_and_reviewed_learners": len(closed),
        },
        "case_review": {
            "generated_candidates": sum(attempts for attempts, _ in cases.values()),
            "rejected_candidates": sum(rejected for _, rejected in cases.values()),
        },
    }


def recovery_counts(lines):
    seen = set()
    successes = 0
    for line in lines:
        start = line.find("{")
        if start < 0:
            continue
        try:
            record = json.loads(line[start:])
        except ValueError:
            continue
        if (
            not isinstance(record, dict)
            or record.get("event") != "teaching.request"
            or record.get("operation") != "recover_run"
            or not record.get("run_id")
            or record.get("replayed")
        ):
            continue
        trace = record.get("trace_id")
        if not trace or trace in seen:
            continue
        seen.add(trace)
        successes += int(200 <= record["status"] < 300)
    return {
        "requests": len(seen),
        "successful": successes,
        "success_rate": successes / len(seen) if seen else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--recovery-log",
        action="store_true",
        help="read teaching request logs from standard input",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            recovery_counts(sys.stdin) if args.recovery_log else snapshot(),
            ensure_ascii=False,
            indent=2,
        )
    )
