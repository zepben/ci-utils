"""Distribution schema, Applications and their repositories, and chart selections."""

from collections.abc import Iterator
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    field_validator,
)

from zep_dev.development_environments.names import NonEmptyStr

APPLICATION_REPOSITORIES: dict[str, str] = {
    "ewb": "energy-workbench-server",
    "eas": "evolve-app-server",
    "hcs": "hosting-capacity-service",
    "eas-web-client": "evolve-web-app",
    "metric-collector": "metric-collector",
    "temporal-platform-worker": "temporal-platform-worker",
}


def _known_application(name: str) -> str:
    if name not in APPLICATION_REPOSITORIES:
        known = ", ".join(APPLICATION_REPOSITORIES)
        raise ValueError(f"unknown Application {name!r}; expected one of {known}")
    return name


type ChartName = Annotated[str, AfterValidator(_known_application)]

GHCR_REGISTRY = "ghcr.io"
APP_HELM_TIMEOUT = "10m"

type FullCommitSha = Annotated[
    str,
    Field(min_length=40, max_length=40, pattern=r"^[0-9a-f]{40}$"),
]


class VersionLocator(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: NonEmptyStr


class PullRequestLocator(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pullRequest: PositiveInt


class BranchLocator(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch: NonEmptyStr


class CommitLocator(BaseModel):
    model_config = ConfigDict(extra="forbid")

    commit: FullCommitSha


class LocalLocator(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local: Literal[True]

    @field_validator("local", mode="before")
    @classmethod
    def require_true(cls, value: object) -> object:
        if value is not True:
            raise ValueError("local must be true")
        return value


# Each locator has one field.
# YAML such as {version: "1.0.0"} is valid.
# Two keys in one locator are rejected.
# https://docs.pydantic.dev/latest/concepts/unions/
type ChartLocator = (
    VersionLocator | PullRequestLocator | BranchLocator | CommitLocator | LocalLocator
)

type Charts = dict[ChartName, ChartLocator]


def ordered_charts(
    charts: Charts,
) -> Iterator[tuple[ChartName, ChartLocator]]:
    for name in sorted(charts):
        if name in charts:
            yield name, charts[name]


class DistributionMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NonEmptyStr


class Distribution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metadata: DistributionMetadata
    charts: Charts
