"""The VM keeper, run under sh with stub podman, keytool and sleep executables."""

import base64
import json
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.openshell import IMAGE
from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import (
    JAVA_TRUST_OPTIONS,
    SANDBOX_HOME,
    TRUST_DIR,
    Mount,
    SandboxPath,
    SandboxSpec,
    sandbox_name,
)

# Set by the Sandbox image's ENV, not by zep-dev.
VM_DISK = "/usr/share/zep-dev/podman-machine.x86_64.qemu.qcow2.zst"
# What OpenShell's GitHub and Nexus providers put in the Sandbox's environment.
PLACEHOLDERS = {
    "GITHUB_TOKEN": "openshell:resolve:env:GITHUB_TOKEN",
    "NEXUS_USERNAME": "openshell:resolve:env:NEXUS_USERNAME",
    "NEXUS_PASSWORD": "openshell:resolve:env:NEXUS_PASSWORD",
}

# The first line of `systemd-analyze time` in the guest.
BOOT_TIME = "Startup finished in 1.604s (kernel) + 8.648s (initrd) + 4.027s (userspace) = 14.279s"

PODMAN = """#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$1 $2" in
  "machine inspect") [ -n "$STUB_MACHINE_EXISTS" ] ;;
  "machine init") [ -z "${SSL_CERT_FILE+set}" ] || echo "init saw SSL_CERT_FILE" >> "$STUB_LOG"; exit "$STUB_INIT_STATUS" ;;
  "machine start") if [ -f "$ZEP_DEV_TRUST_DIR/ca-bundle.pem" ]; then echo "trust present" >> "$STUB_LOG"; fi; exit "$STUB_START_STATUS" ;;
  "machine ssh") case "$*" in
    *"stat --"*) [ -z "$STUB_SSH_FAILS" ] || exit 255 ;;
    *containers.conf.d*) cat > "$STUB_VM_CONF" ;;
    *systemd-analyze*) [ -z "$STUB_SSH_FAILS" ] || exit 255; echo "$BOOT_TIME"; echo "multi-user.target reached" ;;
  esac ;;
  "ps -aq") [ -z "$STUB_PS_FAILS" ] || exit 125; [ -z "$STUB_KIND_NODES" ] || printf '%s\\n' $STUB_KIND_NODES ;;
esac
"""
# Appends the certificate it imports, so a test can see which CA the store holds.
KEYTOOL = """#!/bin/sh
[ -z "$STUB_KEYTOOL_FAILS" ] || exit 1
while [ $# -gt 0 ]; do case $1 in -destkeystore|-keystore) store=$2 ;; -file) file=$2 ;; esac; shift; done
cat "${file:-/dev/null}" >> "$store"
"""
# idle() waits on `sleep 3600`; stopping the VM keeper there, as `sandbox stop` does,
# ends each run and exercises the TERM handler.
SLEEP = """#!/bin/sh
[ "$1" != 3600 ] || kill -TERM "$PPID"
"""


@dataclass(frozen=True)
class VmKeeperRun:
    podman_calls: list[str]
    status: str
    log: str
    home: Path
    trust: Path
    vm_conf: str


type RunVmKeeper = Callable[..., VmKeeperRun]


@pytest.fixture
def run_vm_keeper(tmp_path: Path) -> RunVmKeeper:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, script in (("podman", PODMAN), ("keytool", KEYTOOL), ("sleep", SLEEP)):
        (bin_dir / name).write_text(script)
        (bin_dir / name).chmod(0o755)
    keeper = tmp_path / "vm-keeper"
    keeper.write_bytes(resource("vm-keeper").read_bytes())
    state = tmp_path / "state"
    calls = tmp_path / "podman.log"
    vm_conf = tmp_path / "vm-containers.conf"
    home = tmp_path / "home"
    trust = home / ".config/containers/zep-dev"
    proxy_ca = tmp_path / "proxy-ca"
    proxy_ca.mkdir()
    spec = SandboxSpec(name=sandbox_name("hcs"), image=IMAGE)

    def run(
        *,
        machine_exists: bool,
        binds: tuple[str, ...] = (),
        host_path_dirs: tuple[str, ...] = (),
        kind_nodes: tuple[str, ...] = (),
        init_status: int = 0,
        start_status: int = 0,
        ca: str = "CA-1",
        keytool_fails: bool = False,
        ssh_fails: bool = False,
        ps_fails: bool = False,
        placeholders: dict[str, str] = PLACEHOLDERS,
    ) -> VmKeeperRun:
        calls.unlink(missing_ok=True)
        vm_conf.unlink(missing_ok=True)
        # As OpenShell writes them: read-only, a new CA at every start.
        for name, text in (("ca.crt", ca), ("ca-bundle.crt", f"SYSTEM\n{ca}")):
            (proxy_ca / name).unlink(missing_ok=True)
            (proxy_ca / name).write_text(text)
            (proxy_ca / name).chmod(0o444)
        environment = (
            spec.create_environment()
            | placeholders
            | {
                "ZEP_DEV_VM_DISK": VM_DISK,
                "ZEP_DEV_HOST_PATH_DIRS": ":".join(host_path_dirs),
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "HOME": str(home),
                "XDG_RUNTIME_DIR": str(tmp_path / "run"),
                "ZEP_DEV_STATE_DIR": str(state),
                "ZEP_DEV_PROXY_CA_DIR": str(proxy_ca),
                # As OpenShell sets it in every Sandbox.
                "SSL_CERT_FILE": str(proxy_ca / "ca-bundle.crt"),
                "ZEP_DEV_TRUST_DIR": str(trust),
                "STUB_LOG": str(calls),
                "STUB_VM_CONF": str(vm_conf),
                "STUB_MACHINE_EXISTS": "1" if machine_exists else "",
                "STUB_INIT_STATUS": str(init_status),
                "STUB_START_STATUS": str(start_status),
                "STUB_PS_FAILS": "1" if ps_fails else "",
                "STUB_KIND_NODES": " ".join(kind_nodes),
                "STUB_KEYTOOL_FAILS": "1" if keytool_fails else "",
                "STUB_SSH_FAILS": "1" if ssh_fails else "",
                "BOOT_TIME": BOOT_TIME,
            }
        )
        subprocess.run(
            ["sh", str(keeper), *binds], env=environment, check=True, timeout=30
        )
        return VmKeeperRun(
            podman_calls=calls.read_text().splitlines() if calls.exists() else [],
            status=(state / "vm.status").read_text().strip(),
            log=(state / "vm.log").read_text(),
            home=home,
            trust=trust,
            vm_conf=vm_conf.read_text() if vm_conf.exists() else "",
        )

    return run


def test_vm_keeper_initialises_the_vm_once_and_starts_kind_nodes_afterwards(
    run_vm_keeper: RunVmKeeper,
) -> None:
    first = run_vm_keeper(machine_exists=False)
    later = run_vm_keeper(machine_exists=True, kind_nodes=("zep-dev-hcs-node",))

    assert any(call.startswith("machine init vm ") for call in first.podman_calls)
    assert not any(call.startswith("machine init") for call in later.podman_calls)
    assert "start zep-dev-hcs-node" in later.podman_calls
    assert first.status == later.status == "ready"


def test_vm_is_initialised_from_the_baked_disk_and_shares_the_repositories_and_the_registry_credentials(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=False)
    [init] = [call for call in run.podman_calls if call.startswith("machine init")]
    git, containers = run.home / "git", run.home / ".config/containers"
    assert f" --image {VM_DISK} " in init
    assert init.endswith(f" --volume {git}:{git} --volume {containers}:{containers}")
    assert git.is_dir()


def test_vm_is_initialised_without_the_sandbox_ca_bundle(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=False)

    assert any(call.startswith("machine init vm ") for call in run.podman_calls)
    assert "init saw SSL_CERT_FILE" not in run.podman_calls


def test_trust_directory_is_shared_into_the_vm() -> None:
    assert TRUST_DIR.is_relative_to("/home/dev/.config/containers")


def test_vm_keeper_bounds_guest_writeback_on_every_start(
    run_vm_keeper: RunVmKeeper,
) -> None:
    assert (
        "machine ssh vm sudo sysctl -q -w"
        " vm.dirty_expire_centisecs=100 vm.dirty_writeback_centisecs=100"
        in run_vm_keeper(machine_exists=True).podman_calls
    )


def test_vm_keeper_logs_the_guest_boot_time_before_ready(
    run_vm_keeper: RunVmKeeper,
) -> None:
    log = run_vm_keeper(machine_exists=True).log

    boot_time = log.index(
        "vm-keeper guest booted in 1.604s (kernel) + 8.648s (initrd)"
        " + 4.027s (userspace) = 14.279s\n"
    )
    assert boot_time < log.index("vm-keeper ready")
    assert "multi-user.target" not in log


def test_vm_keeper_is_ready_when_the_guest_boot_time_is_unavailable(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True, ssh_fails=True)

    assert "vm-keeper guest boot time unavailable" in run.log
    assert run.status == "ready"


def test_vm_keeper_syncs_the_guest_when_the_sandbox_stops(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True)
    assert run.podman_calls[-1] == "machine ssh vm sync"
    assert "guest synced" in run.log


def test_vm_keeper_logs_the_failed_start_exit_code_before_retrying_once(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True, start_status=125)

    assert "podman machine start failed (exit 125)" in run.log
    assert run.podman_calls.count("machine start vm") == 2
    assert run.status == "failed: podman machine start"


def test_vm_keeper_reports_failure_and_stays_up(run_vm_keeper: RunVmKeeper) -> None:
    run = run_vm_keeper(machine_exists=False, init_status=1)

    assert run.status == "failed: podman machine init"
    assert not any(call.startswith("machine start") for call in run.podman_calls)
    assert "TERM received" in run.log


def test_vm_keeper_copies_the_proxy_ca_of_each_start_before_the_vm_starts(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run_vm_keeper(machine_exists=False, ca="CA-1")
    run = run_vm_keeper(machine_exists=True, ca="CA-2")

    assert (run.trust / "ca-bundle.pem").read_text() == "SYSTEM\nCA-2"
    assert (run.trust / "ca.crt").read_text() == "CA-2"
    assert (run.trust / "truststore.p12").read_text() == "CA-2"
    assert "trust present" in run.podman_calls


def test_vm_keeper_and_sandbox_give_the_jvm_the_same_trust_store(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True)
    java_trust = JAVA_TRUST_OPTIONS.replace(str(TRUST_DIR), str(run.trust))

    assert f'"JAVA_TOOL_OPTIONS={java_trust}"' in run.vm_conf
    assert (
        run.trust / "mavenrc"
    ).read_text() == f'MAVEN_OPTS="$MAVEN_OPTS {java_trust}"\n'


def test_credential_files_hold_only_placeholders(run_vm_keeper: RunVmKeeper) -> None:
    run = run_vm_keeper(machine_exists=True)

    def basic(value: str) -> str:
        return base64.b64decode(value).decode()

    auth = json.loads((run.home / ".config/containers/auth.json").read_text())
    assert basic(auth["auths"]["ghcr.io"]["auth"]) == (
        f"x-access-token:{PLACEHOLDERS['GITHUB_TOKEN']}"
    )
    npmrc = dict(
        line.split("=", 1) for line in (run.home / ".npmrc").read_text().splitlines()
    )
    assert basic(npmrc["//nexus.z.zepben.cloud/repository/zepben-npm/:_auth"]) == (
        f"{PLACEHOLDERS['NEXUS_USERNAME']}:{PLACEHOLDERS['NEXUS_PASSWORD']}"
    )
    assert npmrc["cafile"] == f"{run.trust}/ca-bundle.pem"
    settings = ET.parse(run.home / ".m2/settings.xml").getroot()
    assert (
        settings.findtext("servers/server/password") == PLACEHOLDERS["NEXUS_PASSWORD"]
    )


def test_maven_settings_name_nexus_by_url_so_parent_poms_resolve(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True)

    profile = ET.parse(run.home / ".m2/settings.xml").getroot().find("profiles/profile")
    assert profile is not None
    nexus = "https://nexus.z.zepben.cloud/repository/zepben-maven/"
    assert profile.findtext("properties/repos.url") == nexus
    assert profile.findtext("repositories/repository/url") == nexus
    assert profile.findtext("pluginRepositories/pluginRepository/url") == nexus


def test_maven_settings_send_jcenter_lookups_to_central(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True)

    settings = ET.parse(run.home / ".m2/settings.xml").getroot()
    mirror = settings.find("mirrors/mirror")
    assert mirror is not None
    assert mirror.findtext("mirrorOf") == "jcenter"
    assert mirror.findtext("url") == "https://repo.maven.apache.org/maven2/"


def test_vm_containers_get_the_vm_system_trust_before_kind_nodes_start(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True, kind_nodes=("zep-dev-hcs-node",))
    [configure] = [c for c in run.podman_calls if "containers.conf.d" in c]
    order = run.podman_calls.index

    assert (
        order("machine start vm") < order(configure) < order("start zep-dev-hcs-node")
    )
    assert (
        f"cp {run.trust}/ca.crt"
        " /etc/pki/ca-trust/source/anchors/openshell-proxy.crt && update-ca-trust"
        in configure
    )
    # Owned by the user running Podman, so a package in a container can replace its files.
    assert (
        "cp -a /etc/pki/ca-trust /etc/ssl/certs /var/lib/zep-dev/trust/"
        " && chown -R $SUDO_UID:$SUDO_GID /var/lib/zep-dev/trust" in configure
    )
    # Overlays: a build step that upgrades ca-certificates writes into a discarded layer.
    for volume in (
        f"{run.trust}:{run.trust}:ro",
        f"{run.trust}/mavenrc:/root/.mavenrc:ro",
        "/var/lib/zep-dev/trust/ca-trust:/etc/pki/ca-trust:O",
        "/var/lib/zep-dev/trust/certs:/etc/ssl/certs:O",
    ):
        assert f'"{volume}"' in run.vm_conf


def test_podman_service_restarts_with_the_drop_in_before_kind_nodes_start(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True, kind_nodes=("zep-dev-hcs-node",))
    [configure] = [c for c in run.podman_calls if "containers.conf.d" in c]
    order = run.podman_calls.index

    assert (
        order(configure)
        < order("machine ssh vm systemctl --user stop podman.service")
        < order("start zep-dev-hcs-node")
    )


def test_vm_keeper_without_a_trust_store_does_not_start_the_vm(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True, keytool_fails=True)

    assert run.status == "failed: copying the proxy CA"
    assert not any(call.startswith("machine start") for call in run.podman_calls)


def test_vm_keeper_without_provider_placeholders_does_not_start_the_vm(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True, placeholders={})

    assert run.status == "failed: writing the credential files"
    assert not any(call.startswith("machine start") for call in run.podman_calls)


def test_vm_keeper_refuses_readiness_when_kind_discovery_fails(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=True, ps_fails=True)
    assert run.status == "failed: listing Kind nodes"


@pytest.mark.parametrize("restart", [False, True])
def test_vm_keeper_enters_nested_binds_before_containers_start(
    run_vm_keeper: RunVmKeeper, restart: bool
) -> None:
    binds = ("/home/dev/git/hcs/.", "/home/dev/git/ewb/.")
    run = run_vm_keeper(machine_exists=restart, binds=binds, kind_nodes=("node",))
    assert run.status == "ready"
    assert run.podman_calls.index(
        f"machine ssh vm stat -- {' '.join(binds)}"
    ) < run.podman_calls.index("start node")


def test_an_inaccessible_bind_prevents_vm_readiness(run_vm_keeper: RunVmKeeper) -> None:
    run = run_vm_keeper(
        machine_exists=True, binds=("/home/u/git/hcs/.",), ssh_fails=True
    )
    assert run.status == "failed: accessing Binds in the VM"


def test_vm_shares_each_bind_and_worktree_common_directory_at_its_host_path(
    run_vm_keeper: RunVmKeeper,
) -> None:
    dirs = ("/home/u/my repos/one", "/home/u/my repos/two/.git")
    run = run_vm_keeper(
        machine_exists=False, host_path_dirs=dirs, binds=("/home/u/my repos/one/.",)
    )
    [init] = [c for c in run.podman_calls if c.startswith("machine init")]
    for directory in dirs:
        assert f"--volume {directory}:{directory}" in init
    assert "machine ssh vm stat -- /home/u/my repos/one/." in run.podman_calls
    assert run.status == "ready"


def test_no_mount_can_cover_what_the_vm_keeper_writes(
    run_vm_keeper: RunVmKeeper,
) -> None:
    run = run_vm_keeper(machine_exists=False)
    written = list(run.home.rglob("*"))
    assert written
    for path in written:
        target = SandboxPath(SANDBOX_HOME / path.relative_to(run.home))
        with pytest.raises(ValueError, match="which zep-dev writes"):
            Mount(Path("/host/x"), target)
