"""Command-line entry points for Sandboxes."""

import os
from pathlib import Path

import click

from zep_dev.agent_sandboxes import lifecycle
from zep_dev.agent_sandboxes.spec import (
    DEFAULT_SANDBOX_IMAGE,
    SANDBOX_IMAGE_CONTRACT,
    SANDBOX_IMAGE_LABEL,
    AllowedEndpoint,
    SandboxName,
    VmMemory,
    allowed_endpoint,
    sandbox_name,
    sandboxes_directory,
)
from zep_dev.infrastructure.completion import matching_directories


def _name(ctx: click.Context, param: click.Parameter, value: str) -> SandboxName:
    try:
        return sandbox_name(value)
    except ValueError as error:
        raise click.BadParameter(str(error)) from error


def _endpoints(
    ctx: click.Context, param: click.Parameter, values: tuple[str, ...]
) -> tuple[AllowedEndpoint, ...]:
    try:
        return tuple(allowed_endpoint(value) for value in values)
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


def _progress(message: str) -> None:
    click.echo(message, err=True)


@click.group(help="Create and manage Sandboxes in which Agents work")
def sandbox() -> None:
    pass


@sandbox.command("create", help="Create a Sandbox")
@click.argument("name", callback=_name)
@click.option(
    "--clone",
    "clone_paths",
    multiple=True,
    is_flag=False,
    flag_value=".",
    type=click.Path(path_type=Path),
    help="Clone the current branch and tags, not working-tree changes; repeatable."
    " Without a value, the one containing the current directory",
)
@click.option(
    "--bind",
    "bind_paths",
    multiple=True,
    is_flag=False,
    flag_value=".",
    type=click.Path(path_type=Path),
    help="Mount the Host working tree read-write, including .git and ignored files;"
    " repeatable. Without a value, use the current repository",
)
@click.option(
    "--worktree",
    "worktree_paths",
    multiple=True,
    is_flag=False,
    flag_value=".",
    type=click.Path(path_type=Path),
    help="Create a separate Host worktree on the Sandbox-named branch, sharing writable"
    " Git metadata. Repeatable; without a value, use the current repository",
)
@click.option(
    "--mount",
    "mounts",
    multiple=True,
    metavar="OUTER[:INNER]",
    help="Mount a Host file or directory read-only, in addition to the mounts: of"
    " zep-dev/sandboxes.yaml in $XDG_CONFIG_HOME (~/.config); repeatable."
    " ~ in INNER is the Sandbox's HOME; without INNER, the same path relative to HOME",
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
    clone_paths: tuple[Path, ...],
    bind_paths: tuple[Path, ...],
    worktree_paths: tuple[Path, ...],
    mounts: tuple[str, ...],
    enter: bool,
    vm_memory: VmMemory,
    image: str,
) -> None:
    lifecycle.create(
        name,
        clone_paths,
        bind_paths=bind_paths,
        worktree_paths=worktree_paths,
        mounts=mounts,
        vm_memory=vm_memory,
        image=image,
        enter=enter,
        progress=_progress,
    )


@sandbox.command("list", help="Print the names of all Sandboxes")
def list_command() -> None:
    for name in lifecycle.list_sandboxes(_progress):
        click.echo(name)


@sandbox.command("describe", help="Show a Sandbox's spec, VM and Kind nodes")
@existing_sandbox_argument
def describe_command(name: SandboxName) -> None:
    click.echo(lifecycle.describe(name, _progress))


@sandbox.command(
    "shell",
    help="Open a login shell in the Clone, Bind or Worktree for the current Host repository"
    " if available. Otherwise start in HOME.",
)
@existing_sandbox_argument
def shell_command(name: SandboxName) -> None:
    lifecycle.shell(name, _progress)


@sandbox.command("ssh-config", help="Print an SSH Host block for a Sandbox")
@existing_sandbox_argument
def ssh_config_command(name: SandboxName) -> None:
    click.echo(lifecycle.ssh_config(name, _progress), nl=False)


@sandbox.command(
    "denials",
    help="Show what a Sandbox's policy denied, from the gateway's last 2,000 log lines",
)
@existing_sandbox_argument
@click.option("--follow", is_flag=True, help="Keep showing denials as they happen")
def denials_command(name: SandboxName, follow: bool) -> None:
    for line in lifecycle.denials(name, follow=follow, progress=_progress):
        click.echo(line)


@sandbox.command(
    "destroy",
    help="Fetch all Clone branches, delete the Sandbox and VM, then remove clean"
    " managed Worktrees. Keep Host branches and Binds.",
)
@existing_sandbox_argument
@click.option(
    "--discard",
    is_flag=True,
    help="Skip fetching and discard unfinished work, including changes in managed"
    " Host Worktrees. Never delete branches or Binds.",
)
def destroy_command(name: SandboxName, discard: bool) -> None:
    lifecycle.destroy(name, discard=discard, progress=_progress)


@sandbox.group(
    "endpoints",
    help="Endpoints every Sandbox may read, beyond its policy. The gateway keeps them,"
    " so a recreated gateway loses them: add lasting ones to policy.yaml.",
)
def endpoints_group() -> None:
    pass


endpoints_argument = click.argument(
    "endpoints", nargs=-1, required=True, metavar="HOST[:PORT]...", callback=_endpoints
)


@endpoints_group.command(
    "allow", help="Allow read-only access for every Sandbox; the port defaults to 443"
)
@endpoints_argument
def allow_endpoints_command(endpoints: tuple[AllowedEndpoint, ...]) -> None:
    lifecycle.allow_endpoints(endpoints, _progress)


@endpoints_group.command("remove", help="Stop allowing access for every Sandbox")
@endpoints_argument
def remove_endpoints_command(endpoints: tuple[AllowedEndpoint, ...]) -> None:
    lifecycle.remove_endpoints(endpoints, _progress)


@endpoints_group.command("list", help="Print the allowed endpoints, one per line")
def list_endpoints_command() -> None:
    for endpoint in lifecycle.list_allowed_endpoints(_progress):
        click.echo(endpoint)
