"""The Sandbox spec, the Sandbox's fixed layout and environment, and the VM's status. No I/O."""

import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath
from typing import Annotated, NamedTuple, NewType, Self, override
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

SandboxName = NewType("SandboxName", str)
SandboxPath = NewType("SandboxPath", PurePosixPath)
"""A path inside a Sandbox. It has no filesystem methods, so the Host cannot open it."""

# OpenShell v0.1.12's rule for sandbox names (openshell-server/src/grpc/validation.rs:241):
# a DNS-1123 label of at most 19 characters, so that three names and two "--" fit
# a 63-character DNS label.
_SANDBOX_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_SANDBOX_NAME_MAX = 19
_VM_MEMORY = re.compile(r"([1-9][0-9]*)Gi")
_GIB = 1024**3
VM_MACHINE = "vm"
VM_MEMORY_DIR = SandboxPath(PurePosixPath("/var/lib/zep-dev/vm-memory"))

# The Sandbox image's side of the contract (ci-utils sandbox-image/Containerfile): its user,
# HOME, user-owned ~/git, runtime directory, Agent directory on PATH, ENV, VM packages and
# a JDK's keytool, with which the VM keeper builds a trust store at every start. An image
# carries the contract's number in this label; change both together.
SANDBOX_IMAGE_LABEL = "com.zepben.zep-dev.sandbox-image"
SANDBOX_IMAGE_CONTRACT = "3"
AGENT_BIN = SandboxPath(PurePosixPath("/opt/agents/bin"))
DEFAULT_SANDBOX_IMAGE = f"localhost/zep-dev-sandbox:{SANDBOX_IMAGE_CONTRACT}"
# Every Developer is this user in a Sandbox: the OpenShell gateway maps the Developer's own uid
# to it (userns keep-id:uid=1000).
SANDBOX_UID = 1000
SANDBOX_HOME = SandboxPath(PurePosixPath("/home/dev"))
RUNTIME_DIR = SandboxPath(PurePosixPath(f"/run/user/{SANDBOX_UID}"))
STATE_DIR = SandboxPath(SANDBOX_HOME / ".local/state/zep-dev")
VM_LOG = SandboxPath(STATE_DIR / "vm.log")
VM_STATUS_FILE = SandboxPath(STATE_DIR / "vm.status")
CONTAINER_HOST = f"unix://{RUNTIME_DIR}/podman/{VM_MACHINE}-api.sock"
# The VM's own path to its rootless Podman socket. Podman's server resolves bind sources in the
# VM, where CONTAINER_HOST's path does not exist; Testcontainers mounts this path into Ryuk.
VM_PODMAN_SOCKET = SandboxPath(RUNTIME_DIR / "podman/podman.sock")
# OpenShell writes its proxy CA here, a new one at every Sandbox start (spike S7 X1).
PROXY_CA_DIR = SandboxPath(PurePosixPath("/run/openshell-supervisor-ca/material"))
# The VM keeper copies the proxy CA here at every start, as files for every client that reads
# none of OpenShell's variables. The VM shares ~/.config/containers at the same path, and its
# containers mount this directory there too, so one path names it everywhere.
TRUST_DIR = SandboxPath(SANDBOX_HOME / ".config/containers/zep-dev")
# Protects nothing secret: the store holds public certificates; keytool needs a password.
JAVA_TRUST_OPTIONS = (
    f"-Djavax.net.ssl.trustStore={TRUST_DIR}/truststore.p12"
    " -Djavax.net.ssl.trustStorePassword=changeit"
)

SANDBOX_ENVIRONMENT = {
    "CONTAINER_HOST": CONTAINER_HOST,
    # Testcontainers reads DOCKER_HOST, not CONTAINER_HOST.
    "DOCKER_HOST": CONTAINER_HOST,
    "TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE": str(VM_PODMAN_SOCKET),
    # Ryuk needs this to read the VM's Podman socket under SELinux; it runs only in the
    # Sandbox's own rootless VM.
    "TESTCONTAINERS_RYUK_PRIVILEGED": "true",
    "ZEP_DEV_STATE_DIR": str(STATE_DIR),
    "ZEP_DEV_VM_MACHINE": VM_MACHINE,
    "ZEP_DEV_VM_MEMORY_DIR": str(VM_MEMORY_DIR),
    "ZEP_DEV_PROXY_CA_DIR": str(PROXY_CA_DIR),
    "ZEP_DEV_TRUST_DIR": str(TRUST_DIR),
    "KIND_EXPERIMENTAL_PROVIDER": "podman",
    "JAVA_TOOL_OPTIONS": f"-Djava.net.preferIPv4Stack=true {JAVA_TRUST_OPTIONS}",
    # Git over HTTPS to github.com sends GITHUB_TOKEN, the placeholder zep-dev's GitHub OpenShell
    # provider sets; OpenShell's proxy replaces it with the token on the way out.
    "GIT_CONFIG_COUNT": "4",
    "GIT_CONFIG_KEY_0": "credential.https://github.com.helper",
    "GIT_CONFIG_VALUE_0": (
        '!f() { echo username=x-access-token; echo "password=$GITHUB_TOKEN"; }; f'
    ),
    # The provider carries only HTTPS: SSH-style GitHub URLs are read as HTTPS.
    "GIT_CONFIG_KEY_1": "url.https://github.com/.insteadOf",
    "GIT_CONFIG_VALUE_1": "git@github.com:",
    "GIT_CONFIG_KEY_2": "url.https://github.com/.insteadOf",
    "GIT_CONFIG_VALUE_2": "ssh://git@github.com/",
    # Unlocked Host worktrees invisible inside the Sandbox must not be pruned by automatic GC.
    "GIT_CONFIG_KEY_3": "gc.worktreePruneExpire",
    "GIT_CONFIG_VALUE_3": "never",
}
# Each Sandbox repository lives at REPOSITORIES_DIR/<name>.
REPOSITORIES_DIR = SandboxPath(SANDBOX_HOME / "git")
# The VM keeper writes these at every start.
CONTAINERS_CONFIG_DIR = SandboxPath(SANDBOX_HOME / ".config/containers")
MAVEN_SETTINGS = SandboxPath(SANDBOX_HOME / ".m2/settings.xml")
NPMRC = SandboxPath(SANDBOX_HOME / ".npmrc")
_ZEP_DEV_WRITES = (
    REPOSITORIES_DIR,
    STATE_DIR,
    CONTAINERS_CONFIG_DIR,
    MAVEN_SETTINGS,
    NPMRC,
)


@dataclass(frozen=True)
class Bind:
    """A Host directory mounted read-write at its absolute path in the Sandbox and VM."""

    source: Path

    @property
    def target(self) -> SandboxPath:
        """The Host path: absolute paths recorded in the tree, such as a venv's, work on both sides."""
        return SandboxPath(PurePosixPath(self.source))


def sandbox_name(value: str) -> SandboxName:
    if len(value) > _SANDBOX_NAME_MAX or not _SANDBOX_NAME.fullmatch(value):
        raise ValueError(
            f"Sandbox name {value!r} must be 1 to {_SANDBOX_NAME_MAX} lowercase letters,"
            " digits and single hyphens, starting and ending with a letter or digit"
        )
    return SandboxName(value)


class AllowedEndpoint(NamedTuple):
    """A host and port every Sandbox may read, beyond the Sandbox policy."""

    host: str
    port: int

    @override
    def __str__(self) -> str:
        return f"{self.host}:{self.port}"


def allowed_endpoint(value: str) -> AllowedEndpoint:
    """HOST or HOST:PORT, port 443 by default. The OpenShell gateway validates the host."""
    host, separator, port = value.rpartition(":")
    if not separator:
        host, port = value, "443"
    if not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(
            f"Endpoint {value!r} must be HOST or HOST:PORT, with a port from 1 to 65535"
        )
    return AllowedEndpoint(host, int(port))


class Worktree(BaseModel):
    """The Host owns the branch; the Sandbox owns only this locked working tree."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    common_dir: Path
    sandbox: Annotated[SandboxName, AfterValidator(sandbox_name)]
    ownership_id: UUID

    @property
    def directory(self) -> Path:
        """<parent of the main working tree>/worktrees/<sandbox>/<repo> on the Host."""
        main = self.common_dir.parent
        return main.parent / "worktrees" / self.sandbox / main.name

    @property
    def target(self) -> SandboxPath:
        return SandboxPath(REPOSITORIES_DIR / self.common_dir.parent.name)

    @property
    def lock_reason(self) -> str:
        return f"zep-dev:{self.sandbox}:{self.ownership_id}"


def host_path_directories(
    binds: Sequence[Bind], worktrees: Sequence[Worktree]
) -> tuple[Path, ...]:
    """Writable Host directories mounted at their own path in the Sandbox and the VM."""
    return (
        *(bind.source for bind in binds),
        *(tree.common_dir for tree in worktrees),
    )


def overlaps(a: PurePath, b: PurePath) -> bool:
    return a.is_relative_to(b) or b.is_relative_to(a)


AgentName = NewType("AgentName", str)


def agent_name(name: str) -> AgentName:
    """The command name is also a single filename in the snapshot directory."""
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name):
        raise ValueError(
            f"Invalid Agent name {name!r}: expected one executable filename"
        )
    return AgentName(name)


@dataclass(frozen=True)
class Mount:
    """A Host file or directory mounted read-only in the Sandbox. Only Binds are writable."""

    source: Path
    target: SandboxPath

    def __post_init__(self) -> None:
        if not self.source.is_absolute():
            raise ValueError(f"its Host path {self.source} must be absolute")
        if (
            not self.target.is_relative_to(SANDBOX_HOME)
            or self.target == SANDBOX_HOME
            or ".." in self.target.parts
        ):
            raise ValueError(
                f"its Sandbox path {self.target} must be inside {SANDBOX_HOME}"
            )
        for written in _ZEP_DEV_WRITES:
            if overlaps(self.target, written):
                raise ValueError(
                    f"its Sandbox path {self.target} overlaps {written}, which zep-dev writes"
                )


def check_mount_targets(mounts: Sequence[Mount]) -> None:
    """No Mount covers another, so the order Podman mounts them in never matters."""
    for index, mount in enumerate(mounts):
        for other in mounts[:index]:
            if overlaps(mount.target, other.target):
                raise ValueError(f"Mounts at {other.target} and {mount.target} overlap")


def parse_mount(entry: str, host_home: Path, cwd: Path | None) -> Mount:
    """OUTER[:INNER]. `~` is the Host's HOME in OUTER and the Sandbox's in INNER.

    Without INNER, the Sandbox path is OUTER's path relative to the Host's HOME as written, not
    with symlinks followed: `~/scripts/bashrc` stays at `~/scripts/bashrc`. Entries from
    sandboxes.yaml have no cwd, so OUTER must be absolute or start with `~`.
    """
    outer, *rest = entry.split(":")
    if len(rest) > 1:
        raise ValueError(
            "Mounts are always read-only and take no options;"
            " --bind mounts a directory read-write"
        )
    expanded = expand_home(outer, str(host_home))
    if expanded is not None:
        source = Path(posixpath.normpath(expanded))
    elif cwd is not None and outer:
        source = Path(posixpath.normpath(cwd / outer))
    else:
        raise ValueError(f"its Host path {outer!r} must be absolute or start with ~/")
    if not rest:
        if not source.is_relative_to(host_home):
            raise ValueError(
                f"{source} is outside {host_home}; give its Sandbox path: {outer}:~/PATH"
            )
        return Mount(source, SandboxPath(SANDBOX_HOME / source.relative_to(host_home)))
    target = expand_home(rest[0], str(SANDBOX_HOME))
    if target is None:
        raise ValueError(
            f"its Sandbox path {rest[0]!r} must be absolute or start with ~/"
        )
    return Mount(source, SandboxPath(PurePosixPath(posixpath.normpath(target))))


def expand_home(text: str, home: str) -> str | None:
    """An absolute path, or one under home for `~` and `~/...`; None for anything else."""
    if text == "~":
        return home
    if text.startswith("~/"):
        return f"{home}/{text.removeprefix('~/')}"
    return text if text.startswith("/") else None


class RepositorySelection(BaseModel):
    """The Host's recovery destinations, bound directories and owned Worktrees."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    clones: tuple[Path, ...]
    binds: tuple[Path, ...]
    worktrees: tuple[Worktree, ...] = ()


@dataclass(frozen=True)
class SandboxHostPaths:
    """A Sandbox's operational directory on the Host, and the files zep-dev keeps there."""

    directory: Path

    @property
    def zep_dev_state(self) -> Path:
        """The zep-dev state directory containing sandboxes/NAME and the gateway state."""
        return self.directory.parent.parent

    @property
    def agents(self) -> Path:
        return self.directory / "agents"

    @property
    def ssh_config(self) -> Path:
        """OpenShell's SSH Host block for the Sandbox, as `sandbox ssh-config` prints it."""
        return self.directory / "ssh_config"

    @property
    def repositories(self) -> Path:
        """The immutable repository selection, including Worktree ownership."""
        return self.directory / "repositories"


def _xdg_directory(environ: Mapping[str, str], variable: str, default: str) -> Path:
    configured = environ.get(variable)
    directory = Path(configured) if configured else Path(environ["HOME"]) / default
    if not directory.is_absolute():
        raise ValueError(f"{variable} must be an absolute path")
    return directory


def sandboxes_directory(environ: Mapping[str, str]) -> Path:
    return (
        _xdg_directory(environ, "XDG_STATE_HOME", ".local/state") / "zep-dev/sandboxes"
    )


def sandboxes_config_path(environ: Mapping[str, str]) -> Path:
    """The Developer's sandboxes.yaml, which lists the Agents and standard Mounts."""
    return (
        _xdg_directory(environ, "XDG_CONFIG_HOME", ".config") / "zep-dev/sandboxes.yaml"
    )


def sandbox_host_paths(
    environ: Mapping[str, str], name: SandboxName
) -> SandboxHostPaths:
    return SandboxHostPaths(sandboxes_directory(environ) / name)


class VmMemory(BaseModel):
    """The VM's memory, in whole GiB, and the sizes derived from it."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    gib: int = Field(gt=0)

    @classmethod
    def parse(cls, text: str) -> Self:
        match = _VM_MEMORY.fullmatch(text)
        if match is None:
            raise ValueError(f"VM memory {text!r} must be whole GiB, such as 8Gi")
        return cls(gib=int(match[1]))

    @property
    def mib(self) -> int:
        return self.gib * 1024

    @property
    def tmpfs_bytes(self) -> int:
        """The tmpfs that holds the VM's RAM, because OpenShell blocks memfd_create (K2).

        It must be at least the VM's memory; the extra 2 GiB is a margin.
        """
        return (self.gib + 2) * _GIB

    @property
    def sandbox_limit(self) -> str:
        """The OpenShell sandbox's memory limit, which holds the VM and the Agents.

        OpenShell's default is 4 GiB (K2); twice the VM's memory leaves the Agents a margin.
        """
        return f"{2 * self.gib}Gi"


class SandboxImage(BaseModel):
    """The image a Sandbox runs: as the Developer named it, and the image that name meant."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    ref: str = Field(min_length=1)
    id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class SandboxSpec(BaseModel):
    """The settings a Sandbox is created with. Changing any of them needs a new Sandbox."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: Annotated[SandboxName, AfterValidator(sandbox_name)]
    vm_memory: VmMemory = VmMemory(gib=8)
    image: SandboxImage

    def environment(self) -> dict[str, str]:
        """The spec as the OpenShell sandbox's environment, so it can be read back from the Sandbox."""
        return {
            "ZEP_DEV_VM_MEMORY_MIB": str(self.vm_memory.mib),
            "ZEP_DEV_IMAGE": self.image.ref,
            "ZEP_DEV_IMAGE_ID": self.image.id,
        }

    def create_environment(
        self, binds: Sequence[Bind] = (), worktrees: Sequence[Worktree] = ()
    ) -> dict[str, str]:
        """The OpenShell sandbox environment, including the Host directories the VM shares."""
        return (
            self.environment()
            | SANDBOX_ENVIRONMENT
            | {
                "ZEP_DEV_HOST_PATH_DIRS": ":".join(
                    str(path) for path in host_path_directories(binds, worktrees)
                )
            }
        )

    @classmethod
    def from_environment(
        cls, name: SandboxName, environment: Mapping[str, str]
    ) -> Self:
        """The spec read back from a Sandbox's environment; the inverse of environment()."""
        try:
            return cls(
                name=name,
                vm_memory=VmMemory(
                    gib=int(environment["ZEP_DEV_VM_MEMORY_MIB"]) // 1024
                ),
                image=SandboxImage(
                    ref=environment["ZEP_DEV_IMAGE"], id=environment["ZEP_DEV_IMAGE_ID"]
                ),
            )
        except KeyError as missing:
            raise RuntimeError(
                f"Sandbox {name} has no {missing} in its environment"
            ) from None


@dataclass(frozen=True)
class VmStarting:
    pass


@dataclass(frozen=True)
class VmReady:
    pass


@dataclass(frozen=True)
class VmFailed:
    reason: str


type VmStartupStatus = VmStarting | VmReady | VmFailed


def vm_startup_status(text: str) -> VmStartupStatus:
    """Parse the VM keeper's status file: `starting`, `ready` or `failed: <reason>`."""
    line = text.strip()
    if line == "starting":
        return VmStarting()
    if line == "ready":
        return VmReady()
    if line.startswith("failed: "):
        return VmFailed(line.removeprefix("failed: "))
    raise RuntimeError(f"unexpected VM keeper status {line!r}")
