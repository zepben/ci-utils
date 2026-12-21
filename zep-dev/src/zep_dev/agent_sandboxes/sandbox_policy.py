"""The Sandbox policy, applied to every Sandbox when it is created."""

from collections.abc import Sequence

import yaml

from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import (
    RUNTIME_DIR,
    VM_MEMORY_DIR,
    Bind,
    Worktree,
    host_path_directories,
)

# Settings of every endpoint in policy.yaml and of every allowed endpoint. Inspected, so a CDN address
# reaches only its own host; read-only, so nothing can be pushed or uploaded with an account of the
# Agent's own.
READ_ONLY = {"protocol": "rest", "access": "read-only", "enforcement": "enforce"}


def render(binds: Sequence[Bind] = (), worktrees: Sequence[Worktree] = ()) -> str:
    """The packaged policy, with the runtime directory and the VM memory directory made writable.

    They are added here, not written in policy.yaml, so spec.py stays their only source.

    The VM needs its runtime directory for podman machine's sockets and the VM memory
    directory for guest RAM (K2). Landlock allows writes only under the paths listed here and
    the workdir, HOME, which holds the Sandbox repositories. Binds and Worktree common
    directories are mounted at their Host paths, outside HOME, so they are listed too.
    """
    policy = yaml.safe_load(resource("policy.yaml").read_text())
    policy["filesystem_policy"]["read_write"] += [str(RUNTIME_DIR), str(VM_MEMORY_DIR)]
    policy["filesystem_policy"]["read_write"].extend(
        str(path) for path in host_path_directories(binds, worktrees)
    )
    return yaml.safe_dump(policy, sort_keys=False)
