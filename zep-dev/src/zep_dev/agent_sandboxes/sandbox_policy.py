"""The Sandbox policy, applied to every Sandbox when it is created."""

import yaml

from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import RUNTIME_DIR, VM_MEMORY_DIR, SandboxSpec


def render(spec: SandboxSpec) -> str:
    """The packaged policy, with the runtime directory, the VM memory directory and each Checkout
    made writable, and the Checkouts' root made listable.

    They are added here, not written in policy.yaml, so spec.py and the spec stay their only source.

    The VM needs its runtime directory for podman machine's sockets and the VM memory
    directory for guest RAM (K2). A Checkout is mounted at its host path, outside the
    Sandbox's HOME, and Landlock allows writes only under the paths listed here and the workdir.
    It allows listing a directory only under the paths listed, so the Checkouts' root is added
    for a shell to show where the Checkouts are; a sole Checkout is its own root.
    """
    policy = yaml.safe_load(resource("policy.yaml").read_text())
    policy["filesystem_policy"]["read_write"] += [
        str(RUNTIME_DIR),
        str(VM_MEMORY_DIR),
        *(str(checkout) for checkout in spec.checkouts),
    ]
    if spec.checkouts_root not in spec.checkouts:
        policy["filesystem_policy"]["read_only"].append(str(spec.checkouts_root))
    return yaml.safe_dump(policy, sort_keys=False)
