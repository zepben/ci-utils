"""Command-line entry points for development Environments."""

import json
from pathlib import Path

import click

from zep_dev.development_environments import discovery, images, secrets, terraform
from zep_dev.development_environments.chart_sources import (
    ChartResolver,
    build_distribution,
)
from zep_dev.development_environments.documents import load_distribution
from zep_dev.development_environments.lifecycle import (
    create_environment,
    destroy_environment,
    environment_kubeconfig,
    list_environments,
    require_environment,
)
from zep_dev.development_environments.target import (
    environment_name,
    environments_directory,
    state_home,
)
from zep_dev.infrastructure.completion import matching_directories


def _complete_environment_name(
    ctx: click.Context, param: click.Parameter, incomplete: str
) -> list[str]:
    try:
        directory = environments_directory(state_home())
    except (RuntimeError, ValueError):
        return []
    return matching_directories(directory, incomplete, environment_name)


environment_argument = click.argument("name", shell_complete=_complete_environment_name)
environment_option = click.option(
    "--environment", "name", required=True, shell_complete=_complete_environment_name
)


@click.group(help="Create and manage named development Environments")
def environment() -> None:
    pass


@environment.command("create")
@click.option(
    "--template",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
)
@click.option(
    "--allow-reuse",
    is_flag=True,
    help="Reuse an existing Environment on a best-effort basis",
)
@click.option(
    "--image-archive",
    envvar="ZEPDEV_IMAGE_ARCHIVE",
    type=click.Path(dir_okay=False, path_type=Path),
)
def create(template: Path, allow_reuse: bool, image_archive: Path | None) -> None:
    if image_archive is not None:
        click.echo(f"Using image archive: {image_archive}")
    target = create_environment(
        template, allow_reuse=allow_reuse, image_archive=image_archive
    )
    click.echo(f"Environment {target.name} ready", err=True)


@environment.command("list")
def list_environments_command() -> None:
    for name in list_environments():
        click.echo(name)


@environment.command("destroy")
@environment_argument
def destroy(name: str) -> None:
    destroy_environment(name)


@environment.command("kubeconfig")
@environment_argument
def kubeconfig(name: str) -> None:
    click.echo(str(environment_kubeconfig(name)))


@environment.command("describe")
@environment_argument
def describe(name: str) -> None:
    description = discovery.describe_environment(require_environment(name))
    click.echo(json.dumps(description, indent=2))


@click.group(help="Resolve and build Distribution application charts")
def distribution() -> None:
    pass


@distribution.command("build")
@click.option(
    "--distribution",
    "path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
)
def build(path: Path) -> None:
    build_distribution(
        load_distribution(path), ChartResolver(progress=click.echo), click.echo
    )
    click.echo("Distribution charts ready")


@click.group("images", help="List and archive images for named Environments")
def images_group() -> None:
    pass


@images_group.command("list")
@environment_option
@click.option(
    "--include", "includes", multiple=True, help="Image reference glob; repeatable"
)
def list_images(name: str, includes: tuple[str, ...]) -> None:
    for ref in images.list_images(require_environment(name), includes):
        click.echo(ref)


@images_group.command("dump")
@environment_option
@click.option(
    "--output", required=True, type=click.Path(dir_okay=False, path_type=Path)
)
@click.option(
    "--include", "includes", multiple=True, help="Image reference glob; repeatable"
)
def dump_images(name: str, output: Path, includes: tuple[str, ...]) -> None:
    images.dump_images(require_environment(name), output, includes)


@images_group.command("load")
@environment_option
@click.option(
    "--archive", required=True, type=click.Path(dir_okay=False, path_type=Path)
)
def load_images(name: str, archive: Path) -> None:
    images.load_images(require_environment(name), [archive])


@click.group("secrets", help="Manage Kubernetes Secrets in a named Environment")
def secrets_group() -> None:
    pass


@secrets_group.command("create")
@environment_option
@click.option("--namespace", required=True)
@click.option(
    "--ci-secrets-file", type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
def create_secrets(name: str, namespace: str, ci_secrets_file: Path | None) -> None:
    target = require_environment(name)
    if ci_secrets_file is not None:
        secrets.create_additional_secrets(target, namespace, ci_secrets_file)
    secrets.create_image_pull_secret(target, namespace)


@click.group(
    "terraform", help="Manage standalone Terraform resources in a named Environment"
)
def terraform_group() -> None:
    pass


@terraform_group.command("apply")
@environment_option
@click.option("--root", required=True, type=click.Path(path_type=Path))
@click.option("--namespace", required=True)
def terraform_apply(name: str, root: Path, namespace: str) -> None:
    terraform.apply_terraform(require_environment(name), root, namespace)


@terraform_group.command("destroy")
@environment_option
@click.option("--root", required=True, type=click.Path(path_type=Path))
@click.option("--namespace", required=True)
def terraform_destroy(name: str, root: Path, namespace: str) -> None:
    terraform.destroy_terraform(require_environment(name), root, namespace)
