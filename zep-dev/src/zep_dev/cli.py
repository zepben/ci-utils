import logging
import os
import sysconfig
from subprocess import CalledProcessError
from typing import override

import click

from zep_dev.agent_sandboxes.cli import sandbox
from zep_dev.ci.cli import ci
from zep_dev.development_environments.cli import (
    distribution,
    environment,
    images_group,
    secrets_group,
    terraform_group,
)
from zep_dev.errors import ZepDevError
from zep_dev.groups.chart import chart
from zep_dev.groups.runtime_contract import runtime_contract
from zep_dev.groups.tools import tools
from zep_dev.infrastructure.registry import resolve_registry_config
from zep_dev.infrastructure.tools import get_bin_dir

LOG = logging.getLogger(__name__)


def failure_message(error: Exception) -> str:
    """str(error) plus the notes and captured stderr it leaves out."""
    parts = [str(error), *getattr(error, "__notes__", [])]
    if isinstance(error, CalledProcessError) and isinstance(error.stderr, str):
        detail = error.stderr.strip()
        if detail and detail not in "\n".join(parts):
            parts.append(detail)
    return "\n".join(parts)


class Cli(click.Group):
    """Report expected failures as one message; keep tracebacks behind -v."""

    @override
    def invoke(self, ctx: click.Context) -> object:
        try:
            return super().invoke(ctx)
        except (ZepDevError, ValueError, CalledProcessError) as error:
            if ctx.params.get("verbose"):
                raise
            raise click.ClickException(failure_message(error)) from error


@click.group(
    cls=Cli,
    help="Manage development Environments, Agent Sandboxes, charts and repository CI utilities",
)
@click.option(
    "-v", "--verbose", count=True, help="Increase log verbosity (-v=INFO, -vv=DEBUG)"
)
def cli(verbose: int) -> None:
    configure_logging(verbose)
    add_bin_dir_to_path()
    configure_helm_registry()


def add_bin_dir_to_path() -> None:
    # We need to add our bin dir at the start of path to be sure
    # we always resolve our installed tools and not whatever is
    # in the user's env.
    # Then our environment's scripts directory, where ct finds yamale and yamllint.
    entries = [str(get_bin_dir().resolve()), sysconfig.get_path("scripts")]
    os.environ["PATH"] = os.pathsep.join([*entries, os.environ.get("PATH", "")])


def configure_helm_registry() -> None:
    if "HELM_REGISTRY_CONFIG" in os.environ:
        return
    # Helm uses it's own standard location for the registry by default. The structure is
    # exactly the same as the docker/podman registry config, so just locate and use it directly
    # instead of requiring people to duplicate the file. It is implemented as an env var so that
    # child processes (like ct) can inherit the same config.
    registry_config = resolve_registry_config()
    if registry_config is not None:
        LOG.debug("Setting registry config: HELM_REGISTRY_CONFIG=%s", registry_config)
        os.environ["HELM_REGISTRY_CONFIG"] = str(registry_config)


def configure_logging(verbose: int) -> None:
    if verbose == 0:
        level = logging.WARNING
    elif verbose == 1:
        level = logging.INFO
    else:
        level = logging.DEBUG
    logging.basicConfig(level=level)


cli.add_command(environment)
cli.add_command(distribution)
cli.add_command(images_group)
cli.add_command(tools)
cli.add_command(chart)
cli.add_command(ci)
cli.add_command(runtime_contract)
cli.add_command(secrets_group)
cli.add_command(sandbox)
cli.add_command(terraform_group)
