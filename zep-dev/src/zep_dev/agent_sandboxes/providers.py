"""zep-dev's OpenShell providers: every credential a Sandbox uses, held by zep-dev's OpenShell gateway.

A Sandbox sees only their placeholders; OpenShell's proxy replaces them on the way out, at the
endpoints of each provider's profile, which allow reads only.
"""

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import SecretStr

from zep_dev.agent_sandboxes.resources import resource
from zep_dev.errors import ZepDevError


@dataclass(frozen=True)
class ProviderKind:
    """One of zep-dev's providers, and the credentials it needs."""

    name: str
    title: str
    variables: tuple[str, ...]
    filename: str
    wanted: str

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
    filename="github-token",
    # GHCR accepts only classic tokens. A token's write:packages would reach the Sandbox as a
    # push-scoped registry token: GHCR's token endpoint is a GET, which read-only rules allow.
    wanted="a classic GitHub token with the repo and read:packages scopes, and not"
    " write:packages",
)
NEXUS = ProviderKind(
    name="nexus",
    title="Nexus",
    # Both halves become placeholders: the proxy resolves every placeholder in a decoded
    # Basic credential, so the Sandbox never sees the username either.
    variables=("NEXUS_USERNAME", "NEXUS_PASSWORD"),
    filename="nexus-credentials",
    wanted="your Nexus credentials as username:password",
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
            providers.append(_read(kind, name))
        except ZepDevError as error:
            errors.append(f"  {kind.title}: {error}")
    if errors:
        raise ZepDevError("Cannot create OpenShell providers:\n" + "\n".join(errors))
    return tuple(providers)


def _read(kind: ProviderKind, name: str) -> NewProvider:
    keys = kind.variables
    if any(key in os.environ for key in keys):
        missing = [key for key in keys if not os.environ.get(key, "").strip()]
        if missing:
            raise ZepDevError(f"Set {' and '.join(missing)} to a non-empty value")
        credentials = {key: SecretStr(os.environ[key]) for key in keys}
        return NewProvider(kind, name, credentials, " and ".join(keys))

    config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config.is_absolute():
        config = Path.home() / ".config"
    path = config / "zep-dev" / "credentials" / kind.filename
    try:
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise ZepDevError(
            f"Set {' and '.join(keys)} or create {path} with {kind.wanted}"
        ) from None
    except (OSError, UnicodeError):
        raise ZepDevError(f"Cannot read credential file {path} as UTF-8") from None
    if not text:
        raise ZepDevError(f"Credential file {path} is empty")
    # A token is one field. Split Nexus credentials only at the first colon.
    values = text.split(":", len(keys) - 1)
    if len(values) != len(keys) or not all(value.strip() for value in values):
        raise ZepDevError(f"Credential file {path} must hold {kind.wanted}")
    credentials = {
        key: SecretStr(value) for key, value in zip(keys, values, strict=True)
    }
    home = Path.home()
    source = f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)
    return NewProvider(kind, name, credentials, source)
