import click

from zep_dev.commands.tools.commands import install, path


@click.group("tools", help="Manage k8s tooling")
def tools() -> None:
    pass


tools.add_command(install)
tools.add_command(path)
