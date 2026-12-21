"""OpenShell's CLI and formats, at one pinned version, through zep-dev's OpenShell gateway.

OpenShell's own messages are captured, or go to stderr while its output streams: zep-dev's
stdout carries only data.
"""

import os
import re
import subprocess
import tempfile
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, SecretStr, TypeAdapter

from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import (
    AGENT_BIN,
    VM_LOG,
    VM_MEMORY_DIR,
    VM_STATUS_FILE,
    Bind,
    Mount,
    SandboxName,
    SandboxPath,
    SandboxSpec,
    VmStarting,
    VmStartupStatus,
    Worktree,
    host_path_directories,
    vm_startup_status,
)
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.execution import execute, stream
from zep_dev.infrastructure.tools import ArchiveFormat, RequiredTool

VERSION = "0.1.12"
READY_TIMEOUT_SECONDS = 120
VM_TIMEOUT_SECONDS = 600
_RELEASE = "https://github.com/ai-openshell/openshell/releases/download/v{version}/"
# The CDI device for /dev/kvm, from the host's CDI spec; OpenShell passes it only with --gpu.
KVM_CDI_DEVICE = "zepben.com/kvm=kvm"


def _tool(name: str, target: str, sha256: str) -> RequiredTool:
    return RequiredTool(
        name=name,
        version=VERSION,
        url=f"{_RELEASE}{name}-x86_64-unknown-linux-{target}.tar.gz",
        sha256=sha256,
        archive_member=name,
        archive_format=ArchiveFormat.TAR_GZ,
    )


# Installed in one directory: the OpenShell gateway starts the driver found next to it (S0.2).
OPENSHELL_TOOLS = (
    _tool(
        "openshell",
        "musl",
        "c7a405a031cd2900d04a6489980a01653b6adac003b821dba0d5cc0e46240b5d",
    ),
    _tool(
        "openshell-gateway",
        "gnu",
        "7bc66d05fce1f374f5d1b3a03b85ffb3feeb89a90c3caec60fed597b7577b6b5",
    ),
    _tool(
        "openshell-driver-podman",
        "gnu",
        "e962ca10ab26b733dbbee164295d65f454513e2b256a0695e31b01300a873766",
    ),
)


WORKSPACE = "default"


@dataclass(frozen=True)
class Gateway:
    """zep-dev's running OpenShell gateway. Returned only by openshell_gateway.ensure_running()."""

    name: str
    bin_dir: Path

    def command(self, *args: str) -> list[str]:
        # Sandbox records are keyed by name alone. OPENSHELL_WORKSPACE must not hide a
        # Sandbox whose Worktrees destroy would then remove.
        bin = str(self.bin_dir / "openshell")
        return [bin, "-g", self.name, "--workspace", WORKSPACE, *args]


class TmpfsMount(BaseModel):
    type: Literal["tmpfs"] = "tmpfs"
    target: str
    size_bytes: int
    # Without a mode the tmpfs comes back owned by root after a restart (K8).
    mode: int = 0o1777


class BindMount(BaseModel):
    type: Literal["bind"] = "bind"
    source: str
    target: str
    read_only: bool = False
    # A private SELinux relabel would lock other Sandboxes out of the same working tree.
    selinux_label: Literal["shared"] = "shared"


class PodmanDriverConfig(BaseModel):
    cdi_devices: list[str] = [KVM_CDI_DEVICE]
    mounts: list[TmpfsMount | BindMount]


class DriverConfig(BaseModel):
    podman: PodmanDriverConfig


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore")


class OpenShellSandbox(_Response):
    name: str
    phase: str


class OpenShellProvider(_Response):
    name: str
    type: str


class GatewayStatus(_Response):
    version: str


class _SandboxList(_Response):
    sandboxes: list[OpenShellSandbox]
    next_page_token: str = ""


class _ProviderList(_Response):
    providers: list[OpenShellProvider]


def driver_config(
    spec: SandboxSpec,
    binds: Sequence[Bind] = (),
    worktrees: Sequence[Worktree] = (),
    mounts: Sequence[Mount] = (),
    agent_directory: Path | None = None,
) -> DriverConfig:
    """VM memory, writable working trees and Git metadata, read-only Mounts and Agent snapshots."""
    memory = TmpfsMount(
        target=str(VM_MEMORY_DIR), size_bytes=spec.vm_memory.tmpfs_bytes
    )
    # At their own path, so absolute paths in a linked worktree's .git file and inside a Bind stay valid.
    writable = [
        BindMount(source=str(path), target=str(path))
        for path in host_path_directories(binds, worktrees)
    ]
    writable += [
        BindMount(source=str(tree.directory), target=str(tree.target))
        for tree in worktrees
    ]
    read_only = [
        BindMount(source=str(mount.source), target=str(mount.target), read_only=True)
        for mount in mounts
    ]
    # Ordinary Mounts cannot expose zep-dev state or target paths outside HOME.
    # Bind only the snapshots here, at the fixed Agent directory.
    if agent_directory is not None:
        read_only.append(
            BindMount(
                source=str(agent_directory), target=str(AGENT_BIN), read_only=True
            )
        )
    return DriverConfig(
        podman=PodmanDriverConfig(mounts=[memory, *writable, *read_only])
    )


def create_arguments(
    gateway: Gateway,
    spec: SandboxSpec,
    *,
    policy: Path,
    binds: Sequence[Bind] = (),
    worktrees: Sequence[Worktree] = (),
    mounts: Sequence[Mount] = (),
    agent_directory: Path | None = None,
    providers: Sequence[str],
    cpus: int,
) -> list[str]:
    """The VM keeper is passed as its text, so the Sandbox image holds nothing of zep-dev's."""
    return gateway.command(
        "sandbox",
        "create",
        "--name",
        spec.name,
        "--from",
        spec.image.id,
        "--policy",
        str(policy),
        "--gpu",
        "--memory",
        spec.vm_memory.sandbox_limit,
        "--cpu",
        str(cpus),
        "--no-auto-providers",
        *(argument for name in providers for argument in ("--provider", name)),
        *(
            argument
            for name, value in spec.create_environment(binds, worktrees).items()
            for argument in ("--env", f"{name}={value}")
        ),
        "--driver-config-json",
        driver_config(
            spec, binds, worktrees, mounts, agent_directory
        ).model_dump_json(),
        "--detach",
        "--",
        "sh",
        "-c",
        resource("vm-keeper").read_text(),
        "vm-keeper",
        # The trailing /. makes stat enter the virtiofs mount rather than stat its mount point.
        *(f"{bind.target}/." for bind in binds),
        *(f"{tree.target}/." for tree in worktrees),
    )


def _json(gateway: Gateway, *args: str) -> str:
    return run_quiet(*gateway.command(*args, "-o", "json"))


def status(gateway: Gateway) -> GatewayStatus:
    return GatewayStatus.model_validate_json(_json(gateway, "status"))


def list_sandboxes(gateway: Gateway) -> list[OpenShellSandbox]:
    # A false absence here would allow cleanup of a Worktree still mounted in a Sandbox.
    page = _SandboxList.model_validate_json(_json(gateway, "sandbox", "list"))
    sandboxes = page.sandboxes
    while page.next_page_token:
        page = _SandboxList.model_validate_json(
            _json(gateway, "sandbox", "list", "--page-token", page.next_page_token)
        )
        sandboxes.extend(page.sandboxes)
    return sandboxes


def find_sandbox(gateway: Gateway, name: SandboxName) -> OpenShellSandbox | None:
    return next((s for s in list_sandboxes(gateway) if s.name == name), None)


def provider_names(gateway: Gateway) -> list[str]:
    providers = _ProviderList.model_validate_json(_json(gateway, "provider", "list"))
    return [provider.name for provider in providers.providers]


def create_provider(
    gateway: Gateway, profile: str, credentials: Mapping[str, SecretStr]
) -> None:
    """Create a provider of the given profile, named after it, holding these credentials.

    The credentials reach the CLI only in its environment, never in its arguments.
    """
    run_quiet(
        *gateway.command(
            "provider",
            "create",
            "--name",
            profile,
            "--type",
            profile,
            *(argument for key in credentials for argument in ("--credential", key)),
        ),
        env=os.environ
        | {key: value.get_secret_value() for key, value in credentials.items()},
    )


class _Profile(_Response):
    id: str


def profile_ids(gateway: Gateway) -> set[str]:
    profiles = TypeAdapter(list[_Profile]).validate_json(
        _json(gateway, "provider", "profile", "list")
    )
    return {profile.id for profile in profiles}


def import_profile(gateway: Gateway, document: str) -> None:
    with _profile_file(document) as path:
        run_quiet(
            *gateway.command(
                "provider", "profile", "import", "-f", str(path), "--global"
            ),
        )


class ProfileEndpoint(_Response):
    host: str
    port: int


class ExportedProfile(_Response):
    resource_version: int
    endpoints: list[ProfileEndpoint] = []


def export_profile(gateway: Gateway, profile: str) -> ExportedProfile:
    return ExportedProfile.model_validate_json(
        _json(gateway, "provider", "profile", "export", profile, "--global")
    )


def update_profile(gateway: Gateway, profile: str, document: str) -> None:
    """The document must carry the exported resource_version: the gateway refuses a stale one."""
    with _profile_file(document) as path:
        run_quiet(
            *gateway.command(
                "provider", "profile", "update", profile, "-f", str(path), "--global"
            ),
        )


@contextmanager
def _profile_file(document: str) -> Iterator[Path]:
    """OpenShell reads profiles only from files. JSON is YAML too."""
    with tempfile.TemporaryDirectory(prefix="zep-dev-profile-") as directory:
        path = Path(directory) / "profile.yaml"
        path.write_text(document)
        yield path


def delete_profile(gateway: Gateway, profile: str) -> None:
    run_quiet(*gateway.command("provider", "profile", "delete", profile, "--global"))


def delete_provider(gateway: Gateway, name: str) -> None:
    run_quiet(*gateway.command("provider", "delete", name))


def sandbox_providers(gateway: Gateway, name: str) -> list[str]:
    """Only the first page, of 100: a missed provider is attached again, and OpenShell refuses."""
    providers = _ProviderList.model_validate_json(
        _json(gateway, "sandbox", "provider", "list", name)
    )
    return [provider.name for provider in providers.providers]


def attach_provider(gateway: Gateway, name: str, provider: str) -> None:
    """Without --wait, like profile updates: the Sandbox applies it within seconds."""
    run_quiet(*gateway.command("sandbox", "provider", "attach", name, provider))


def detach_provider(gateway: Gateway, name: str, provider: str) -> None:
    run_quiet(*gateway.command("sandbox", "provider", "detach", name, provider))


def run_quiet(*args: str, env: Mapping[str, str] | None = None) -> str:
    """Report OpenShell's diagnostic, not the inline scripts and settings in its arguments."""
    try:
        return execute(
            *args, env=env, capture_stdout=True, capture_stderr=True, skip_resolve=True
        ).stdout
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip()
        raise ZepDevError(
            detail or f"OpenShell failed (exit {error.returncode})"
        ) from error


def create_sandbox(
    gateway: Gateway,
    spec: SandboxSpec,
    *,
    policy: Path,
    binds: Sequence[Bind] = (),
    worktrees: Sequence[Worktree] = (),
    mounts: Sequence[Mount] = (),
    agent_directory: Path | None = None,
    providers: Sequence[str],
    cpus: int,
) -> None:
    arguments = create_arguments(
        gateway,
        spec,
        policy=policy,
        binds=binds,
        worktrees=worktrees,
        mounts=mounts,
        agent_directory=agent_directory,
        providers=providers,
        cpus=cpus,
    )
    try:
        run_quiet(*arguments)
    except ZepDevError as error:
        # OpenShell 0.1.12 reports the missing driver setting during create --detach, and only
        # when bind mounts were requested.
        if "enable_bind_mounts = true" in str(error):
            raise ZepDevError(
                "The running OpenShell gateway does not allow Binds, Worktrees, Mounts or Agent snapshots."
                " Stop the zep-dev gateway when idle, then retry to load the updated configuration."
            ) from error
        raise


def wait_until_ready(gateway: Gateway, name: SandboxName) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while True:
        sandbox = find_sandbox(gateway, name)
        phase = sandbox.phase if sandbox else "missing"
        if phase == "Ready":
            return
        if phase == "Error" or time.monotonic() >= deadline:
            raise ZepDevError(f"Sandbox {name} is {phase}, not Ready")
        time.sleep(2)


def _exec(
    gateway: Gateway, name: SandboxName, script: str, *args: str, timeout: int = 0
) -> list[str]:
    """A script run in the Sandbox without a terminal or the login profile."""
    return gateway.command(
        "sandbox",
        "exec",
        "-n",
        name,
        "--timeout",
        str(timeout),
        "--no-tty",
        "--no-login-shell",
        "--",
        "sh",
        "-c",
        script,
        "sh",
        *args,
    )


# Waits inside the Sandbox, so one exec covers the VM's first start, which takes minutes.
# Meanwhile it shows the VM keeper's lines from its log on stderr, but not podman machine's,
# which are written for someone running it by hand. The status is read before new lines are
# shown, so the keeper's last line before the status is never missed.
_WAIT_FOR_VM_STARTUP = """
deadline=$(($(date +%s) + $3))
shown=0
while :; do
  finished=$(grep -x -e ready -e 'failed: .*' "$1" 2>/dev/null)
  lines=$(wc -l 2>/dev/null < "$2" || echo 0)
  if [ "$lines" -gt "$shown" ]; then
    sed -n "$((shown + 1)),${lines}s/^[0-9-]*T\\([0-9:]*\\)[^ ]* vm-keeper /    \\1 /p" "$2" >&2
    shown=$lines
  fi
  [ -z "$finished" ] || break
  if [ "$(date +%s)" -ge "$deadline" ]; then finished=starting; break; fi
  sleep 2
done
printf '%s\\n' "$finished"
"""


def wait_for_vm_startup(gateway: Gateway, name: SandboxName) -> VmStartupStatus:
    """The VM keeper's status once it is ready or failed, VmStarting if neither in time; meanwhile its steps go to stderr."""
    result = execute(
        *_exec(
            gateway,
            name,
            _WAIT_FOR_VM_STARTUP,
            str(VM_STATUS_FILE),
            str(VM_LOG),
            str(VM_TIMEOUT_SECONDS),
            # The script reports a slow VM. Only a stuck transport should hit this limit.
            timeout=VM_TIMEOUT_SECONDS + 30,
        ),
        capture_stdout=True,
        skip_resolve=True,
        check=False,
    )
    if result.returncode != 0:
        raise ZepDevError(
            f"Sandbox {name}: OpenShell failed while waiting for the VM (exit {result.returncode})"
        )
    return vm_startup_status(result.stdout)


# One tagged line per fact, so describe needs a single exec.
_REPORT = """
env | grep '^ZEP_DEV_' | sed 's/^/env /'
printf 'vm %s\\n' "$(cat "$1" 2>/dev/null || echo starting)"
podman ps -a --filter label=io.x-k8s.kind.cluster --format 'node {{.Names}} {{.Status}}' 2>/dev/null || echo unavailable
"""


@dataclass(frozen=True)
class SandboxReport:
    environment: dict[str, str]
    vm: VmStartupStatus
    kind_nodes: list[str] | None


def report(gateway: Gateway, name: SandboxName) -> SandboxReport:
    output = run_quiet(*_exec(gateway, name, _REPORT, str(VM_STATUS_FILE), timeout=60))
    environment: dict[str, str] = {}
    vm: VmStartupStatus = VmStarting()
    nodes: list[str] | None = []
    for line in output.splitlines():
        tag, _, value = line.partition(" ")
        if tag == "env":
            key, _, setting = value.partition("=")
            environment[key] = setting
        elif tag == "vm":
            vm = vm_startup_status(value)
        elif tag == "unavailable":
            nodes = None
        elif tag == "node" and nodes is not None:
            nodes.append(value)
    return SandboxReport(environment, vm, nodes)


_SHELL = """
if [ -d "$1" ]; then
    cd "$1" || exit 1
else
    echo "Sandbox directory $1 is missing; starting in HOME" >&2
    cd "$HOME" || exit 1
fi
exec /bin/bash -l
"""


def shell_arguments(
    gateway: Gateway, name: SandboxName, directory: SandboxPath
) -> list[str]:
    """An interactive login shell in a directory of the Sandbox."""
    return gateway.command(
        "sandbox",
        "exec",
        "-n",
        name,
        "--tty",
        "--",
        "sh",
        "-c",
        _SHELL,
        "sh",
        str(directory),
    )


def ssh_config(gateway: Gateway, name: SandboxName) -> str:
    return run_quiet(*gateway.command("sandbox", "ssh-config", name))


def delete_sandbox(gateway: Gateway, name: SandboxName) -> None:
    run_quiet(*gateway.command("sandbox", "delete", name))


# The gateway keeps this many log lines per Sandbox, in memory only (accessing-logs.mdx).
LOG_BUFFER_LINES = 2000
# `openshell logs`: [unix time] [source] [level] [target] message; OCSF events have level OCSF.
_LOG_LINE = re.compile(
    r"\[(?P<time>[0-9.]+)\] \[[^]]*\] \[(?P<level>[^]]*)\] \[[^]]*\] (?P<event>.*)"
)
# OCSF shorthand: CLASS:ACTIVITY [SEVERITY] ACTION DETAILS [CONTEXT] (logging.mdx).
_DENIAL = re.compile(r"\S+ \[[A-Z]+\] (DENIED|BLOCKED) ")


def log_arguments(gateway: Gateway, name: SandboxName, *, follow: bool) -> list[str]:
    """The Sandbox supervisor's log: the gateway's whole buffer, then new lines if follow."""
    return gateway.command(
        "logs",
        name,
        "--source",
        "sandbox",
        "-n",
        str(LOG_BUFFER_LINES),
        *(["--tail"] if follow else []),
    )


def denials(gateway: Gateway, name: SandboxName, *, follow: bool) -> Iterator[str]:
    return denial_lines(
        stream(*log_arguments(gateway, name, follow=follow), skip_resolve=True)
    )


def denial_lines(lines: Iterable[str], tz: tzinfo | None = None) -> Iterator[str]:
    """Since when the log covers, then each OCSF event in which the policy denied or blocked.

    Events keep OpenShell's own text, so a new event shape still shows.
    """
    since: datetime | None = None
    for line in lines:
        match = _LOG_LINE.fullmatch(line)
        if match is None:
            continue
        logged = datetime.fromtimestamp(float(match["time"]), tz)
        if since is None:
            since = logged
            yield (
                f"Denials since {since:%Y-%m-%d %H:%M:%S}"
                f" (the gateway keeps the last {LOG_BUFFER_LINES:,} log lines)"
            )
        if match["level"].strip() == "OCSF" and _DENIAL.match(match["event"]):
            yield f"{logged:%H:%M:%S}  {match['event']}"
    if since is None:
        yield "The gateway has no log lines for this Sandbox"
