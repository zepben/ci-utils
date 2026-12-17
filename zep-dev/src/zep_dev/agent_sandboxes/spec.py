"""The Sandbox spec, the Sandbox's fixed layout and environment, and the VM's status. No I/O."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import takewhile
from pathlib import Path, PurePosixPath
from typing import Annotated, NewType, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

SandboxName = NewType("SandboxName", str)
SandboxPath = NewType("SandboxPath", PurePosixPath)
"""A path inside a Sandbox. It has no filesystem methods, so the host cannot open it."""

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
# HOME and runtime directory, its ENV and VM packages, and a JDK's keytool, with which the VM
# keeper builds a trust store at every start. An image carries the contract's number in this
# label; change both together.
SANDBOX_IMAGE_LABEL = "com.zepben.zep-dev.sandbox-image"
SANDBOX_IMAGE_CONTRACT = "1"
DEFAULT_SANDBOX_IMAGE = f"localhost/zep-dev-sandbox:{SANDBOX_IMAGE_CONTRACT}"
# Every Developer is this user in a Sandbox: the OpenShell gateway maps the Developer's own uid
# to it (userns keep-id:uid=1000), so Checkouts keep their owner on the host.
SANDBOX_UID = 1000
SANDBOX_HOME = SandboxPath(PurePosixPath("/home/dev"))
RUNTIME_DIR = SandboxPath(PurePosixPath(f"/run/user/{SANDBOX_UID}"))
STATE_DIR = SandboxPath(SANDBOX_HOME / ".local/state/zep-dev")
VM_LOG = SandboxPath(STATE_DIR / "vm.log")
VM_STATUS_FILE = SandboxPath(STATE_DIR / "vm.status")
CONTAINER_HOST = f"unix://{RUNTIME_DIR}/podman/{VM_MACHINE}-api.sock"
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
    "ZEP_DEV_STATE_DIR": str(STATE_DIR),
    "ZEP_DEV_VM_MACHINE": VM_MACHINE,
    "ZEP_DEV_VM_MEMORY_DIR": str(VM_MEMORY_DIR),
    "ZEP_DEV_PROXY_CA_DIR": str(PROXY_CA_DIR),
    "ZEP_DEV_TRUST_DIR": str(TRUST_DIR),
    "KIND_EXPERIMENTAL_PROVIDER": "podman",
    "JAVA_TOOL_OPTIONS": f"-Djava.net.preferIPv4Stack=true {JAVA_TRUST_OPTIONS}",
    # Git over HTTPS to github.com sends GITHUB_TOKEN, the placeholder zep-dev's GitHub OpenShell
    # provider sets; OpenShell's proxy replaces it with the token on the way out.
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "credential.https://github.com.helper",
    "GIT_CONFIG_VALUE_0": (
        '!f() { echo username=x-access-token; echo "password=$GITHUB_TOKEN"; }; f'
    ),
}


def sandbox_name(value: str) -> SandboxName:
    if len(value) > _SANDBOX_NAME_MAX or not _SANDBOX_NAME.fullmatch(value):
        raise ValueError(
            f"Sandbox name {value!r} must be 1 to {_SANDBOX_NAME_MAX} lowercase letters,"
            " digits and single hyphens, starting and ending with a letter or digit"
        )
    return SandboxName(value)


def _checkout_path(path: Path) -> Path:
    if not path.is_absolute():
        raise ValueError(f"Checkout {path} must be an absolute path")
    if ":" in str(path):
        # The VM keeper reads the Checkouts from one ':'-joined variable.
        raise ValueError(f"Checkout {path} must not contain ':'")
    return path


type CheckoutPath = Annotated[Path, AfterValidator(_checkout_path)]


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
    checkouts: tuple[CheckoutPath, ...] = Field(min_length=1)
    vm_memory: VmMemory = VmMemory(gib=8)
    image: SandboxImage

    def environment(self) -> dict[str, str]:
        """The spec as the OpenShell sandbox's environment, so it can be read back from the Sandbox."""
        return {
            "ZEP_DEV_CHECKOUTS": ":".join(str(path) for path in self.checkouts),
            "ZEP_DEV_VM_MEMORY_MIB": str(self.vm_memory.mib),
            "ZEP_DEV_IMAGE": self.image.ref,
            "ZEP_DEV_IMAGE_ID": self.image.id,
        }

    @property
    def checkouts_root(self) -> Path:
        """The deepest directory holding every Checkout: a shell lands there and can list it.

        Never /, which would make the whole Sandbox image readable.
        """
        # Checkouts differ in depth: the shared parts end with the shortest.
        components = zip(*(c.parts for c in self.checkouts), strict=False)
        shared = takewhile(lambda parts: len(set(parts)) == 1, components)
        root = Path(*(parts[0] for parts in shared))
        return self.checkouts[0] if root == Path("/") else root

    def create_environment(self) -> dict[str, str]:
        """The OpenShell sandbox's environment: the spec, its Checkouts' root and the Sandbox's fixed settings."""
        return (
            self.environment()
            | {"ZEP_DEV_CHECKOUTS_ROOT": str(self.checkouts_root)}
            | SANDBOX_ENVIRONMENT
        )

    @classmethod
    def from_environment(
        cls, name: SandboxName, environment: Mapping[str, str]
    ) -> Self:
        """The spec read back from a Sandbox's environment; the inverse of environment()."""
        try:
            return cls(
                name=name,
                checkouts=tuple(
                    Path(p) for p in environment["ZEP_DEV_CHECKOUTS"].split(":")
                ),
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


type VmStatus = VmStarting | VmReady | VmFailed


def vm_status(text: str) -> VmStatus:
    """Parse the VM keeper's status file: `starting`, `ready` or `failed: <reason>`."""
    line = text.strip()
    if line == "starting":
        return VmStarting()
    if line == "ready":
        return VmReady()
    if line.startswith("failed: "):
        return VmFailed(line.removeprefix("failed: "))
    raise RuntimeError(f"unexpected VM keeper status {line!r}")
