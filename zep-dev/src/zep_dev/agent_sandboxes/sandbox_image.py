"""The Sandbox image: built from ci-utils' sandbox-image/, and run by OpenShell as it is."""

from zep_dev.agent_sandboxes.spec import (
    SANDBOX_IMAGE_CONTRACT,
    SANDBOX_IMAGE_LABEL,
    SandboxImage,
)
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.execution import execute

ENGINE = "podman"


def resolve(ref: str) -> SandboxImage:
    """The image ref names now, so a Sandbox keeps it when ref later names a newer build."""
    result = execute(
        ENGINE,
        "image",
        "inspect",
        "--format",
        f'{{{{.Id}}}} {{{{index .Config.Labels "{SANDBOX_IMAGE_LABEL}"}}}}',
        ref,
        capture_stdout=True,
        capture_stderr=True,
        skip_resolve=True,
        check=False,
    )
    if result.returncode != 0:
        raise ZepDevError(
            f"Sandbox image {ref} not found in Podman; build it with ci-utils'"
            " sandbox-image/build.sh"
        )
    image_id, _, contract = result.stdout.strip().partition(" ")
    if contract != SANDBOX_IMAGE_CONTRACT:
        found = "missing" if contract in ("", "<no value>") else f"{contract!r}"
        raise ZepDevError(
            f"{ref} is not a Sandbox image for this zep-dev: its label"
            f" {SANDBOX_IMAGE_LABEL} is {found}, and zep-dev needs"
            f" {SANDBOX_IMAGE_CONTRACT!r}"
        )
    return SandboxImage(ref=ref, id=f"sha256:{image_id}")
