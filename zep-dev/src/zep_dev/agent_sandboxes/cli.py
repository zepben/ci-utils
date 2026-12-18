"""Command-line entry points for Sandboxes."""

from pathlib import Path

import click

from zep_dev.agent_sandboxes import lifecycle
from zep_dev.agent_sandboxes.providers import GITHUB, NEXUS
from zep_dev.agent_sandboxes.spec import (
    DEFAULT_SANDBOX_IMAGE,
    SANDBOX_IMAGE_CONTRACT,
    SANDBOX_IMAGE_LABEL,
    SandboxName,
    VmMemory,
    sandbox_name,
)


def _name(ctx: click.Context, param: click.Parameter, value: str) -> SandboxName:
    try:
        return sandbox_name(value)
    except ValueError as error:
        raise click.BadParameter(str(error)) from error


def _vm_memory(ctx: click.Context, param: click.Parameter, value: str) -> VmMemory:
    try:
        return VmMemory.parse(value)
    except ValueError as error:
        raise click.BadParameter(str(error)) from error


name_argument = click.argument("name", callback=_name)
repositories_argument = click.argument(
    "repository_paths", nargs=-1, type=click.Path(path_type=Path)
)


def _progress(message: str) -> None:
    click.echo(message, err=True)


@click.group(help="Create and manage Sandboxes in which Agents work")
def sandbox() -> None:
    pass


@sandbox.command("create", help="Create a Sandbox")
@name_argument
@click.option(
    "--link",
    "link_paths",
    multiple=True,
    is_flag=False,
    flag_value=".",
    type=click.Path(path_type=Path),
    help="Link the committed branch and tags, not working-tree changes; repeatable."
    " Without a value, the one containing the current directory",
)
@click.option(
    "--enter",
    is_flag=True,
    help="Open a shell in the Sandbox once everything succeeded",
)
@click.option(
    "--vm-memory",
    default="8Gi",
    show_default=True,
    callback=_vm_memory,
    help="The VM's memory, in whole GiB",
)
@click.option(
    "--image",
    default=DEFAULT_SANDBOX_IMAGE,
    show_default=True,
    help="The Sandbox image, built from ci-utils' sandbox-image/ or FROM it;"
    f" it must carry the label {SANDBOX_IMAGE_LABEL}={SANDBOX_IMAGE_CONTRACT}",
)
@click.option(
    GITHUB.option,
    "github_token_file",
    type=click.Path(dir_okay=False, allow_dash=True, path_type=Path),
    envvar="ZEP_DEV_GITHUB_TOKEN_FILE",
    help=f"For the GitHub OpenShell provider: {GITHUB.wanted}. Read only when that"
    " provider does not exist yet; - reads standard input",
)
@click.option(
    NEXUS.option,
    "nexus_credentials_file",
    type=click.Path(dir_okay=False, allow_dash=True, path_type=Path),
    envvar="ZEP_DEV_NEXUS_CREDENTIALS_FILE",
    help=f"For the Nexus OpenShell provider: {NEXUS.wanted}. Read only when that"
    " provider does not exist yet; - reads standard input",
)
def create_command(
    name: SandboxName,
    link_paths: tuple[Path, ...],
    enter: bool,
    vm_memory: VmMemory,
    image: str,
    github_token_file: Path | None,
    nexus_credentials_file: Path | None,
) -> None:
    lifecycle.create(
        name,
        link_paths,
        vm_memory=vm_memory,
        image=image,
        credential_files={GITHUB: github_token_file, NEXUS: nexus_credentials_file},
        enter=enter,
        progress=_progress,
    )


@sandbox.command(
    "link",
    help="Create Sandbox repositories from the checked-out branches and tags,"
    " not working-tree changes."
    " Default: the repository containing the current directory",
)
@name_argument
@repositories_argument
def link_command(name: SandboxName, repository_paths: tuple[Path, ...]) -> None:
    lifecycle.link(name, repository_paths or (Path("."),), _progress)


@sandbox.command(
    "unlink",
    help="Fetch all local branches, then delete the selected Sandbox repositories."
    " Each needs a clean working tree,"
    " a checked-out branch and no stashes. Default: the repository containing the current"
    " directory",
)
@name_argument
@repositories_argument
@click.option(
    "--discard",
    is_flag=True,
    help="Skip checks for unfinished work and delete without fetching."
    " Work held only in the selected Sandbox repositories is lost.",
)
def unlink_command(
    name: SandboxName, repository_paths: tuple[Path, ...], discard: bool
) -> None:
    lifecycle.unlink(name, repository_paths or (Path("."),), _progress, discard=discard)


@sandbox.command("list", help="Print the names of all Sandboxes")
def list_command() -> None:
    for name in lifecycle.list_sandboxes():
        click.echo(name)


@sandbox.command("describe", help="Show a Sandbox's spec, VM and Kind nodes")
@name_argument
def describe_command(name: SandboxName) -> None:
    click.echo(lifecycle.describe(name))


@sandbox.command(
    "shell",
    help="If the current Host repository is linked, open a login shell in its"
    " Sandbox repository. Otherwise start in HOME.",
)
@name_argument
def shell_command(name: SandboxName) -> None:
    lifecycle.shell(name)


@sandbox.command("ssh-config", help="Print an SSH Host block for a Sandbox")
@name_argument
def ssh_config_command(name: SandboxName) -> None:
    click.echo(lifecycle.ssh_config(name), nl=False)


@sandbox.command(
    "denials",
    help="Show what a Sandbox's policy denied, from the gateway's last 2,000 log lines",
)
@name_argument
@click.option("--follow", is_flag=True, help="Keep showing denials as they happen")
def denials_command(name: SandboxName, follow: bool) -> None:
    for line in lifecycle.denials(name, follow=follow):
        click.echo(line)


@sandbox.command(
    "destroy",
    help="Fetch all local branches from every linked repository, then delete the"
    " Sandbox and its VM. Each Sandbox repository needs a clean working tree,"
    " a checked-out branch and no stashes.",
)
@name_argument
@click.option(
    "--discard",
    is_flag=True,
    help="Skip checks for unfinished work and delete without fetching."
    " Work held only in the Sandbox is lost.",
)
def destroy_command(name: SandboxName, discard: bool) -> None:
    lifecycle.destroy(name, discard=discard, progress=_progress)
