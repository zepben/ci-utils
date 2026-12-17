"""zep-dev's OpenShell providers: every credential a Sandbox uses, held by zep-dev's OpenShell gateway.

A Sandbox sees only their placeholders; OpenShell's proxy replaces them on the way out, at the
endpoints of each provider's profile, which allow reads only.
"""

import hashlib
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import SecretStr

from zep_dev.agent_sandboxes.resources import resource
from zep_dev.errors import ZepDevError


@dataclass(frozen=True)
class ProviderKind:
    """One of zep-dev's providers, and the credential file it is created from."""

    name: str
    title: str
    option: str
    wanted: str
    credentials: Callable[[str], dict[str, SecretStr]]

    def profile(self) -> tuple[str, str]:
        """Its profile's id, from a hash of the packaged profile, and the document to import.

        A changed profile in a zep-dev release gets a new id, and so a new provider.
        """
        content = resource(f"{self.name}-provider-profile.yaml").read_text()
        digest = hashlib.sha256(content.encode()).hexdigest()[:8]
        profile = f"zep-dev-{self.name}-{digest}"
        return profile, f"id: {profile}\n{content}"


def _github_credentials(text: str) -> dict[str, SecretStr]:
    return {"GITHUB_TOKEN": SecretStr(text)}


def _nexus_credentials(text: str) -> dict[str, SecretStr]:
    # Both halves become placeholders: the proxy resolves every placeholder in a decoded
    # Basic credential, so the Sandbox never sees the username either.
    username, _, password = text.partition(":")
    if not username or not password:
        raise ValueError("must hold username:password")
    return {
        "NEXUS_USERNAME": SecretStr(username),
        "NEXUS_PASSWORD": SecretStr(password),
    }


GITHUB = ProviderKind(
    name="github",
    title="GitHub",
    option="--github-token-file",
    # GHCR accepts only classic tokens. A token's write:packages would reach the Sandbox as a
    # push-scoped registry token: GHCR's token endpoint is a GET, which read-only rules allow.
    wanted="a classic GitHub token with the repo and read:packages scopes, and not"
    " write:packages",
    credentials=_github_credentials,
)
NEXUS = ProviderKind(
    name="nexus",
    title="Nexus",
    option="--nexus-credentials-file",
    wanted="your Nexus credentials as username:password",
    credentials=_nexus_credentials,
)
PROVIDER_KINDS = (GITHUB, NEXUS)
STDIN = Path("-")


@dataclass(frozen=True)
class NewProvider:
    """A provider of zep-dev's to create, with the credentials read for it."""

    kind: ProviderKind
    name: str
    credentials: Mapping[str, SecretStr]


def new_providers(
    missing: Mapping[ProviderKind, str],
    credential_files: Mapping[ProviderKind, Path | None],
) -> tuple[NewProvider, ...]:
    """Read the credential file of each missing provider, by name; - reads standard input."""
    from_stdin = [
        kind.option for kind in missing if credential_files.get(kind) == STDIN
    ]
    if len(from_stdin) > 1:
        raise ZepDevError(
            f"Only one of {' and '.join(from_stdin)} can read standard input"
        )
    return tuple(
        NewProvider(kind, name, _read(kind, name, credential_files.get(kind)))
        for kind, name in missing.items()
    )


def _read(
    kind: ProviderKind, name: str, credential_file: Path | None
) -> dict[str, SecretStr]:
    if credential_file is None:
        raise ZepDevError(
            f"The {kind.title} OpenShell provider {name} does not exist yet; pass"
            f" {kind.option} with {kind.wanted}"
        )
    text = (
        sys.stdin.read() if credential_file == STDIN else credential_file.read_text()
    ).strip()
    try:
        if not text:
            raise ValueError("is empty")
        return kind.credentials(text)
    except ValueError as error:
        raise ZepDevError(
            f"The {kind.title} credential file {credential_file} {error}"
        ) from None
