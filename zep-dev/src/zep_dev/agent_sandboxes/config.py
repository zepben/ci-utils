"""Read sandboxes.yaml from the Developer's Host configuration only.

An Agent can write to Binds and Clones. A file there must not select the next
Sandbox's Agents or widen its Mounts.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from zep_dev.agent_sandboxes.spec import sandboxes_config_path
from zep_dev.errors import ZepDevError


class _Document(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    agents: dict[str, str] = Field(default_factory=dict)
    mounts: tuple[str, ...] = ()


@dataclass(frozen=True)
class SandboxesConfig:
    path: Path
    home: Path
    agents: Mapping[str, str]
    mounts: tuple[str, ...]


def read_config(environ: Mapping[str, str]) -> SandboxesConfig:
    path = sandboxes_config_path(environ)
    try:
        document = yaml.safe_load(path.read_text())
        entries = _Document.model_validate({} if document is None else document)
    except FileNotFoundError:
        entries = _Document()
    except (OSError, UnicodeError, ValidationError, yaml.YAMLError) as error:
        raise ZepDevError(f"Cannot read {path}: {error}") from error
    return SandboxesConfig(path, Path(environ["HOME"]), entries.agents, entries.mounts)
