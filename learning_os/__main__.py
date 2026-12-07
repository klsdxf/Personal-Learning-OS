"""Start the combined application from a checkout with Docker Compose."""

import argparse
import os
from pathlib import Path
import secrets
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="personal-learning-os")
    parser.add_argument(
        "--env-file", type=Path, help="existing teaching settings and database password"
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    existing = args.env_file.resolve() if args.env_file else None
    if existing and not existing.is_file():
        parser.error("The supplied teaching environment file does not exist")
    config = root / ".local" / "integrated.env"
    config.parent.mkdir(exist_ok=True)
    if not config.exists():
        names = (
            "POSTGRES_PASSWORD",
            "TEACHING_TOKEN_SECRET",
            "COMPANION_CLIENT_SECRET",
            "COMPANION_EVENT_SECRET",
        )
        with tempfile.NamedTemporaryFile(
            "w", dir=config.parent, encoding="ascii", delete=False
        ) as temp:
            for name in names:
                print(name + "=" + secrets.token_hex(32), file=temp)
        try:
            os.link(temp.name, config)
        except FileExistsError:
            pass
        finally:
            Path(temp.name).unlink()
    command = ["docker", "compose", "--env-file", str(config)]
    if existing:
        command.extend(["--env-file", str(existing)])
    command.extend(
        [
            "-p",
            args.project,
            "-f",
            "compose.teaching.yaml",
            "-f",
            "compose.integrated.yaml",
            "up",
            "--build",
            "--wait",
            "--wait-timeout",
            "120",
            "-d",
        ]
    )
    subprocess.run(command, cwd=root, check=True)


if __name__ == "__main__":
    main()
