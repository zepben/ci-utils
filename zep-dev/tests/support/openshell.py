import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from zep_dev.agent_sandboxes.openshell import (
    ExportedProfile,
    Gateway,
    OpenShellSandbox,
    ProfileEndpoint,
    SandboxReport,
)
from zep_dev.agent_sandboxes.openshell_gateway import Progress
from zep_dev.agent_sandboxes.spec import (
    DEFAULT_SANDBOX_IMAGE,
    SANDBOX_ENVIRONMENT,
    Bind,
    Mount,
    SandboxImage,
    SandboxName,
    SandboxSpec,
    VmReady,
    VmStartupStatus,
    Worktree,
    sandbox_name,
)

IMAGE = SandboxImage(ref=DEFAULT_SANDBOX_IMAGE, id="sha256:" + "5a" * 32)
SANDBOX = sandbox_name("hcs-auth")
# OpenShell's alias for it: the first Host line of its SSH config.
ALIAS = f"openshell-{SANDBOX}.default"


def sandbox_repository_for(sandbox_home: Path, repository: Path) -> Path:
    """The corresponding Sandbox repository in the local test Sandbox."""
    return sandbox_home / "git" / repository.name


def sandbox_environment(home: Path) -> dict[str, str]:
    """What the Sandbox's processes see, with home as HOME and no git config but their own."""
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        **SANDBOX_ENVIRONMENT,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }


@dataclass(frozen=True)
class CreatedSandbox:
    spec: SandboxSpec
    binds: tuple[Bind, ...]
    worktrees: tuple[Worktree, ...]
    mounts: tuple[Mount, ...]
    agent_directory: Path | None
    policy: str
    providers: tuple[str, ...]


@dataclass
class FakeOpenShell:
    """Record OpenShell gateway state and operations without emulating its command line."""

    gateway: Gateway = Gateway(name="zep-dev", bin_dir=Path("/fake/openshell/bin"))
    sandboxes: dict[str, OpenShellSandbox] = field(default_factory=dict)
    created: dict[str, CreatedSandbox] = field(default_factory=dict)
    providers: set[str] = field(default_factory=set)
    credentials: dict[str, dict[str, str]] = field(default_factory=dict)
    # Imported profiles by id: their resource version and endpoints, as (host, port).
    profiles: dict[str, tuple[int, list[tuple[str, int]]]] = field(default_factory=dict)
    # Providers attached to each Sandbox.
    attached: dict[str, set[str]] = field(default_factory=dict)
    vm_startup_status: VmStartupStatus = VmReady()
    report_output: SandboxReport = SandboxReport({}, VmReady(), [])
    events: list[tuple[str, str]] = field(default_factory=list)
    fail_at: str | None = None
    # What ensure_running reports, as when it starts the OpenShell gateway.
    gateway_messages: tuple[str, ...] = ()

    def record(self, operation: str, subject: str) -> None:
        self.events.append((operation, subject))
        if self.fail_at == operation:
            raise RuntimeError(f"{operation} failed")

    def operations(self) -> list[str]:
        return [operation for operation, _ in self.events]

    def ensure_running(self, progress: Progress) -> Gateway:
        self.record("gateway", self.gateway.name)
        for message in self.gateway_messages:
            progress(message)
        return self.gateway

    def list_sandboxes(self, gateway: Gateway) -> list[OpenShellSandbox]:
        self.record("list", gateway.name)
        return list(self.sandboxes.values())

    def find_sandbox(
        self, gateway: Gateway, name: SandboxName
    ) -> OpenShellSandbox | None:
        self.record("find", name)
        return self.sandboxes.get(name)

    def provider_names(self, gateway: Gateway) -> list[str]:
        return sorted(self.providers)

    def create_provider(
        self, gateway: Gateway, profile: str, credentials: Mapping[str, SecretStr]
    ) -> None:
        self.record("create-provider", profile)
        self.providers.add(profile)
        self.credentials[profile] = {
            key: value.get_secret_value() for key, value in credentials.items()
        }

    def create_sandbox(
        self,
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
        if agent_directory is not None:
            assert agent_directory.is_dir() and any(agent_directory.iterdir())
        self.record("create", spec.name)
        self.created[spec.name] = CreatedSandbox(
            spec,
            tuple(binds),
            tuple(worktrees),
            tuple(mounts),
            agent_directory,
            policy.read_text(),
            tuple(providers),
        )
        self.sandboxes[spec.name] = OpenShellSandbox(name=spec.name, phase="Ready")
        self.attached[spec.name] = set(providers)

    def wait_until_ready(self, gateway: Gateway, name: SandboxName) -> None:
        self.record("wait-ready", name)

    def wait_for_vm_startup(
        self, gateway: Gateway, name: SandboxName
    ) -> VmStartupStatus:
        self.record("wait-vm", name)
        return self.vm_startup_status

    def report(self, gateway: Gateway, name: SandboxName) -> SandboxReport:
        self.record("report", name)
        return self.report_output

    def ssh_config(self, gateway: Gateway, name: SandboxName) -> str:
        self.record("ssh-config", name)
        return f"Host openshell-{name}.default\n    User sandbox\n"

    def delete_sandbox(self, gateway: Gateway, name: SandboxName) -> None:
        self.record("delete", name)
        del self.sandboxes[name]
        self.attached.pop(name, None)

    def profile_ids(self, gateway: Gateway) -> set[str]:
        return set(self.profiles)

    def export_profile(self, gateway: Gateway, profile: str) -> ExportedProfile:
        version, endpoints = self.profiles[profile]
        return ExportedProfile(
            resource_version=version,
            endpoints=[ProfileEndpoint(host=h, port=p) for h, p in endpoints],
        )

    def import_profile(self, gateway: Gateway, document: str) -> None:
        imported = json.loads(document)
        assert "resource_version" not in imported
        self.record("import-profile", imported["id"])
        assert imported["id"] not in self.profiles
        self.profiles[imported["id"]] = (1, _endpoints(imported))

    def update_profile(self, gateway: Gateway, profile: str, document: str) -> None:
        updated = json.loads(document)
        self.record("update-profile", profile)
        version, _ = self.profiles[profile]
        assert updated["resource_version"] == version, "stale resource_version"
        self.profiles[profile] = (version + 1, _endpoints(updated))

    def delete_profile(self, gateway: Gateway, profile: str) -> None:
        self.record("delete-profile", profile)
        del self.profiles[profile]

    def delete_provider(self, gateway: Gateway, name: str) -> None:
        self.record("delete-provider", name)
        assert not any(name in providers for providers in self.attached.values())
        self.providers.remove(name)

    def sandbox_providers(self, gateway: Gateway, name: str) -> list[str]:
        return sorted(self.attached[name])

    def attach_provider(self, gateway: Gateway, name: str, provider: str) -> None:
        self.record("attach", f"{name} {provider}")
        assert provider in self.providers
        self.attached[name].add(provider)

    def detach_provider(self, gateway: Gateway, name: str, provider: str) -> None:
        self.record("detach", f"{name} {provider}")
        self.attached[name].remove(provider)


def _endpoints(document: dict[str, Any]) -> list[tuple[str, int]]:
    return [(e["host"], e["port"]) for e in document["endpoints"]]
