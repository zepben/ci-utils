"""Discover the caller's Helm and container registry configuration and logins."""

import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from zep_dev.errors import ZepDevError


def container_auth_paths() -> tuple[Path, ...]:
    home = Path.home()
    return home / ".config/containers/auth.json", home / ".docker/config.json"


REGISTRY_CONFIG_PATHS = (
    Path.home() / ".config/helm/registry/config.json",
    *container_auth_paths(),
)


def resolve_registry_config() -> Path | None:
    return next((path for path in REGISTRY_CONFIG_PATHS if path.is_file()), None)


class RegistryCredential(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    auth: str | None = None


class RegistryConfig(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    auths: dict[str, RegistryCredential] = Field(default_factory=dict)
    credHelpers: dict[str, str] = Field(default_factory=dict)
    credsStore: str | None = None

    @classmethod
    def read(cls, path: Path) -> Self:
        try:
            return cls.model_validate_json(path.read_text(encoding="utf-8"))
        except OSError as error:
            raise ZepDevError(f"Cannot read {path}: {error.strerror}") from None
        except UnicodeDecodeError:
            raise ValueError(
                f"{path}: invalid UTF-8 in container registry configuration"
            ) from None
        except ValidationError as error:
            raise ValueError(
                f"{path}: invalid container registry configuration"
            ) from error


@dataclass(frozen=True)
class RegistryLogin:
    source: Path
    username: str
    password: SecretStr


def find_registry_entry(
    registry: str, paths: tuple[Path, ...]
) -> tuple[Path, RegistryCredential]:
    for path in paths:
        if path.is_file():
            entry = RegistryConfig.read(path).auths.get(registry)
            if entry is not None:
                return path, entry
    searched = ", ".join(map(str, paths))
    raise ZepDevError(f"No login for {registry} found in {searched}")


def resolve_registry_login(registry: str, paths: tuple[Path, ...]) -> RegistryLogin:
    path, entry = find_registry_entry(registry, paths)
    if entry.auth is None:
        raise ValueError(
            f"credential for {registry} in {path} has no inline auth value"
        )
    try:
        decoded = base64.b64decode(entry.auth, validate=True).decode("utf-8")
    except ValueError:
        raise ValueError(f"invalid credential for {registry} in {path}") from None
    username, _, password = decoded.partition(":")
    if not username or not password:
        raise ValueError(f"credential for {registry} in {path} is incomplete")
    return RegistryLogin(path, username, SecretStr(password))
