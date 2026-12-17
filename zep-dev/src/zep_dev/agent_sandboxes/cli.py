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


@click.group(help="Create and manage Sandboxes in which Agents work")
def sandbox() -> None:
    pass


@sandbox.command("create", help="Create a Sandbox for one or more Checkouts")
@name_argument
@click.option(
    "--checkout",
    "checkout_paths",
    multiple=True,
    type=click.Path(path_type=Path),
    help="A Git working tree, at a path the host's Podman sees too; repeatable."
    " Default: the one containing the current directory",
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
    checkout_paths: tuple[Path, ...],
    vm_memory: VmMemory,
    image: str,
    github_token_file: Path | None,
    nexus_credentials_file: Path | None,
) -> None:
    lifecycle.create(
        name,
        checkout_paths,
        vm_memory=vm_memory,
        image=image,
        credential_files={GITHUB: github_token_file, NEXUS: nexus_credentials_file},
        progress=lambda message: click.echo(message, err=True),
    )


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
    help="Open a login shell in a Sandbox, in the current Checkout or where the Checkouts are",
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


@sandbox.command("destroy", help="Delete a Sandbox, its VM and everything in it")
@name_argument
def destroy_command(name: SandboxName) -> None:
    lifecycle.destroy(name)
