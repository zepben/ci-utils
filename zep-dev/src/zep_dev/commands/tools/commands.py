import logging
import platform
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import click

from zep_dev.infrastructure.execution import execute
from zep_dev.infrastructure.tool_installation import install_tools
from zep_dev.infrastructure.tools import (
    TOOLS,
    get_bin_dir,
    get_record_dir,
)

LOG = logging.getLogger(__name__)


@contextmanager
def click_progress(label: str, length: int | None) -> Iterator[Callable[[int], object]]:
    with click.progressbar(  # type: ignore[var-annotated]
        length=length, label=label, show_eta=length is not None
    ) as bar:
        yield bar.update


def install_helm_unit_tests() -> None:
    plugins = execute("helm", "plugin", "list", capture_stdout=True)
    LOG.info("Installing helm unit test")
    for line in plugins.stdout.splitlines():
        if line.startswith("unittest"):
            LOG.info("helm unittest already installed, skipping ")
            return
    execute(
        "helm",
        "plugin",
        "install",
        "https://github.com/helm-unittest/helm-unittest",
        "--verify=false",
    )


def install_binary_tools() -> None:
    bin_dir = get_bin_dir()
    LOG.info(f"Installing tools to: {bin_dir}")
    install_tools(TOOLS, bin_dir, get_record_dir(), click_progress)
    LOG.info(f"Installed {len(TOOLS)} tool(s) to {bin_dir.resolve()}")
    LOG.info(f"export PATH={bin_dir.resolve()}:$PATH")


@click.command("path")
def path() -> None:
    click.echo(str(get_bin_dir().resolve()))


@click.command("install")
def install() -> None:
    system = platform.system()
    if system != "Linux":
        raise click.ClickException(
            f"{system} is not a supported OS. Please contact #techops for assistance"
        )

    install_binary_tools()
    install_helm_unit_tests()
