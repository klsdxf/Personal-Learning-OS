"""Dedicated trusted worker. Docker is never exposed to the API or learner container."""

import json
import os
import re
import subprocess
import time

from .db import init, now, tx, uid
from .extensions import feature
from .learning import string

TEST_REVISION = "routing-1"
# The worker compares stdout outside the container. Each case uses a fresh container.
LEGACY_CASES = ((4, "低"), (5, "高"), (9, "高"))
SUITES = {
    "routing-1": LEGACY_CASES,
    "routing-2": (*LEGACY_CASES, (-1, "低"), (6, "高")),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS execution(id TEXT PRIMARY KEY,owner TEXT REFERENCES account ON DELETE CASCADE,goal_id TEXT REFERENCES goal ON DELETE CASCADE, code TEXT, status TEXT, lease BIGINT, claim TEXT, result TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS execution_test(execution_id TEXT PRIMARY KEY REFERENCES execution ON DELETE CASCADE,revision TEXT NOT NULL,cases TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS execution_ready ON execution(status,lease);
"""


def enqueue(db, g, p):
    feature("executions")
    revision = p.get("test_revision")
    if (
        p.get("language") != "python"
        or not isinstance(revision, str)
        or revision not in SUITES
    ):
        from .db import fail

        fail("UNSUPPORTED_EXECUTION")
    id = uid()
    db.sql(
        "INSERT INTO execution VALUES(?,?,?,?,?,?,?,?,?)",
        id,
        g["owner"],
        g["id"],
        string(p, "code", limit=12000),
        "pending",
        0,
        None,
        None,
        now(),
    )
    db.sql(
        "INSERT INTO execution_test VALUES(?,?,?)",
        id,
        revision,
        json.dumps(SUITES[revision]),
    )
    return {"id": id, "status": "pending", "test_revision": revision}


def docker(*args, input=None, timeout=10):
    return subprocess.run(
        ["docker", *args], input=input, capture_output=True, timeout=timeout, check=True
    )


def execute(code, image, revision=TEST_REVISION, cases=LEGACY_CASES):
    if not re.fullmatch(r"[A-Za-z0-9./:_-]+@sha256:[0-9a-f]{64}", image):
        return {"status": "environment_error", "retryable": True}
    counts = 0
    for value, expected in cases:
        name = "teaching-" + uid()
        # Feed a one-line JSON envelope to the runner. No host path is mounted.
        wrapper = (
            "import sys,json,io;code,value=json.loads(sys.stdin.readline());"
            "sys.stdin=io.StringIO(str(value)+'\\n');exec(compile(code,'exercise','exec'),{'__name__':'__main__'})"
        )
        try:
            docker(
                "create",
                "-i",
                "--name",
                name,
                "--pull=never",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--user=65534:65534",
                "--cpus=0.5",
                "--memory=64m",
                "--memory-swap=64m",
                "--pids-limit=16",
                "--ulimit",
                "cpu=2:3",
                "--ulimit",
                "fsize=65536:65536",
                "--log-driver=none",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,nodev,size=1m",
                image,
                "python",
                "-I",
                "-B",
                "-c",
                wrapper,
            )
            # Stream through a capped reader. Docker client stderr is not learner feedback.
            import threading

            with subprocess.Popen(
                ["docker", "start", "-ai", name],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ) as proc:
                output = bytearray()
                overflow = threading.Event()

                def read():
                    while chunk := proc.stdout.read(512):
                        if len(output) + len(chunk) > 4096:
                            overflow.set()
                            return
                        output.extend(chunk)

                reader = threading.Thread(target=read, daemon=True)
                reader.start()
                try:
                    proc.stdin.write((json.dumps([code, value]) + "\n").encode())
                    proc.stdin.close()
                    until = time.monotonic() + 5
                    while (
                        proc.poll() is None
                        and not overflow.is_set()
                        and time.monotonic() < until
                    ):
                        time.sleep(0.02)
                    if overflow.is_set() or proc.poll() is None:
                        return {
                            "status": "output_limit"
                            if overflow.is_set()
                            else "timeout",
                            "test_revision": revision,
                        }
                    reader.join(1)
                    if overflow.is_set():
                        return {
                            "status": "output_limit",
                            "test_revision": revision,
                        }
                    if proc.returncode in (137, 152):
                        return {
                            "status": "resource_limit",
                            "test_revision": revision,
                        }
                    if proc.returncode:
                        return {"status": "code_error", "test_revision": revision}
                    counts += output.decode(errors="replace").strip() == expected
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(timeout=3)
        finally:
            docker("rm", "-f", name)
    return {
        "status": "passed" if counts == len(cases) else "not_passed",
        "passed": counts,
        "total": len(cases),
        "test_revision": revision,
    }


def tick():
    feature("executions")
    claim = uid()
    with tx(True) as db:
        row = db.sql(
            "SELECT id,code FROM execution WHERE status='pending' OR (status='running' AND lease<?) ORDER BY created LIMIT 1"
            + (" FOR UPDATE SKIP LOCKED" if db.pg else ""),
            int(time.time()),
        ).fetchone()
        if not row:
            return False
        db.sql(
            "UPDATE execution SET status='running',lease=?,claim=? WHERE id=?",
            int(time.time()) + 180,
            claim,
            row[0],
        )
        snapshot = db.sql(
            "SELECT revision,cases FROM execution_test WHERE execution_id=?", row[0]
        ).fetchone()
        revision, cases = (
            (snapshot[0], json.loads(snapshot[1]))
            if snapshot
            else (TEST_REVISION, LEGACY_CASES)
        )
    image = os.getenv("EXECUTION_IMAGE", "")
    try:
        result = execute(row[1], image, revision, cases)
    except (OSError, subprocess.SubprocessError):
        result = {"status": "environment_error", "retryable": True}
    result.update(image=image, test_revision=revision)
    with tx(True) as db:
        db.sql(
            "UPDATE execution SET status=?,result=?,claim=NULL WHERE id=? AND claim=?",
            result["status"],
            json.dumps(result),
            row[0],
            claim,
        )
    return True


if __name__ == "__main__":
    init()
    while True:
        if not tick():
            time.sleep(1)
