"""Workflows for Sandboxes."""

import os
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, assert_never

from zep_dev.agent_sandboxes import (
    checkouts,
    openshell,
    openshell_gateway,
    providers,
    sandbox_image,
    sandbox_policy,
)
from zep_dev.agent_sandboxes.openshell import Gateway, OpenShellSandbox, SandboxReport
from zep_dev.agent_sandboxes.providers import PROVIDER_KINDS, NewProvider, ProviderKind
from zep_dev.agent_sandboxes.spec import (
    VM_LOG,
    SandboxName,
    SandboxSpec,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    VmStatus,
    sandbox_name,
)
from zep_dev.errors import ZepDevError

RESERVED_PREFIX = "zep-dev-"

# Replaced by tests: shell replaces the zep-dev process with OpenShell's.
replace_process = os.execv

type Progress = Callable[[str], None]


@dataclass(frozen=True)
class CreationPlan:
    """The result of Preflight. Creation only consumes it."""

    spec: SandboxSpec
    providers: tuple[str, ...]
    missing_providers: tuple[NewProvider, ...]


def list_sandboxes() -> list[str]:
    """Every OpenShell sandbox on zep-dev's OpenShell gateway is a Sandbox."""
    gateway = openshell_gateway.ensure_running()
    return sorted(sandbox.name for sandbox in openshell.list_sandboxes(gateway))


def create(
    name: SandboxName,
    checkout_paths: Sequence[Path],
    *,
    vm_memory: VmMemory,
    image: str,
    credential_files: Mapping[ProviderKind, Path | None],
    progress: Progress,
) -> None:
    gateway = openshell_gateway.ensure_running()
    plan = preflight(
        gateway,
        name,
        checkout_paths,
        vm_memory=vm_memory,
        image=image,
        credential_files=credential_files,
    )
    create_sandbox(gateway, plan, progress)


def preflight(
    gateway: Gateway,
    name: SandboxName,
    checkout_paths: Sequence[Path],
    *,
    vm_memory: VmMemory,
    image: str,
    credential_files: Mapping[ProviderKind, Path | None],
) -> CreationPlan:
    """Every check before anything changes; a credential file is read only for a missing provider."""
    resolved = checkouts.resolve(checkout_paths, cwd=Path.cwd())
    spec = SandboxSpec(
        name=name,
        checkouts=resolved,
        vm_memory=vm_memory,
        image=sandbox_image.resolve(image),
    )
    if openshell.find_sandbox(gateway, name) is not None:
        raise ZepDevError(
            f"Sandbox {name} exists; destroy it first with: zep-dev sandbox destroy {name}"
        )
    existing = openshell.provider_names(gateway)
    ours = {kind: kind.profile()[0] for kind in PROVIDER_KINDS}
    missing = {kind: name for kind, name in ours.items() if name not in existing}
    return CreationPlan(
        spec,
        (*ours.values(), *(p for p in existing if not p.startswith(RESERVED_PREFIX))),
        providers.new_providers(missing, credential_files),
    )


def create_sandbox(gateway: Gateway, plan: CreationPlan, progress: Progress) -> None:
    name = plan.spec.name
    progress(f"Creating Sandbox {name}")
    for provider in plan.missing_providers:
        progress(
            f"  creating the {provider.kind.title} OpenShell provider {provider.name}"
        )
        openshell.create_provider(gateway, provider.name, provider.credentials)
    with tempfile.TemporaryDirectory(prefix="zep-dev-policy-") as directory:
        policy = Path(directory) / "policy.yaml"
        policy.write_text(sandbox_policy.render(plan.spec))
        progress("  creating the OpenShell sandbox")
        openshell.create_sandbox(
            gateway,
            plan.spec,
            policy=policy,
            providers=plan.providers,
            cpus=os.cpu_count() or 1,
        )
    progress("  waiting for the Sandbox to be ready")
    openshell.wait_until_ready(gateway, name)
    progress("  waiting for the VM")
    match openshell.wait_for_vm(gateway, name):
        case VmReady():
            progress(f"Sandbox {name} ready")
        case VmFailed(reason):
            raise ZepDevError(
                f"Sandbox {name}: {reason} failed; see {VM_LOG} in the Sandbox"
            )
        case VmStarting():
            raise ZepDevError(
                f"Sandbox {name}: the VM is not ready after"
                f" {openshell.VM_TIMEOUT_SECONDS // 60} minutes; see"
                f" {VM_LOG} in the Sandbox"
            )
        case _ as unreachable:
            assert_never(unreachable)


def _require(gateway: Gateway, name: SandboxName) -> OpenShellSandbox:
    sandbox = openshell.find_sandbox(gateway, name)
    if sandbox is None:
        raise ZepDevError(f"No Sandbox {name}")
    return sandbox


def describe(name: SandboxName) -> str:
    gateway = openshell_gateway.ensure_running()
    sandbox = _require(gateway, name)
    if sandbox.phase != "Ready":
        return format_description(sandbox, None)
    return format_description(sandbox, openshell.report(gateway, name))


def format_description(sandbox: OpenShellSandbox, report: SandboxReport | None) -> str:
    lines = [f"Sandbox:    {sandbox.name}", f"Phase:      {sandbox.phase}"]
    if report is not None:
        spec = SandboxSpec.from_environment(
            sandbox_name(sandbox.name), report.environment
        )
        lines += [
            f"Checkouts:  {', '.join(str(path) for path in spec.checkouts)}",
            f"VM memory:  {spec.vm_memory.gib} GiB",
            f"Image:      {spec.image.ref} ({spec.image.id.removeprefix('sha256:')[:12]})",
            f"VM:         {_vm_text(report.vm)}",
            f"Kind nodes: {', '.join(report.kind_nodes) or '-'}",
        ]
    return "\n".join(lines)


def _vm_text(status: VmStatus) -> str:
    match status:
        case VmStarting():
            return "starting"
        case VmReady():
            return "ready"
        case VmFailed(reason):
            return f"failed: {reason}"
        case _ as unreachable:
            assert_never(unreachable)


def shell(name: SandboxName) -> NoReturn:
    gateway = openshell_gateway.ensure_running()
    _require(gateway, name)
    arguments = openshell.shell_arguments(gateway, name, Path.cwd())
    replace_process(arguments[0], arguments)


def ssh_config(name: SandboxName) -> str:
    gateway = openshell_gateway.ensure_running()
    _require(gateway, name)
    return openshell.ssh_config(gateway, name)


def denials(name: SandboxName, *, follow: bool) -> Iterator[str]:
    gateway = openshell_gateway.ensure_running()
    _require(gateway, name)
    return openshell.denials(gateway, name, follow=follow)


def destroy(name: SandboxName) -> None:
    gateway = openshell_gateway.ensure_running()
    _require(gateway, name)
    openshell.delete_sandbox(gateway, name)
