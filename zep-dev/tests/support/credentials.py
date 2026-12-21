"""Write synthetic Host credentials under a test's isolated home."""

import base64
import json
from pathlib import Path
from xml.sax.saxutils import escape


def write_registry_login(
    path: Path, *, registry: str = "ghcr.io", username: str = "user", password: str
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    auth = base64.b64encode(f"{username}:{password}".encode()).decode()
    path.write_text(json.dumps({"auths": {registry: {"auth": auth}}}), encoding="utf-8")


def write_maven_settings(path: Path, *, username: str = "user", password: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "<settings><servers><server><id>zepben-maven</id>"
        f"<username>{escape(username)}</username><password>{escape(password)}</password>"
        "</server></servers></settings>",
        encoding="utf-8",
    )
