"""OpenShell's CLI and formats, at one pinned version, through zep-dev's OpenShell gateway.

OpenShell's own messages are captured, or go to stderr while its output streams: zep-dev's
stdout carries only data.
"""

import os
import re
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, SecretStr

from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import (
    VM_LOG,
    VM_MEMORY_DIR,
    VM_STATUS_FILE,
    SandboxName,
    SandboxSpec,
    VmStarting,
    VmStatus,
    vm_status,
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


@dataclass(frozen=True)
class Gateway:
    """zep-dev's running OpenShell gateway. Returned only by openshell_gateway.ensure_running()."""

    name: str
    bin_dir: Path

    def command(self, *args: str) -> list[str]:
        return [str(self.bin_dir / "openshell"), "-g", self.name, *args]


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
    read_only: bool
    # Shared (:z), not private (:Z): a private relabel locks every other Sandbox on the same Checkout out. An escaped
    # Sandbox still can't reach the rest of your home: that comes from its process's own SELinux categories.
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


class _ProviderList(_Response):
    providers: list[OpenShellProvider]


def driver_config(spec: SandboxSpec) -> DriverConfig:
    """The VM memory tmpfs, and each Checkout read-write with its `.git` read-only on top."""
    checkouts = [
        BindMount(source=str(path), target=str(path), read_only=read_only)
        for checkout in spec.checkouts
        for path, read_only in ((checkout, False), (checkout / ".git", True))
    ]
    memory = TmpfsMount(
        target=str(VM_MEMORY_DIR), size_bytes=spec.vm_memory.tmpfs_bytes
    )
    return DriverConfig(podman=PodmanDriverConfig(mounts=[memory, *checkouts]))


def create_arguments(
    gateway: Gateway,
    spec: SandboxSpec,
    *,
    policy: Path,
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
            for name, value in spec.create_environment().items()
            for argument in ("--env", f"{name}={value}")
        ),
        "--driver-config-json",
        driver_config(spec).model_dump_json(),
        "--detach",
        "--",
        "sh",
        "-c",
        resource("vm-keeper").read_text(),
        "vm-keeper",
    )


def _json(gateway: Gateway, *args: str) -> str:
    return _quiet(*gateway.command(*args, "-o", "json"))


def status(gateway: Gateway) -> GatewayStatus:
    return GatewayStatus.model_validate_json(_json(gateway, "status"))


def list_sandboxes(gateway: Gateway) -> list[OpenShellSandbox]:
    return _SandboxList.model_validate_json(_json(gateway, "sandbox", "list")).sandboxes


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
    execute(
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
        capture_stdout=True,
        capture_stderr=True,
        skip_resolve=True,
    )


def profile_exists(gateway: Gateway, profile: str) -> bool:
    result = execute(
        *gateway.command("provider", "profile", "describe", profile),
        capture_stdout=True,
        capture_stderr=True,
        skip_resolve=True,
        check=False,
    )
    return result.returncode == 0


def import_profile(gateway: Gateway, path: Path) -> None:
    execute(
        *gateway.command("provider", "profile", "import", "-f", str(path), "--global"),
        capture_stdout=True,
        capture_stderr=True,
        skip_resolve=True,
    )


def _quiet(*args: str) -> str:
    """Run an OpenShell command, returning its stdout and keeping its messages off ours."""
    return execute(
        *args, capture_stdout=True, capture_stderr=True, skip_resolve=True
    ).stdout


def create_sandbox(
    gateway: Gateway,
    spec: SandboxSpec,
    *,
    policy: Path,
    providers: Sequence[str],
    cpus: int,
) -> None:
    _quiet(
        *create_arguments(gateway, spec, policy=policy, providers=providers, cpus=cpus)
    )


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
_WAIT_FOR_VM = """
shown=0
while :; do
  finished=$(grep -x -e ready -e 'failed: .*' "$1" 2>/dev/null)
  lines=$(wc -l 2>/dev/null < "$2" || echo 0)
  if [ "$lines" -gt "$shown" ]; then
    sed -n "$((shown + 1)),${lines}s/^[0-9-]*T\\([0-9:]*\\)[^ ]* vm-keeper /    \\1 /p" "$2" >&2
    shown=$lines
  fi
  [ -z "$finished" ] || break
  sleep 2
done
printf '%s\\n' "$finished"
"""


def wait_for_vm(gateway: Gateway, name: SandboxName) -> VmStatus:
    """The VM keeper's status once it is ready or failed, VmStarting if neither in time; meanwhile its steps go to stderr."""
    result = execute(
        *_exec(
            gateway,
            name,
            _WAIT_FOR_VM,
            str(VM_STATUS_FILE),
            str(VM_LOG),
            timeout=VM_TIMEOUT_SECONDS,
        ),
        capture_stdout=True,
        skip_resolve=True,
        check=False,
    )
    if result.returncode != 0:
        return VmStarting()
    return vm_status(result.stdout)


# One tagged line per fact, so describe needs a single exec.
_REPORT = """
env | grep '^ZEP_DEV_' | sed 's/^/env /'
printf 'vm %s\\n' "$(cat "$1" 2>/dev/null || echo starting)"
podman ps -a --filter label=io.x-k8s.kind.cluster --format 'node {{.Names}} {{.Status}}' 2>/dev/null || true
"""


@dataclass(frozen=True)
class SandboxReport:
    environment: dict[str, str]
    vm: VmStatus
    kind_nodes: list[str]


def report(gateway: Gateway, name: SandboxName) -> SandboxReport:
    output = _quiet(*_exec(gateway, name, _REPORT, str(VM_STATUS_FILE), timeout=60))
    environment: dict[str, str] = {}
    vm: VmStatus = VmStarting()
    nodes: list[str] = []
    for line in output.splitlines():
        tag, _, value = line.partition(" ")
        if tag == "env":
            key, _, setting = value.partition("=")
            environment[key] = setting
        elif tag == "vm":
            vm = vm_status(value)
        elif tag == "node":
            nodes.append(value)
    return SandboxReport(environment, vm, nodes)


# Decided inside the Sandbox, from the Checkouts in its environment, so one exec is enough.
# Only a Checkout is the same directory in both: /tmp, for one, is the Sandbox's own.
_SHELL = """
dir=${ZEP_DEV_CHECKOUTS_ROOT:-$HOME}; IFS=:
for checkout in $ZEP_DEV_CHECKOUTS; do case "$1/" in "$checkout"/*) dir=$1 ;; esac; done
unset IFS; cd "$dir" && exec /bin/bash -l
"""


def shell_arguments(gateway: Gateway, name: SandboxName, cwd: Path) -> list[str]:
    """An interactive login shell in cwd if it is inside a Checkout, otherwise in the Checkouts' root.

    HOME is the fallback for a Sandbox created before ZEP_DEV_CHECKOUTS_ROOT existed.
    """
    return gateway.command(
        "sandbox", "exec", "-n", name, "--tty", "--", "sh", "-c", _SHELL, "sh", str(cwd)
    )


def ssh_config(gateway: Gateway, name: SandboxName) -> str:
    return _quiet(*gateway.command("sandbox", "ssh-config", name))


def delete_sandbox(gateway: Gateway, name: SandboxName) -> None:
    _quiet(*gateway.command("sandbox", "delete", name))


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
