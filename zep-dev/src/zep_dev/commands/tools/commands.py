import logging
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from importlib.resources import as_file, files

import click

from zep_dev.infrastructure.execution import execute
from zep_dev.infrastructure.tool_installation import install_tools
from zep_dev.infrastructure.tools import (
    TOOLS,
    get_bin_dir,
    get_hash_dir,
    get_tools_dir,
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


def install_python_requirements() -> None:
    LOG.info("Installing python requirements")
    resource = files("zep_dev.resources").joinpath("python-requirements.txt")
    with as_file(resource) as requirements:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "-r", str(requirements), "-qq"],
        )


def install_binary_tools() -> None:
    bin_dir = get_bin_dir()
    LOG.info(f"Installing tools to: {bin_dir}")
    install_tools(TOOLS, bin_dir, get_hash_dir(), click_progress)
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
    install_python_requirements()


@click.command("uninstall")
@click.option("--no-prompt", is_flag=True, help="Do the thing without asking")
def uninstall(no_prompt: bool) -> None:
    tools_dir = get_tools_dir()
    if no_prompt or click.confirm(
        f"Are you sure you want to nuke: {tools_dir}?", abort=True
    ):
        with suppress(FileNotFoundError):
            shutil.rmtree(tools_dir)
            LOG.info(f"Removed {tools_dir}")
