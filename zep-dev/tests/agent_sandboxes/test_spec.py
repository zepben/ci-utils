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
    VmStatus,
    sandbox_name,
    vm_status,
)

HCS = Path("/home/u/git/hcs")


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
        SandboxSpec(name="Bad_Name", checkouts=(HCS,), image=IMAGE)  # type: ignore[arg-type]


def test_sandbox_spec_needs_a_checkout() -> None:
    with pytest.raises(ValidationError, match="at least 1 item"):
        SandboxSpec(name=sandbox_name("hcs"), checkouts=(), image=IMAGE)


def test_checkout_must_be_absolute() -> None:
    with pytest.raises(ValidationError, match="must be an absolute path"):
        SandboxSpec(name=sandbox_name("hcs"), checkouts=(Path("git/hcs"),), image=IMAGE)


def test_checkout_must_not_contain_the_list_separator() -> None:
    with pytest.raises(ValidationError, match="must not contain ':'"):
        SandboxSpec(
            name=sandbox_name("hcs"), checkouts=(Path("/home/u/a:b"),), image=IMAGE
        )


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
    spec = SandboxSpec(name=sandbox_name("hcs"), checkouts=(HCS,), image=IMAGE)
    assert spec.vm_memory == VmMemory(gib=8)


def test_sandbox_image_is_pinned_by_its_id() -> None:
    with pytest.raises(ValidationError, match="should match pattern"):
        SandboxImage(
            ref="localhost/zep-dev-sandbox:1", id="localhost/zep-dev-sandbox:1"
        )


def test_sandbox_spec_is_recorded_in_the_environment() -> None:
    spec = SandboxSpec(
        name=sandbox_name("hcs"),
        checkouts=(HCS, Path("/home/u/git/ewb")),
        vm_memory=VmMemory(gib=4),
        image=IMAGE,
    )
    assert spec.environment() == {
        "ZEP_DEV_CHECKOUTS": "/home/u/git/hcs:/home/u/git/ewb",
        "ZEP_DEV_VM_MEMORY_MIB": "4096",
        "ZEP_DEV_IMAGE": "localhost/zep-dev-sandbox:1",
        "ZEP_DEV_IMAGE_ID": IMAGE.id,
    }


def test_sandbox_environment_points_podman_at_the_vm_of_the_sandbox_user() -> None:
    assert SANDBOX_ENVIRONMENT["CONTAINER_HOST"] == (
        "unix:///run/user/1000/podman/vm-api.sock"
    )
    assert SANDBOX_ENVIRONMENT["ZEP_DEV_STATE_DIR"] == "/home/dev/.local/state/zep-dev"
    assert SANDBOX_ENVIRONMENT["ZEP_DEV_VM_MEMORY_DIR"] == "/var/lib/zep-dev/vm-memory"


def test_create_environment_adds_the_checkouts_root_and_the_fixed_settings() -> None:
    spec = SandboxSpec(name=sandbox_name("hcs"), checkouts=(HCS,), image=IMAGE)
    assert spec.create_environment() == (
        spec.environment() | {"ZEP_DEV_CHECKOUTS_ROOT": str(HCS)} | SANDBOX_ENVIRONMENT
    )


def _checkouts_root(*checkouts: str) -> Path:
    spec = SandboxSpec(
        name=sandbox_name("hcs"), checkouts=tuple(map(Path, checkouts)), image=IMAGE
    )
    return spec.checkouts_root


def test_checkouts_root_is_the_checkout_when_there_is_one() -> None:
    assert _checkouts_root("/home/u/git/hcs") == HCS


@pytest.mark.parametrize(
    ("checkouts", "root"),
    [
        (("/home/u/git/hcs", "/home/u/git/ewb"), "/home/u/git"),
        (("/home/u/git/hcs", "/home/u/work/ewb"), "/home/u"),
        (("/home/u/git/a", "/home/u/git/ab"), "/home/u/git"),
        (("/home/u/git", "/home/u/git/hcs"), "/home/u/git"),
    ],
    ids=["siblings", "cousins", "name-prefix-only", "nested"],
)
def test_checkouts_root_is_the_deepest_directory_holding_every_checkout(
    checkouts: tuple[str, ...], root: str
) -> None:
    assert _checkouts_root(*checkouts) == Path(root)


def test_checkouts_root_is_never_the_filesystem_root() -> None:
    assert _checkouts_root("/home/u/git/hcs", "/srv/ewb") == HCS


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("starting\n", VmStarting()),
        ("ready\n", VmReady()),
        ("failed: podman machine init\n", VmFailed("podman machine init")),
    ],
)
def test_vm_status_parses_the_vm_keepers_status_file(
    text: str, status: VmStatus
) -> None:
    assert vm_status(text) == status


def test_unexpected_vm_status_is_a_bug_not_a_user_error() -> None:
    with pytest.raises(RuntimeError, match="unexpected VM keeper status 'stopped'"):
        vm_status("stopped")


def test_sandbox_spec_is_read_back_from_its_environment() -> None:
    spec = SandboxSpec(
        name=sandbox_name("hcs"),
        checkouts=(HCS, Path("/home/u/git/ewb")),
        vm_memory=VmMemory(gib=4),
        image=IMAGE,
    )
    assert SandboxSpec.from_environment(spec.name, spec.environment()) == spec


def test_environment_without_a_sandbox_spec_is_a_bug() -> None:
    with pytest.raises(RuntimeError, match="no 'ZEP_DEV_CHECKOUTS'"):
        SandboxSpec.from_environment(sandbox_name("hcs"), {})
