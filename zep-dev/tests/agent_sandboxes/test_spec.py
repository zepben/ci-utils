from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.support.openshell import IMAGE
from zep_dev.agent_sandboxes.spec import (
    SANDBOX_ENVIRONMENT,
    SandboxImage,
    SandboxSpec,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    VmStartupStatus,
    sandbox_host_paths,
    sandbox_name,
    vm_startup_status,
)


@pytest.mark.parametrize("name", ["a", "hcs", "1abc", "hcs-2", "a" * 19])
def test_sandbox_name_accepts_openshell_names(name: str) -> None:
    assert sandbox_name(name) == name


@pytest.mark.parametrize(
    "name", ["", "a" * 20, "HCS", "a_b", "a.b", "-a", "a-", "a--b", "-g"]
)
def test_sandbox_name_refuses_what_openshell_refuses(name: str) -> None:
    with pytest.raises(ValueError, match="must be 1 to 19 lowercase letters"):
        sandbox_name(name)


def test_sandbox_spec_validates_its_name() -> None:
    with pytest.raises(ValidationError, match="must be 1 to 19 lowercase letters"):
        SandboxSpec(name="Bad_Name", image=IMAGE)  # type: ignore[arg-type]


def test_vm_memory_sizes_derive_from_the_vm_memory() -> None:
    memory = VmMemory(gib=8)
    assert memory.mib == 8192
    assert memory.tmpfs_bytes == 10 * 1024**3
    assert memory.sandbox_limit == "16Gi"


def test_vm_memory_parses_whole_gib() -> None:
    assert VmMemory.parse("12Gi") == VmMemory(gib=12)


@pytest.mark.parametrize("text", ["8", "8G", "8GiB", "0Gi", "08Gi", "1.5Gi", "8Mi"])
def test_vm_memory_refuses_anything_but_whole_gib(text: str) -> None:
    with pytest.raises(ValueError, match="must be whole GiB, such as 8Gi"):
        VmMemory.parse(text)


def test_sandbox_spec_defaults_to_an_8gib_vm() -> None:
    spec = SandboxSpec(name=sandbox_name("hcs"), image=IMAGE)
    assert spec.vm_memory == VmMemory(gib=8)


def test_sandbox_image_is_pinned_by_its_id() -> None:
    with pytest.raises(ValidationError, match="should match pattern"):
        SandboxImage(
            ref="localhost/zep-dev-sandbox:1", id="localhost/zep-dev-sandbox:1"
        )


def test_sandbox_spec_is_recorded_in_the_environment() -> None:
    spec = SandboxSpec(name=sandbox_name("hcs"), vm_memory=VmMemory(gib=4), image=IMAGE)
    assert spec.environment() == {
        "ZEP_DEV_VM_MEMORY_MIB": "4096",
        "ZEP_DEV_IMAGE": IMAGE.ref,
        "ZEP_DEV_IMAGE_ID": IMAGE.id,
    }


def test_sandbox_environment_points_podman_at_the_vm_of_the_sandbox_user() -> None:
    assert SANDBOX_ENVIRONMENT["CONTAINER_HOST"] == (
        "unix:///run/user/1000/podman/vm-api.sock"
    )
    assert SANDBOX_ENVIRONMENT["ZEP_DEV_STATE_DIR"] == "/home/dev/.local/state/zep-dev"
    assert SANDBOX_ENVIRONMENT["ZEP_DEV_VM_MEMORY_DIR"] == "/var/lib/zep-dev/vm-memory"


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("starting\n", VmStarting()),
        ("ready\n", VmReady()),
        ("failed: podman machine init\n", VmFailed("podman machine init")),
    ],
)
def test_vm_startup_status_parses_the_vm_keepers_status_file(
    text: str, status: VmStartupStatus
) -> None:
    assert vm_startup_status(text) == status


def test_unexpected_vm_startup_status_is_a_bug_not_a_user_error() -> None:
    with pytest.raises(RuntimeError, match="unexpected VM keeper status 'stopped'"):
        vm_startup_status("stopped")


def test_sandbox_spec_is_read_back_from_its_environment() -> None:
    spec = SandboxSpec(name=sandbox_name("hcs"), vm_memory=VmMemory(gib=4), image=IMAGE)
    assert SandboxSpec.from_environment(spec.name, spec.environment()) == spec


def test_environment_without_a_sandbox_spec_is_a_bug() -> None:
    with pytest.raises(RuntimeError, match="no 'ZEP_DEV_VM_MEMORY_MIB'"):
        SandboxSpec.from_environment(sandbox_name("hcs"), {})


def test_a_sandboxs_operational_directory_lies_under_xdg_state_home() -> None:
    paths = sandbox_host_paths(
        {"HOME": "/home/u", "XDG_STATE_HOME": "/state"}, sandbox_name("hcs")
    )
    assert paths.directory == Path("/state/zep-dev/sandboxes/hcs")
    assert paths.zep_dev_state == Path("/state/zep-dev")
    assert paths.ssh_config == Path("/state/zep-dev/sandboxes/hcs/ssh_config")
    assert paths.repositories == Path("/state/zep-dev/sandboxes/hcs/repositories")


def test_a_sandboxs_operational_directory_defaults_under_home() -> None:
    paths = sandbox_host_paths({"HOME": "/home/u"}, sandbox_name("hcs"))
    assert paths.directory == Path("/home/u/.local/state/zep-dev/sandboxes/hcs")


def test_a_relative_xdg_state_home_is_refused() -> None:
    with pytest.raises(ValueError, match="XDG_STATE_HOME must be an absolute path"):
        sandbox_host_paths(
            {"HOME": "/home/u", "XDG_STATE_HOME": "state"}, sandbox_name("hcs")
        )
