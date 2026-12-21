"""zep-dev's OpenShell providers: every credential a Sandbox uses, held by zep-dev's OpenShell gateway.

A Sandbox sees only their placeholders; OpenShell's proxy replaces them on the way out, at the
endpoints of each provider's profile, which allow reads only.
"""

import hashlib
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import SecretStr

from zep_dev.agent_sandboxes.resources import resource
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.registry import (
    container_auth_paths,
    resolve_registry_login,
)


@dataclass(frozen=True)
class ProviderKind:
    """One of zep-dev's providers, and the credentials it needs."""

    name: str
    title: str
    variables: tuple[str, ...]

    def profile(self) -> tuple[str, str]:
        """Its profile's id, from a hash of the packaged profile, and the document to import.

        A changed profile in a zep-dev release gets a new id, and so a new provider.
        """
        content = resource(f"{self.name}-provider-profile.yaml").read_text()
        digest = hashlib.sha256(content.encode()).hexdigest()[:8]
        profile = f"zep-dev-{self.name}-{digest}"
        return profile, f"id: {profile}\n{content}"


GITHUB = ProviderKind(
    name="github",
    title="GitHub",
    variables=("GITHUB_TOKEN",),
)
NEXUS = ProviderKind(
    name="nexus",
    title="Nexus",
    # Both halves become placeholders: the proxy resolves every placeholder in a decoded
    # Basic credential, so the Sandbox never sees the username either.
    variables=("NEXUS_USERNAME", "NEXUS_PASSWORD"),
)
PROVIDER_KINDS = (GITHUB, NEXUS)


@dataclass(frozen=True)
class NewProvider:
    """A provider of zep-dev's to create, with the credentials read for it."""

    kind: ProviderKind
    name: str
    credentials: Mapping[str, SecretStr]
    source: str


def new_providers(missing: Mapping[ProviderKind, str]) -> tuple[NewProvider, ...]:
    """Resolve all missing providers before creating any of them."""
    providers = []
    errors = []
    for kind, name in missing.items():
        try:
            providers.append(_resolve_provider(kind, name))
        except ZepDevError as error:
            errors.append(f"  {kind.title}: {error}")
    if errors:
        raise ZepDevError("Cannot create OpenShell providers:\n" + "\n".join(errors))
    return tuple(providers)


def _resolve_provider(kind: ProviderKind, name: str) -> NewProvider:
    keys = kind.variables
    if any(key in os.environ for key in keys):
        missing = [key for key in keys if not os.environ.get(key, "").strip()]
        if missing:
            raise ZepDevError(f"Set {' and '.join(missing)} to a non-empty value")
        credentials = {key: SecretStr(os.environ[key]) for key in keys}
        return NewProvider(kind, name, credentials, " and ".join(keys))

    if kind == GITHUB:
        return _github_provider(name)
    if kind == NEXUS:
        return _nexus_provider(name)
    raise ValueError(f"Unknown provider kind: {kind.name}")


def _github_provider(name: str) -> NewProvider:
    paths = container_auth_paths()
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if runtime.is_absolute():
        paths = (runtime / "containers/auth.json", *paths)
    # GHCR accepts only classic tokens. A token's write:packages would reach the Sandbox as a
    # push-scoped registry token: GHCR's token endpoint is a GET, which read-only rules allow.
    try:
        login = resolve_registry_login("ghcr.io", paths)
    except (ZepDevError, ValueError) as error:
        raise ZepDevError(
            f"{error}. Set GITHUB_TOKEN to a classic"
            " GitHub token with repo and read:packages, not write:packages"
        ) from None
    home = Path.home()
    path = login.source
    source = f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)
    return NewProvider(
        GITHUB, name, {"GITHUB_TOKEN": login.password}, f"{source} (ghcr.io)"
    )


def _maven_server(path: Path, server_id: str) -> ET.Element:
    try:
        root = ET.parse(path).getroot()
    except OSError as error:
        raise ZepDevError(f"cannot read settings: {error.strerror}") from None
    except (ET.ParseError, LookupError, ValueError):
        raise ZepDevError("invalid Maven settings XML") from None

    for server in root.findall("{*}servers/{*}server"):
        if (server.findtext("{*}id") or "").strip() == server_id:
            return server
    raise ZepDevError("no matching Maven server")


def _maven_value(server: ET.Element, field: str) -> SecretStr:
    value = (server.findtext(f"{{*}}{field}") or "").strip()
    if match := re.fullmatch(r"\$\{env\.([A-Za-z_][A-Za-z0-9_]*)\}", value):
        value = os.environ.get(match[1], "")
        if not value.strip():
            raise ZepDevError(f"{match[1]} is unset or empty")
    elif "${" in value:
        raise ZepDevError(f"unsupported expression in {field}")
    elif value.startswith("{"):
        raise ZepDevError(f"encrypted {field}")
    elif not value:
        raise ZepDevError(f"missing {field}")
    return SecretStr(value)


def _nexus_provider(name: str) -> NewProvider:
    server_id = "zepben-maven"
    path = Path("~/.m2/settings.xml")
    source = f"{path} ({server_id})"
    try:
        server = _maven_server(path.expanduser(), server_id)
        credentials = {
            "NEXUS_USERNAME": _maven_value(server, "username"),
            "NEXUS_PASSWORD": _maven_value(server, "password"),
        }
    except ZepDevError as error:
        raise ZepDevError(
            f"{source}: {error}. Set NEXUS_USERNAME and NEXUS_PASSWORD"
        ) from None
    return NewProvider(NEXUS, name, credentials, source)
