import json
import subprocess
from datetime import UTC
from pathlib import Path

import pytest
from pydantic import SecretStr

from tests.support.clock import FakeClock
from tests.support.execution import FakeExecuteFactory, option_value
from tests.support.openshell import IMAGE
from zep_dev.agent_sandboxes import openshell
from zep_dev.agent_sandboxes.openshell import (
    BindMount,
    Gateway,
    TmpfsMount,
    create_arguments,
    driver_config,
)
from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import (
    SandboxSpec,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    VmStatus,
    sandbox_name,
)
from zep_dev.errors import ZepDevError

GATEWAY = Gateway(name="zep-dev", bin_dir=Path("/opt/openshell/bin"))
SPEC = SandboxSpec(
    name=sandbox_name("hcs"),
    checkouts=(Path("/home/u/git/a"), Path("/home/u/git/b")),
    vm_memory=VmMemory(gib=4),
    image=IMAGE,
)


def create(providers: tuple[str, ...] = ("zep-dev-github-1234abcd",)) -> list[str]:
    return create_arguments(
        GATEWAY,
        SPEC,
        policy=Path("/tmp/policy.yaml"),
        providers=providers,
        cpus=12,
    )


def test_driver_config_mounts_each_checkout_with_git_read_only() -> None:
    binds = [m for m in driver_config(SPEC).podman.mounts if isinstance(m, BindMount)]
    assert [(m.target, m.read_only) for m in binds] == [
        ("/home/u/git/a", False),
        ("/home/u/git/a/.git", True),
        ("/home/u/git/b", False),
        ("/home/u/git/b/.git", True),
    ]
    assert all(m.source == m.target for m in binds)


def test_checkouts_are_shared_so_sandboxes_on_one_checkout_coexist() -> None:
    mounts = driver_config(SPEC).model_dump()["podman"]["mounts"]
    binds = [m for m in mounts if m["type"] == "bind"]
    assert binds
    assert all(m["selinux_label"] == "shared" for m in binds)


def test_driver_config_backs_vm_memory_with_a_tmpfs_that_survives_restarts() -> None:
    [tmpfs] = [
        m for m in driver_config(SPEC).podman.mounts if isinstance(m, TmpfsMount)
    ]
    assert tmpfs.target == "/var/lib/zep-dev/vm-memory"
    assert tmpfs.size_bytes == 6 * 1024**3
    assert tmpfs.mode == 0o1777


def test_create_requests_gpu_with_the_kvm_cdi_device() -> None:
    arguments = create()
    config = json.loads(option_value(arguments, "--driver-config-json"))
    assert "--gpu" in arguments
    assert config["podman"]["cdi_devices"] == ["zepben.com/kvm=kvm"]


def test_create_runs_the_vm_keeper_as_main_process_from_its_text() -> None:
    assert create()[-5:] == [
        "--",
        "sh",
        "-c",
        resource("vm-keeper").read_text(),
        "vm-keeper",
    ]


def test_create_runs_the_sandbox_image_the_spec_pinned() -> None:
    assert option_value(create(), "--from") == SPEC.image.id


def test_create_sets_the_spec_and_the_fixed_settings_in_the_environment() -> None:
    arguments = create()
    environment = [arguments[i + 1] for i, a in enumerate(arguments) if a == "--env"]
    assert environment == [f"{k}={v}" for k, v in SPEC.create_environment().items()]


def test_create_attaches_only_the_given_providers() -> None:
    arguments = create(("zep-dev-github-1234abcd", "litellm"))
    attached = [arguments[i + 1] for i, a in enumerate(arguments) if a == "--provider"]
    assert "--no-auto-providers" in arguments
    assert attached == ["zep-dev-github-1234abcd", "litellm"]


def test_create_sizes_the_sandbox_for_the_vm_and_all_host_cpus() -> None:
    arguments = create()
    assert option_value(arguments, "--memory") == "8Gi"
    assert option_value(arguments, "--cpu") == "12"


def test_every_openshell_command_names_the_zep_dev_gateway() -> None:
    assert create()[:3] == ["/opt/openshell/bin/openshell", "-g", "zep-dev"]


def test_credentials_reach_openshell_only_through_child_environment(
    fake_execute: FakeExecuteFactory,
) -> None:
    calls = fake_execute(openshell).on(*GATEWAY.command("provider", "create"))

    openshell.create_provider(
        GATEWAY,
        "zep-dev-nexus-1234abcd",
        {"NEXUS_USERNAME": SecretStr("will"), "NEXUS_PASSWORD": SecretStr("secret")},
    )

    [create_call] = calls.calls
    assert "will" not in " ".join(create_call.args)
    assert "secret" not in " ".join(create_call.args)
    environment = create_call.kwargs["env"]
    assert isinstance(environment, dict)
    assert environment["NEXUS_USERNAME"] == "will"
    assert environment["NEXUS_PASSWORD"] == "secret"
    assert create_call.args[-4:] == (
        "--credential",
        "NEXUS_USERNAME",
        "--credential",
        "NEXUS_PASSWORD",
    )
    assert option_value(create_call.args, "--type") == "zep-dev-nexus-1234abcd"


def test_openshell_json_is_read_into_models_ignoring_unknown_fields(
    fake_execute: FakeExecuteFactory,
) -> None:
    sandboxes = {"sandboxes": [{"name": "hcs", "phase": "Ready", "id": "x"}]}
    providers = {"providers": [{"name": "litellm", "type": "litellm", "id": "y"}]}
    (
        fake_execute(openshell)
        .on(
            *GATEWAY.command("sandbox", "list", "-o", "json"),
            stdout=json.dumps(sandboxes),
        )
        .on(
            *GATEWAY.command("provider", "list", "-o", "json"),
            stdout=json.dumps(providers),
        )
        .on(*GATEWAY.command("status", "-o", "json"), stdout='{"version": "0.1.12"}')
    )

    assert openshell.find_sandbox(GATEWAY, sandbox_name("hcs")) == (
        openshell.OpenShellSandbox(name="hcs", phase="Ready")
    )
    assert openshell.find_sandbox(GATEWAY, sandbox_name("ewb")) is None
    assert openshell.provider_names(GATEWAY) == ["litellm"]
    assert openshell.status(GATEWAY).version == "0.1.12"


@pytest.mark.parametrize(("returncode", "exists"), [(0, True), (1, False)])
def test_profile_exists_when_openshell_can_describe_it(
    fake_execute: FakeExecuteFactory, returncode: int, exists: bool
) -> None:
    fake_execute(openshell).on(
        *GATEWAY.command("provider", "profile", "describe"), returncode=returncode
    )
    assert openshell.profile_exists(GATEWAY, "zep-dev-github-1234abcd") is exists


def test_openshell_tools_are_pinned_to_one_release() -> None:
    assert {tool.version for tool in openshell.OPENSHELL_TOOLS} == {"0.1.12"}
    assert all(
        "/v0.1.12/" in tool.url.format(version=tool.version)
        for tool in openshell.OPENSHELL_TOOLS
    )


@pytest.mark.parametrize(
    ("returncode", "stdout", "status"),
    [
        (0, "ready\n", VmReady()),
        (0, "failed: podman machine init\n", VmFailed("podman machine init")),
        (1, "", VmStarting()),
    ],
    ids=["ready", "failed", "timed-out"],
)
def test_wait_for_vm_reads_the_vm_keepers_status_in_one_exec(
    fake_execute: FakeExecuteFactory, returncode: int, stdout: str, status: VmStatus
) -> None:
    calls = fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "exec"), stdout=stdout, returncode=returncode
    )

    assert openshell.wait_for_vm(GATEWAY, SPEC.name) == status
    [call] = calls.calls
    assert option_value(call.args, "--timeout") == "600"
    assert call.args[-2:] == (
        "/home/dev/.local/state/zep-dev/vm.status",
        "/home/dev/.local/state/zep-dev/vm.log",
    )


def run_wait_for_vm(
    fake_execute: FakeExecuteFactory, status: Path, log: Path
) -> subprocess.CompletedProcess[str]:
    calls = fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "exec"), stdout="ready\n"
    )
    openshell.wait_for_vm(GATEWAY, SPEC.name)
    script, zero, _, _ = calls.calls[0].args[-4:]
    return subprocess.run(
        ["sh", "-c", script, zero, str(status), str(log)],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )


def test_waiting_for_the_vm_shows_only_the_vm_keepers_steps(
    fake_execute: FakeExecuteFactory, tmp_path: Path
) -> None:
    status, log = tmp_path / "vm.status", tmp_path / "vm.log"
    status.write_text("ready\n")
    log.write_text(
        "2026-12-16T02:44:43+00:00 vm-keeper starting the VM\n"
        "Machine init complete\n"
        "2026-12-16T02:46:00+00:00 vm-keeper ready\n"
    )

    result = run_wait_for_vm(fake_execute, status, log)

    assert result.stderr == "    02:44:43 starting the VM\n    02:46:00 ready\n"
    assert result.stdout == "ready\n"


def test_waiting_for_the_vm_before_its_log_exists_shows_nothing(
    fake_execute: FakeExecuteFactory, tmp_path: Path
) -> None:
    status = tmp_path / "vm.status"
    status.write_text("ready\n")

    result = run_wait_for_vm(fake_execute, status, tmp_path / "vm.log")

    assert result.stderr == ""
    assert result.stdout == "ready\n"


def test_sandbox_in_error_is_not_waited_for(
    fake_execute: FakeExecuteFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandboxes = {"sandboxes": [{"name": "hcs", "phase": "Error"}]}
    fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "list"), stdout=json.dumps(sandboxes)
    )
    monkeypatch.setattr(openshell, "time", FakeClock())

    with pytest.raises(ZepDevError, match="Sandbox hcs is Error, not Ready"):
        openshell.wait_until_ready(GATEWAY, SPEC.name)


@pytest.mark.parametrize(
    ("cwd", "start"),
    [("a", "a"), ("a/src", "a/src"), ("ab", "git"), ("tmp", "git")],
    ids=["checkout", "inside-checkout", "name-prefix-only", "elsewhere"],
)
def test_shell_starts_in_the_current_checkout_otherwise_in_the_checkouts_root(
    tmp_path: Path, cwd: str, start: str
) -> None:
    root = tmp_path / "sandbox"
    for directory in ("a/src", "ab", "tmp", "home", "git"):
        (root / directory).mkdir(parents=True)
    arguments = openshell.shell_arguments(GATEWAY, SPEC.name, root / cwd)
    script, zero, directory = arguments[-3:]
    result = subprocess.run(
        ["sh", "-c", script.replace("exec /bin/bash -l", "pwd"), zero, directory],
        env={
            "HOME": str(root / "home"),
            "ZEP_DEV_CHECKOUTS": f"{root}/a:/x",
            "ZEP_DEV_CHECKOUTS_ROOT": str(root / "git"),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--tty" in arguments
    assert result.stdout.strip() == str(root / start)


def test_shell_in_a_sandbox_without_a_checkouts_root_starts_in_home(
    tmp_path: Path,
) -> None:
    home = tmp_path / "sandbox-home"
    home.mkdir()
    arguments = openshell.shell_arguments(GATEWAY, SPEC.name, tmp_path / "elsewhere")
    script, zero, directory = arguments[-3:]
    result = subprocess.run(
        ["sh", "-c", script.replace("exec /bin/bash -l", "pwd"), zero, directory],
        env={"HOME": str(home), "ZEP_DEV_CHECKOUTS": "/x"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == str(home)


def test_report_reads_the_sandbox_environment_vm_status_and_kind_nodes(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "exec"),
        stdout=(
            "env ZEP_DEV_CHECKOUTS=/home/u/git/a\n"
            "env ZEP_DEV_VM_MEMORY_MIB=4096\n"
            "vm failed: starting Kind nodes\n"
            "node zep-dev-hcs-control-plane Exited (0)\n"
        ),
    )

    assert openshell.report(GATEWAY, SPEC.name) == openshell.SandboxReport(
        environment={
            "ZEP_DEV_CHECKOUTS": "/home/u/git/a",
            "ZEP_DEV_VM_MEMORY_MIB": "4096",
        },
        vm=VmFailed("starting Kind nodes"),
        kind_nodes=["zep-dev-hcs-control-plane Exited (0)"],
    )


# Lines from `openshell logs hcs` after `curl https://google.com` and `curl https://pypi.org`.
SUPERVISOR_LOG = [
    "[1797469815.487] [sandbox] [OCSF ] [ocsf] SSH:OPEN [INFO] ALLOWED",
    "[1797469823.282] [sandbox] [OCSF ] [ocsf] NET:REFUSE [MED] DENIED google.com [reason:policy_dns_ineligible]",
    "[1797469823.285] [sandbox] [WARN ] [openshell_supervisor_network::proxy] Denied staged transparent connection destination=198.18.0.19:443 reason=endpoint google.com:443 is not allowed by any policy",
    "[1797469823.285] [sandbox] [OCSF ] [ocsf] NET:OPEN [MED] DENIED /usr/bin/curl(1784) -> google.com:443 [policy:- engine:opa] [reason:transparent_tcp_policy_denied]",
    "[1797469823.330] [sandbox] [OCSF ] [ocsf] NET:OPEN [INFO] ALLOWED /usr/bin/curl(1789) -> pypi.org:443 [policy:packages_and_tools engine:opa]",
    "[1797469824.000] [sandbox] [OCSF ] [ocsf] EVENT [INFO] a message that mentions DENIED",
    "Warning: not a log line",
]


def test_denials_are_the_events_the_policy_denied_after_when_the_log_starts() -> None:
    assert list(openshell.denial_lines(SUPERVISOR_LOG, UTC)) == [
        "Denials since 2026-12-17 01:10:15 (the gateway keeps the last 2,000 log lines)",
        "01:10:23  NET:REFUSE [MED] DENIED google.com [reason:policy_dns_ineligible]",
        "01:10:23  NET:OPEN [MED] DENIED /usr/bin/curl(1784) -> google.com:443"
        " [policy:- engine:opa] [reason:transparent_tcp_policy_denied]",
    ]


def test_a_sandbox_without_log_lines_is_said_to_have_none() -> None:
    assert list(openshell.denial_lines([], UTC)) == [
        "The gateway has no log lines for this Sandbox"
    ]


@pytest.mark.parametrize("follow", [False, True], ids=["snapshot", "follow"])
def test_denials_read_the_gateways_whole_buffer_and_follow_only_when_asked(
    follow: bool,
) -> None:
    arguments = openshell.log_arguments(GATEWAY, SPEC.name, follow=follow)

    assert arguments[3:] == ["logs", "hcs", "--source", "sandbox", "-n", "2000"] + (
        ["--tail"] if follow else []
    )
