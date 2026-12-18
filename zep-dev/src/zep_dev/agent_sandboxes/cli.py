"""Command-line entry points for Sandboxes."""

import os
from pathlib import Path

import click

from zep_dev.agent_sandboxes import lifecycle
from zep_dev.agent_sandboxes.spec import (
    DEFAULT_SANDBOX_IMAGE,
    SANDBOX_IMAGE_CONTRACT,
    SANDBOX_IMAGE_LABEL,
    SandboxName,
    VmMemory,
    sandbox_name,
    sandboxes_directory,
)
from zep_dev.infrastructure.completion import matching_directories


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


def _complete_sandbox_name(
    ctx: click.Context, param: click.Parameter, incomplete: str
) -> list[str]:
    try:
        directory = sandboxes_directory(os.environ)
    except (KeyError, ValueError):
        return []
    return matching_directories(directory, incomplete, sandbox_name)


existing_sandbox_argument = click.argument(
    "name", callback=_name, shell_complete=_complete_sandbox_name
)
repositories_argument = click.argument(
    "repository_paths", nargs=-1, type=click.Path(path_type=Path)
)


def _progress(message: str) -> None:
    click.echo(message, err=True)


@click.group(help="Create and manage Sandboxes in which Agents work")
def sandbox() -> None:
    pass


@sandbox.command("create", help="Create a Sandbox")
@click.argument("name", callback=_name)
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
def create_command(
    name: SandboxName,
    link_paths: tuple[Path, ...],
    enter: bool,
    vm_memory: VmMemory,
    image: str,
) -> None:
    lifecycle.create(
        name,
        link_paths,
        vm_memory=vm_memory,
        image=image,
        enter=enter,
        progress=_progress,
    )


@sandbox.command(
    "link",
    help="Create Sandbox repositories from the checked-out branches and tags,"
    " not working-tree changes."
    " Default: the repository containing the current directory",
)
@existing_sandbox_argument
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
@existing_sandbox_argument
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
@existing_sandbox_argument
def describe_command(name: SandboxName) -> None:
    click.echo(lifecycle.describe(name))


@sandbox.command(
    "shell",
    help="If the current Host repository is linked, open a login shell in its"
    " Sandbox repository. Otherwise start in HOME.",
)
@existing_sandbox_argument
def shell_command(name: SandboxName) -> None:
    lifecycle.shell(name)


@sandbox.command("ssh-config", help="Print an SSH Host block for a Sandbox")
@existing_sandbox_argument
def ssh_config_command(name: SandboxName) -> None:
    click.echo(lifecycle.ssh_config(name), nl=False)


@sandbox.command(
    "denials",
    help="Show what a Sandbox's policy denied, from the gateway's last 2,000 log lines",
)
@existing_sandbox_argument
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
@existing_sandbox_argument
@click.option(
    "--discard",
    is_flag=True,
    help="Skip checks for unfinished work and delete without fetching."
    " Work held only in the Sandbox is lost.",
)
def destroy_command(name: SandboxName, discard: bool) -> None:
    lifecycle.destroy(name, discard=discard, progress=_progress)
