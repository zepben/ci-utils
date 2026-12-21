import json
import subprocess
from datetime import UTC
from pathlib import Path, PurePosixPath
from uuid import uuid4

import pytest
from pydantic import SecretStr

from tests.support.clock import FakeClock
from tests.support.execution import FakeExecuteFactory, option_value
from tests.support.openshell import IMAGE
from zep_dev.agent_sandboxes import openshell
from zep_dev.agent_sandboxes.openshell import (
    Gateway,
    create_arguments,
    driver_config,
)
from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import (
    Bind,
    Mount,
    SandboxPath,
    SandboxSpec,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    VmStartupStatus,
    Worktree,
    sandbox_name,
)
from zep_dev.errors import ZepDevError

GATEWAY = Gateway(name="zep-dev", bin_dir=Path("/opt/openshell/bin"))
SPEC = SandboxSpec(name=sandbox_name("hcs"), vm_memory=VmMemory(gib=4), image=IMAGE)


def create(providers: tuple[str, ...] = ("zep-dev-github-1234abcd",)) -> list[str]:
    return create_arguments(
        GATEWAY,
        SPEC,
        policy=Path("/tmp/policy.yaml"),
        providers=providers,
        cpus=12,
    )


def test_driver_config_backs_vm_memory_with_a_tmpfs_that_survives_restarts() -> None:
    [tmpfs] = driver_config(SPEC).podman.mounts
    assert isinstance(tmpfs, openshell.TmpfsMount)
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


def test_every_openshell_command_names_the_zep_dev_gateway_and_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENSHELL_WORKSPACE", "other")
    assert create()[:5] == [
        "/opt/openshell/bin/openshell",
        "-g",
        "zep-dev",
        "--workspace",
        "default",
    ]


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


def test_profile_ids_come_from_the_visible_catalogue(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(openshell).on(
        *GATEWAY.command("provider", "profile", "list"),
        stdout='[{"id":"github","scope":"global"},{"id":"nexus"}]',
    )
    assert openshell.profile_ids(GATEWAY) == {"github", "nexus"}


def test_a_failed_profile_lookup_is_not_an_empty_catalogue(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(openshell).on(
        *GATEWAY.command("provider", "profile", "list"), returncode=1
    )
    with pytest.raises(ZepDevError, match=r"OpenShell failed \(exit 1\)"):
        openshell.profile_ids(GATEWAY)


def test_failed_create_reports_only_openshells_diagnostic_but_keeps_the_command_for_verbose_mode(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "create"),
        returncode=1,
        stderr="Sandbox hcs already exists.\n",
    )
    with pytest.raises(ZepDevError) as failure:
        openshell.create_sandbox(
            GATEWAY, SPEC, policy=Path("policy.yaml"), providers=[], cpus=2
        )

    assert str(failure.value) == "Sandbox hcs already exists."
    cause = failure.value.__cause__
    assert isinstance(cause, subprocess.CalledProcessError)
    assert resource("vm-keeper").read_text() in cause.cmd


def test_openshell_tools_are_pinned_to_one_release() -> None:
    assert {tool.version for tool in openshell.OPENSHELL_TOOLS} == {"0.1.12"}
    assert all(
        "/v0.1.12/" in tool.url.format(version=tool.version)
        for tool in openshell.OPENSHELL_TOOLS
    )


@pytest.mark.parametrize(
    ("stdout", "status"),
    [
        ("ready\n", VmReady()),
        ("failed: podman machine init\n", VmFailed("podman machine init")),
        ("starting\n", VmStarting()),
    ],
    ids=["ready", "failed", "timed-out"],
)
def test_wait_for_vm_startup_reads_the_vm_keepers_status_in_one_exec(
    fake_execute: FakeExecuteFactory, stdout: str, status: VmStartupStatus
) -> None:
    calls = fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "exec"), stdout=stdout
    )

    assert openshell.wait_for_vm_startup(GATEWAY, SPEC.name) == status
    [call] = calls.calls
    assert int(option_value(call.args, "--timeout")) > openshell.VM_TIMEOUT_SECONDS
    assert call.args[-3:] == (
        "/home/dev/.local/state/zep-dev/vm.status",
        "/home/dev/.local/state/zep-dev/vm.log",
        "600",
    )


def run_wait_for_vm_startup(
    fake_execute: FakeExecuteFactory, status: Path, log: Path
) -> subprocess.CompletedProcess[str]:
    calls = fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "exec"), stdout="ready\n"
    )
    openshell.wait_for_vm_startup(GATEWAY, SPEC.name)
    script, zero, _, _, _ = calls.calls[0].args[-5:]
    return subprocess.run(
        ["sh", "-c", script, zero, str(status), str(log), "0"],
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

    result = run_wait_for_vm_startup(fake_execute, status, log)

    assert result.stderr == "    02:44:43 starting the VM\n    02:46:00 ready\n"
    assert result.stdout == "ready\n"


def test_waiting_for_the_vm_before_its_log_exists_shows_nothing(
    fake_execute: FakeExecuteFactory, tmp_path: Path
) -> None:
    status = tmp_path / "vm.status"
    status.write_text("ready\n")

    result = run_wait_for_vm_startup(fake_execute, status, tmp_path / "vm.log")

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


@pytest.mark.parametrize("exists", [True, False], ids=["present", "missing"])
def test_shell_starts_in_the_requested_directory_or_home_if_missing(
    tmp_path: Path, exists: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    directory = tmp_path / "with space"
    if exists:
        directory.mkdir()
    arguments = openshell.shell_arguments(
        GATEWAY, SPEC.name, SandboxPath(PurePosixPath(directory))
    )
    script, zero, given = arguments[-3:]
    result = subprocess.run(
        ["sh", "-c", script.replace("exec /bin/bash -l", "pwd"), zero, given],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--tty" in arguments
    assert result.stdout.strip() == str(directory if exists else tmp_path)
    if exists:
        assert result.stderr == ""
    else:
        assert f"{directory} is missing; starting in HOME" in result.stderr


def test_report_reads_the_sandbox_environment_vm_startup_status_and_kind_nodes(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "exec"),
        stdout=(
            "env ZEP_DEV_IMAGE=localhost/zep-dev-sandbox:1\n"
            "env ZEP_DEV_VM_MEMORY_MIB=4096\n"
            "vm failed: starting Kind nodes\n"
            "node zep-dev-hcs-control-plane Exited (0)\n"
        ),
    )

    assert openshell.report(GATEWAY, SPEC.name) == openshell.SandboxReport(
        environment={
            "ZEP_DEV_IMAGE": "localhost/zep-dev-sandbox:1",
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

    assert arguments == GATEWAY.command(
        "logs",
        "hcs",
        "--source",
        "sandbox",
        "-n",
        "2000",
        *(["--tail"] if follow else []),
    )


def test_vm_wait_reports_the_deadline_without_an_exec_failure(
    fake_execute: FakeExecuteFactory, tmp_path: Path
) -> None:
    result = run_wait_for_vm_startup(
        fake_execute, tmp_path / "status", tmp_path / "log"
    )
    assert result.stdout == "starting\n"


def test_vm_wait_does_not_report_an_exec_failure_as_a_timeout(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(openshell).on(*GATEWAY.command("sandbox", "exec"), returncode=1)
    with pytest.raises(ZepDevError, match="OpenShell failed"):
        openshell.wait_for_vm_startup(GATEWAY, SPEC.name)


def test_report_marks_nodes_unknown_when_podman_fails(
    fake_execute: FakeExecuteFactory, tmp_path: Path
) -> None:
    result = subprocess.run(
        [
            "sh",
            "-c",
            "podman() { return 125; }\n" + openshell._REPORT,
            "sh",
            str(tmp_path / "status"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "exec"), stdout=result.stdout
    )
    assert openshell.report(GATEWAY, SPEC.name).kind_nodes is None


def test_each_bind_mounts_the_whole_working_tree_writable_at_its_host_path() -> None:
    binds = (Bind(Path("/one/a")), Bind(Path("/two with spaces/b")))
    args = create_arguments(
        GATEWAY, SPEC, binds=binds, policy=Path("policy.yaml"), providers=(), cpus=2
    )
    config = json.loads(option_value(args, "--driver-config-json"))
    assert args[-2:] == ["/one/a/.", "/two with spaces/b/."]
    assert "ZEP_DEV_HOST_PATH_DIRS=/one/a:/two with spaces/b" in args
    memory, *mounts = config["podman"]["mounts"]
    assert memory["type"] == "tmpfs"
    assert mounts == [
        {
            "type": "bind",
            "source": str(bind.source),
            "target": str(bind.source),
            "read_only": False,
            "selinux_label": "shared",
        }
        for bind in binds
    ]


def test_each_mount_is_mounted_read_only_after_the_binds() -> None:
    mount = Mount(
        Path("/host/home/scripts"), SandboxPath(PurePosixPath("/home/dev/scripts"))
    )
    args = create_arguments(
        GATEWAY,
        SPEC,
        binds=(Bind(Path("/host/hcs")),),
        mounts=(mount,),
        policy=Path("policy.yaml"),
        providers=(),
        cpus=2,
    )
    config = json.loads(option_value(args, "--driver-config-json"))
    _, _, mounted = config["podman"]["mounts"]
    assert mounted == {
        "type": "bind",
        "source": "/host/home/scripts",
        "target": "/home/dev/scripts",
        "read_only": True,
        "selinux_label": "shared",
    }
    assert args[-1] == "/host/hcs/."


def test_running_gateway_without_bind_support_explains_how_to_reload_it(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "create"),
        returncode=1,
        stderr="podman bind mounts require enable_bind_mounts = true in [openshell.drivers.podman]",
    )
    with pytest.raises(ZepDevError, match="gateway when idle"):
        openshell.create_sandbox(
            GATEWAY,
            SPEC,
            binds=[Bind(Path("/host/hcs"))],
            policy=Path("policy.yaml"),
            providers=(),
            cpus=2,
        )


def test_worktree_mounts_only_its_files_and_absolute_git_directory() -> None:
    tree = Worktree(
        common_dir=Path("/home/user/my repos/app/.git"),
        sandbox=SPEC.name,
        ownership_id=uuid4(),
    )
    args = create_arguments(
        GATEWAY,
        SPEC,
        worktrees=[tree],
        policy=Path("policy.yaml"),
        providers=(),
        cpus=2,
    )
    config = json.loads(option_value(args, "--driver-config-json"))
    _, metadata, files = config["podman"]["mounts"]
    assert files["source"] == f"/home/user/my repos/worktrees/{SPEC.name}/app"
    assert files["target"] == "/home/dev/git/app"
    assert metadata["source"] == metadata["target"] == str(tree.common_dir)
    assert not files["read_only"] and not metadata["read_only"]
    assert f"ZEP_DEV_HOST_PATH_DIRS={tree.common_dir}" in args
    assert args[-1] == "/home/dev/git/app/."


def test_sandbox_discovery_checks_later_pages_before_worktree_cleanup(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(openshell).on(
        *GATEWAY.command("sandbox", "list", "-o", "json"),
        stdout=json.dumps({"sandboxes": [], "next_page_token": "next"}),
    ).on(
        *GATEWAY.command("sandbox", "list", "--page-token", "next", "-o", "json"),
        stdout=json.dumps({"sandboxes": [{"name": "hcs", "phase": "Ready"}]}),
    )
    assert openshell.find_sandbox(GATEWAY, SPEC.name) == openshell.OpenShellSandbox(
        name="hcs", phase="Ready"
    )


def test_only_the_agent_snapshot_directory_is_mounted_read_only_outside_home() -> None:
    args = create_arguments(
        GATEWAY,
        SPEC,
        policy=Path("policy.yaml"),
        agent_directory=Path("/state/hcs/agents"),
        providers=(),
        cpus=2,
    )
    config = json.loads(option_value(args, "--driver-config-json"))
    _, mounted = config["podman"]["mounts"]
    assert mounted == {
        "type": "bind",
        "source": "/state/hcs/agents",
        "target": "/opt/agents/bin",
        "read_only": True,
        "selinux_label": "shared",
    }


def test_an_exported_profile_gives_its_version_and_endpoints(
    fake_execute: FakeExecuteFactory,
) -> None:
    exported = {
        "id": "zep-dev-allowed-endpoints",
        "resource_version": 4,
        "display_name": "Allowed endpoints",
        "endpoints": [{"host": "foo.example", "port": 443, "protocol": "rest"}],
    }
    calls = fake_execute(openshell).on(
        *GATEWAY.command("provider", "profile", "export"), stdout=json.dumps(exported)
    )

    profile = openshell.export_profile(GATEWAY, "zep-dev-allowed-endpoints")

    assert profile.resource_version == 4
    assert [(e.host, e.port) for e in profile.endpoints] == [("foo.example", 443)]
    [call] = calls.calls
    assert call.args[-4:] == ("zep-dev-allowed-endpoints", "--global", "-o", "json")


def test_profile_changes_target_the_platform_scoped_profile(
    fake_execute: FakeExecuteFactory,
) -> None:
    written: list[str] = []
    calls = (
        fake_execute(openshell)
        .on(
            *GATEWAY.command("provider", "profile", "update"),
            hook=lambda args, kwargs: written.append(
                Path(option_value(args, "-f")).read_text()
            ),
        )
        .on(*GATEWAY.command("provider", "profile", "delete"))
    )

    openshell.update_profile(GATEWAY, "p", '{"id": "p"}')
    openshell.delete_profile(GATEWAY, "p")

    update, delete = (call.args[len(GATEWAY.command()) :] for call in calls.calls)
    assert update[:5] + update[6:] == (
        "provider",
        "profile",
        "update",
        "p",
        "-f",
        "--global",
    )
    assert written[0] == '{"id": "p"}'
    assert delete == ("provider", "profile", "delete", "p", "--global")
