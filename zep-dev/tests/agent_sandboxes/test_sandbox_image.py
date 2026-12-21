import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.support.execution import FakeExecuteFactory
from tests.support.openshell import IMAGE
from zep_dev.agent_sandboxes import sandbox_image
from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import (
    AGENT_BIN,
    REPOSITORIES_DIR,
    RUNTIME_DIR,
    SANDBOX_ENVIRONMENT,
    SANDBOX_HOME,
    SANDBOX_IMAGE_CONTRACT,
    SANDBOX_IMAGE_LABEL,
    SANDBOX_UID,
    SandboxSpec,
    sandbox_name,
)
from zep_dev.errors import ZepDevError

IMAGE_SOURCE = Path(__file__).parents[3] / "sandbox-image"
HEX = IMAGE.id.removeprefix("sha256:")


def containerfile() -> str:
    return (IMAGE_SOURCE / "Containerfile").read_text()


def test_missing_sandbox_image_is_refused(fake_execute: FakeExecuteFactory) -> None:
    fake_execute(sandbox_image).on("podman", "image", "inspect", returncode=1)
    with pytest.raises(ZepDevError, match="Sandbox image localhost/x not found"):
        sandbox_image.resolve("localhost/x")


@pytest.mark.parametrize(
    ("label", "found"), [("<no value>", "missing"), ("2", "'2'")], ids=["none", "other"]
)
def test_image_without_this_zep_devs_contract_is_refused(
    fake_execute: FakeExecuteFactory, label: str, found: str
) -> None:
    fake_execute(sandbox_image).on(
        "podman", "image", "inspect", stdout=f"{HEX} {label}\n"
    )
    with pytest.raises(
        ZepDevError, match=f"is {found}, and zep-dev needs '{SANDBOX_IMAGE_CONTRACT}'"
    ):
        sandbox_image.resolve("localhost/dev-env:latest")


def test_sandbox_image_is_pinned_to_the_image_its_ref_names_now(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(sandbox_image).on(
        "podman", "image", "inspect", stdout=f"{HEX} {SANDBOX_IMAGE_CONTRACT}\n"
    )
    assert sandbox_image.resolve(IMAGE.ref) == IMAGE


def test_sandbox_image_source_carries_this_zep_devs_contract() -> None:
    assert f"LABEL {SANDBOX_IMAGE_LABEL}={SANDBOX_IMAGE_CONTRACT}\n" in containerfile()


def test_sandbox_image_source_has_the_sandbox_user_home_and_runtime_directory() -> None:
    source = containerfile()
    assert f"useradd -u {SANDBOX_UID} -m -s /bin/bash dev" in source
    assert f"USER {SANDBOX_UID}\n" in source
    assert f"WORKDIR {SANDBOX_HOME}\n" in source
    assert f"mkdir -p {RUNTIME_DIR} " in source
    assert source.index(f"USER {SANDBOX_UID}\n") < source.index(
        f"RUN mkdir {REPOSITORIES_DIR}\n"
    )


def test_gateway_maps_every_developer_to_the_sandbox_user() -> None:
    assert (
        f'userns = "keep-id:uid={SANDBOX_UID},gid={SANDBOX_UID}"\n'
        in resource("gateway.toml").read_text()
    )


def test_vm_scripts_read_only_variables_zep_dev_or_the_sandbox_image_sets() -> None:
    spec = SandboxSpec(name=sandbox_name("hcs"), image=IMAGE)
    image_env = set(re.findall(r"\b(ZEP_DEV_[A-Z_]+)=", containerfile()))
    read = set(
        re.findall(
            r"\bZEP_DEV_[A-Z_]+",
            resource("vm-keeper").read_text()
            + (IMAGE_SOURCE / "qemu-system-x86_64").read_text(),
        )
    )
    assert read <= spec.create_environment().keys() | image_env


def test_github_credential_helper_sends_the_providers_placeholder(
    tmp_path: Path,
) -> None:
    def fill(host: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "credential", "fill"],
            input=f"protocol=https\nhost={host}\n\n",
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(tmp_path),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0",
                "GITHUB_TOKEN": "openshell:resolve:env:placeholder",
            }
            | {k: v for k, v in SANDBOX_ENVIRONMENT.items() if k.startswith("GIT_")},
            capture_output=True,
            text=True,
            check=False,
        )

    github = fill("github.com")
    assert github.returncode == 0, github.stderr
    assert "username=x-access-token\n" in github.stdout
    assert "password=openshell:resolve:env:placeholder\n" in github.stdout
    assert fill("gitlab.com").returncode != 0


def test_the_agent_directory_is_on_path_after_the_system_tools() -> None:
    path = next(
        line for line in containerfile().splitlines() if line.startswith("ENV PATH=")
    )
    assert path.index("/usr/bin") < path.index(str(AGENT_BIN))
