"""Files packaged with this context: the VM keeper, the Sandbox policy and OpenShell's configuration."""

from importlib.resources import files
from importlib.resources.abc import Traversable


def resource(name: str) -> Traversable:
    return files("zep_dev.resources").joinpath("agent_sandboxes", name)
