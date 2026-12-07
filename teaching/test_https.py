"""Optional teaching/companion release test with verified TLS and real processes."""

import ipaddress
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4


def issue_certificate(folder):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [x509.NameAttribute(x509.NameOID.COMMON_NAME, "local release test")]
    )
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .issuer_name(name)
        .subject_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    (folder / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(
    os.getenv("TEACHING_HTTPS_TEST") == "1", "enable with companion checkout available"
)
class WireTest(unittest.TestCase):
    def test_delegation_and_event_ack_over_tls(self):
        import httpx
        from companion import events
        from companion.store import Store, transaction

        with ExitStack() as stack:
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            issue_certificate(folder)
            tp, cp = port(), port()
            while tp == cp:
                cp = port()
            origin = f"https://127.0.0.1:{tp}"
            consumer = f"https://127.0.0.1:{cp}"
            actor = secrets.token_urlsafe(32)
            event_secret = secrets.token_urlsafe(40)
            stack.enter_context(
                patch.dict(
                    os.environ,
                    {
                        "NO_PROXY": "127.0.0.1",
                        "DATABASE_URL": "",
                        "COOKIE_SECURE": "1",
                        "SSL_CERT_FILE": str(folder / "cert.pem"),
                        "LEARNING_DB": str(folder / "teaching.db"),
                        "COMPANION_DB": str(folder / "companion.db"),
                        "COMPANION_MODE": "production",
                        "TEACHING_ORIGIN": origin,
                        "COMPANION_CALLBACK": consumer + "/callback",
                        "TEACHING_TOKEN_SECRET": secrets.token_urlsafe(40),
                        "COMPANION_CLIENT_SECRET": secrets.token_urlsafe(40),
                        "COMPANION_EVENT_SECRET": event_secret,
                        "TEACHING_CONSUMER_TOKEN": event_secret,
                        "TEACHING_TOKENS": "{}",
                        "TEACHING_GRANTS": "{}",
                    },
                )
            )

            def launch(module, port, base):
                server = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        module,
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--ssl-certfile",
                        str(folder / "cert.pem"),
                        "--ssl-keyfile",
                        str(folder / "key.pem"),
                        "--no-access-log",
                    ]
                )

                def stop():
                    server.terminate()
                    server.wait(timeout=10)

                stack.callback(stop)
                client = stack.enter_context(httpx.Client(base_url=base, timeout=5))
                for _ in range(60):
                    if server.poll() is not None:
                        self.fail("Server exited before readiness")
                    try:
                        if client.get("/openapi.json").is_success:
                            return client
                    except httpx.ConnectError:
                        time.sleep(0.15)
                self.fail("TLS service failed readiness")

            def post(client, path, data):
                response = client.post(
                    path, json=data, headers={"Idempotency-Key": uuid4().hex}
                )
                self.assertTrue(response.is_success, response.text)
                return response.json()

            teacher = launch("teaching.api:app", tp, origin)
            sub = post(
                teacher,
                "/api/v1/auth/register",
                {"login": "wire-test", "password": secrets.token_urlsafe(20)},
            )["user_id"]
            os.environ["COMPANION_USERS"] = json.dumps({sub: actor})
            client = launch("companion.api:app", cp, consumer)
            client.headers["Authorization"] = "Bearer " + actor
            prefix = "/api/v1/companion/"
            goal = post(teacher, "/api/v1/goals", {"objective": "完成条件路由验收"})
            gid = goal["id"]
            path = "/api/v1/goals/" + gid

            def command(url, body):
                version = teacher.get(path).json()["version"]
                return post(teacher, url, dict(body, expected_version=version))

            auth = post(client, prefix + "teaching-authorization", {"goal_id": gid})
            grant = command(
                path + "/authorize", dict(parse_qsl(urlsplit(auth["url"]).query))
            )
            post(
                client,
                prefix + "teaching-callback",
                dict(parse_qsl(urlsplit(grant["redirect"]).query)),
            )
            events.poll()
            profile = command(path + "/profiles", {})
            command(
                "/api/v1/profiles/" + profile["id"] + "/decision",
                {"decision": "accept"},
            )
            plan = command(path + "/plans", {})
            command("/api/v1/plans/" + plan["id"] + "/decision", {"decision": "accept"})
            events.poll()
            events.poll()
            with transaction(os.environ["COMPANION_DB"]) as db:
                self.assertEqual(len(Store(db, sub).all("seen_events")), 2)
            card = client.get(prefix + "value-cards", params={"goal_id": gid})
            self.assertEqual(card.status_code, 200, card.text)
            command(path + "/revoke", {"grant_id": grant["grant_id"]})
            events.poll()
            self.assertEqual(
                client.get(prefix + "value-cards", params={"goal_id": gid}).status_code,
                403,
            )
