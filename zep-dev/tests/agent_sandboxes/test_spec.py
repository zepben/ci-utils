from pathlib import Path, PurePosixPath

import pytest
from pydantic import ValidationError

from tests.support.openshell import IMAGE
from zep_dev.agent_sandboxes.spec import (
    SANDBOX_ENVIRONMENT,
    AllowedEndpoint,
    Mount,
    SandboxImage,
    SandboxPath,
    SandboxSpec,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    VmStartupStatus,
    agent_name,
    allowed_endpoint,
    check_mount_targets,
    parse_mount,
    sandbox_host_paths,
    sandbox_name,
    sandboxes_config_path,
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


def test_sandbox_environment_gives_testcontainers_the_vm_socket_to_mount() -> None:
    assert SANDBOX_ENVIRONMENT["DOCKER_HOST"] == SANDBOX_ENVIRONMENT["CONTAINER_HOST"]
    assert SANDBOX_ENVIRONMENT["TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE"] == (
        "/run/user/1000/podman/podman.sock"
    )
    assert SANDBOX_ENVIRONMENT["TESTCONTAINERS_RYUK_PRIVILEGED"] == "true"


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


def test_sandboxes_yaml_lies_under_xdg_config_home() -> None:
    assert sandboxes_config_path({"HOME": "/h", "XDG_CONFIG_HOME": "/c"}) == Path(
        "/c/zep-dev/sandboxes.yaml"
    )
    assert sandboxes_config_path({"HOME": "/h"}) == Path(
        "/h/.config/zep-dev/sandboxes.yaml"
    )


def test_a_relative_xdg_config_home_is_refused() -> None:
    with pytest.raises(ValueError, match="XDG_CONFIG_HOME must be an absolute path"):
        sandboxes_config_path({"HOME": "/h", "XDG_CONFIG_HOME": "config"})


HOST_HOME = Path("/home/will")


def parsed(entry: str, cwd: Path | None = HOST_HOME / "work/hcs") -> Mount:
    return parse_mount(entry, HOST_HOME, cwd)


def at(path: str) -> SandboxPath:
    return SandboxPath(PurePosixPath(path))


def test_a_mount_without_a_sandbox_path_keeps_its_path_relative_to_home() -> None:
    assert parsed("~/scripts") == Mount(HOST_HOME / "scripts", at("/home/dev/scripts"))


@pytest.mark.parametrize(
    "inner", ["~/.bashrc.d/will.sh", "/home/dev/.bashrc.d/will.sh"]
)
def test_tilde_in_a_sandbox_path_is_the_sandboxs_home(inner: str) -> None:
    mount = parsed(f"~/scripts/bashrc:{inner}")
    assert mount == Mount(
        HOST_HOME / "scripts/bashrc", at("/home/dev/.bashrc.d/will.sh")
    )


def test_a_relative_host_path_is_relative_to_the_current_directory() -> None:
    assert parsed("../notes") == Mount(
        HOST_HOME / "work/notes", at("/home/dev/work/notes")
    )


def test_a_relative_host_path_is_refused_without_a_current_directory() -> None:
    with pytest.raises(ValueError, match="must be absolute or start with ~/"):
        parsed("notes", cwd=None)


def test_a_mount_outside_the_host_home_needs_a_sandbox_path() -> None:
    with pytest.raises(ValueError, match="give its Sandbox path"):
        parsed("/etc/hosts")
    assert parsed("/etc/hosts:~/hosts").target == at("/home/dev/hosts")


@pytest.mark.parametrize("inner", ["notes", "~", "/etc/x", "~/../x", "/home/devx/a"])
def test_a_sandbox_path_must_be_inside_the_sandboxs_home(inner: str) -> None:
    with pytest.raises(ValueError, match="Sandbox path"):
        parsed(f"~/x:{inner}")


def test_a_mount_takes_no_options() -> None:
    with pytest.raises(ValueError, match="always read-only"):
        parsed("~/x:~/x:rw")


def test_a_host_path_must_be_absolute() -> None:
    with pytest.raises(ValueError, match="must be absolute"):
        Mount(Path("scripts"), at("/home/dev/scripts"))


@pytest.mark.parametrize(
    "inner",
    [
        "~/git",
        "~/git/hcs",
        "~/.local",
        "~/.local/state/zep-dev/vm.log",
        "~/.config",
        "~/.config/containers/registries.conf",
        "~/.m2",
        "~/.m2/settings.xml",
        "~/.npmrc",
    ],
)
def test_a_mount_must_not_overlap_what_zep_dev_writes(inner: str) -> None:
    with pytest.raises(ValueError, match="which zep-dev writes"):
        parsed(f"~/x:{inner}")


@pytest.mark.parametrize(
    "inner", ["~/.m2/repository", "~/.config/gh", "~/.local/bin", "~/.npmrc.d"]
)
def test_a_mount_beside_what_zep_dev_writes_is_allowed(inner: str) -> None:
    parsed(f"~/x:{inner}")


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("~/scripts", "~/a:~/scripts"),
        ("~/scripts", "~/a:~/scripts/x"),
        ("~/scripts/x", "~/scripts"),
    ],
)
def test_mounts_must_not_overlap_each_other(first: str, second: str) -> None:
    with pytest.raises(ValueError, match="overlap"):
        check_mount_targets([parsed(first), parsed(second)])


def test_mounts_side_by_side_are_allowed() -> None:
    check_mount_targets(
        [parsed("~/scripts"), parsed("~/scripts/bashrc:~/.bashrc.d/w.sh")]
    )


@pytest.mark.parametrize(
    "name", ["", ".", "..", "../claude", "/tmp/claude", "a/b", "--help", "a b"]
)
def test_an_agent_name_must_be_one_executable_filename(name: str) -> None:
    with pytest.raises(ValueError, match="Agent name"):
        agent_name(name)


@pytest.mark.parametrize(
    ("value", "endpoint"),
    [
        ("foo.example", AllowedEndpoint("foo.example", 443)),
        ("foo.example:8443", AllowedEndpoint("foo.example", 8443)),
        ("*.foo.example", AllowedEndpoint("*.foo.example", 443)),
    ],
)
def test_an_allowed_endpoint_defaults_to_port_443(
    value: str, endpoint: AllowedEndpoint
) -> None:
    assert allowed_endpoint(value) == endpoint


def test_an_allowed_endpoint_is_written_host_colon_port() -> None:
    assert str(AllowedEndpoint("foo.example", 443)) == "foo.example:443"


@pytest.mark.parametrize(
    "value", ["", ":443", "foo.example:", "foo:abc", "foo:0", "foo:65536"]
)
def test_an_allowed_endpoint_needs_a_host_and_a_valid_port(value: str) -> None:
    with pytest.raises(ValueError, match="must be HOST or HOST:PORT"):
        allowed_endpoint(value)
