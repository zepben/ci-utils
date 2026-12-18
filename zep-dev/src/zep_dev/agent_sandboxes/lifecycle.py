"""Workflows for Sandboxes."""

import os
import shutil
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, assert_never

from zep_dev.agent_sandboxes import (
    openshell,
    openshell_gateway,
    providers,
    repositories,
    sandbox_image,
    sandbox_policy,
)
from zep_dev.agent_sandboxes.openshell import Gateway, OpenShellSandbox, SandboxReport
from zep_dev.agent_sandboxes.providers import PROVIDER_KINDS, NewProvider, ProviderKind
from zep_dev.agent_sandboxes.spec import (
    REPOSITORIES_DIR,
    SANDBOX_HOME,
    VM_LOG,
    SandboxName,
    SandboxPath,
    SandboxPaths,
    SandboxSpec,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    VmStatus,
    sandbox_name,
    sandbox_paths,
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
    paths: SandboxPaths


def list_sandboxes() -> list[str]:
    """Every OpenShell sandbox on zep-dev's OpenShell gateway is a Sandbox."""
    gateway = openshell_gateway.ensure_running()
    return sorted(sandbox.name for sandbox in openshell.list_sandboxes(gateway))


def create(
    name: SandboxName,
    link_paths: Sequence[Path],
    *,
    vm_memory: VmMemory,
    image: str,
    credential_files: Mapping[ProviderKind, Path | None],
    enter: bool,
    progress: Progress,
) -> None:
    """Create the Sandbox, then link each repository; a failed link keeps the Sandbox."""
    gateway = openshell_gateway.ensure_running()
    plan = preflight(
        gateway,
        name,
        link_paths,
        vm_memory=vm_memory,
        image=image,
        credential_files=credential_files,
    )
    if plan.paths.directory.exists():
        progress(f"Removing the stale operational directory {plan.paths.directory}")
        shutil.rmtree(plan.paths.directory)
    create_sandbox(gateway, plan, progress)
    if link_paths:
        # Resolved again: link checks each repository as it is when the VM is ready.
        link(name, link_paths, progress)
    if enter:
        shell(name)


def preflight(
    gateway: Gateway,
    name: SandboxName,
    link_paths: Sequence[Path],
    *,
    vm_memory: VmMemory,
    image: str,
    credential_files: Mapping[ProviderKind, Path | None],
) -> CreationPlan:
    """Every check before anything changes; a credential file is read only for a missing provider."""
    paths = _paths(name)
    # One repository given twice has one Sandbox name too.
    names = [repositories.resolve(path).name for path in link_paths]
    repeated = next((n for n in names if names.count(n) > 1), None)
    if repeated is not None:
        raise ZepDevError(
            f"--link gives more than one repository the Sandbox name {repeated}"
        )
    spec = SandboxSpec(
        name=name,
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
        paths,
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
        policy.write_text(sandbox_policy.render())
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


def _require_ready(gateway: Gateway, name: SandboxName) -> None:
    phase = _require(gateway, name).phase
    if phase != "Ready":
        raise ZepDevError(f"Sandbox {name} is {phase}, not Ready")


def _paths(name: SandboxName) -> SandboxPaths:
    """The Sandbox's operational directory, which zep-dev writes and deletes: never a symlink."""
    paths = sandbox_paths(os.environ, name)
    if paths.directory.is_symlink():
        raise ZepDevError(
            f"Sandbox operational directory is a symlink: {paths.directory}"
        )
    return paths


def _write_ssh_config(gateway: Gateway, paths: SandboxPaths, name: SandboxName) -> str:
    """Rewritten before each use, so a block made stale by an OpenShell upgrade is replaced."""
    block = openshell.ssh_config(gateway, name)
    paths.directory.mkdir(parents=True, exist_ok=True)
    paths.ssh_config.write_text(block)
    return block


def _include_hint(paths: SandboxPaths, progress: Progress) -> None:
    hint = repositories.include_hint(Path.home(), paths)
    if hint is not None:
        progress(hint)


def _each(
    progress: Progress, paths: Sequence[Path], action: Callable[[Path], None]
) -> str:
    """Run the action on each path, reporting each failure; the paths that failed, joined."""
    failed = []
    for path in paths:
        try:
            action(path)
        except ZepDevError as error:
            progress(f"  {error}")
            failed.append(str(path))
    return ", ".join(failed)


def link(name: SandboxName, paths: Sequence[Path], progress: Progress) -> None:
    gateway = openshell_gateway.ensure_running()
    _require_ready(gateway, name)
    operational = _paths(name)
    _write_ssh_config(gateway, operational, name)
    failed = _each(
        progress,
        paths,
        lambda path: repositories.link(operational, name, repositories.resolve(path)),
    )
    _include_hint(operational, progress)
    if failed:
        raise ZepDevError(
            f"Linking into Sandbox {name} failed for {failed};"
            f" rerun: zep-dev sandbox link {name} <path>"
        )


def unlink(name: SandboxName, paths: Sequence[Path], progress: Progress) -> None:
    gateway = openshell_gateway.ensure_running()
    _require_ready(gateway, name)
    operational = _paths(name)
    _write_ssh_config(gateway, operational, name)

    def unlink_one(path: Path) -> None:
        common_dir = repositories.find_common_dir(path)
        if common_dir is None:
            raise ZepDevError(f"Repository {path}: it is not a git repository")
        repositories.unlink(operational, name, common_dir)

    failed = _each(progress, paths, unlink_one)
    if failed:
        raise ZepDevError(f"Unlinking from Sandbox {name} failed for {failed}")


def describe(name: SandboxName) -> str:
    gateway = openshell_gateway.ensure_running()
    sandbox = _require(gateway, name)
    paths = _paths(name)
    linked = repositories.listed(paths)
    # Only when Ready: whether ssh-config answers for a stopped Sandbox is unconfirmed, and
    # describe must work there.
    if sandbox.phase != "Ready":
        return format_description(sandbox, None, linked)
    _write_ssh_config(gateway, paths, name)
    return format_description(sandbox, openshell.report(gateway, name), linked)


def format_description(
    sandbox: OpenShellSandbox, report: SandboxReport | None, linked: Sequence[Path]
) -> str:
    lines = [f"Sandbox:    {sandbox.name}", f"Phase:      {sandbox.phase}"]
    copies = [f"{_copy_path(common_dir)} from {common_dir}" for common_dir in linked]
    first, *rest = copies or ["-"]
    lines += [f"Linked:     {first}", *(f"            {copy}" for copy in rest)]
    if report is not None:
        spec = SandboxSpec.from_environment(
            sandbox_name(sandbox.name), report.environment
        )
        lines += [
            f"VM memory:  {spec.vm_memory.gib} GiB",
            f"Image:      {spec.image.ref} ({spec.image.id.removeprefix('sha256:')[:12]})",
            f"VM:         {_vm_text(report.vm)}",
            f"Kind nodes: {', '.join(report.kind_nodes) or '-'}",
        ]
    return "\n".join(lines)


def _copy_path(common_dir: Path) -> SandboxPath:
    return SandboxPath(REPOSITORIES_DIR / repositories.repository_name(common_dir))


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
    """A login shell in the current repository's copy if it is linked, otherwise in HOME;
    decided from host state, never read back from the Sandbox."""
    gateway = openshell_gateway.ensure_running()
    _require(gateway, name)
    paths = _paths(name)
    _write_ssh_config(gateway, paths, name)
    common_dir = repositories.find_common_dir(Path.cwd())
    directory = (
        _copy_path(common_dir)
        if common_dir is not None and common_dir in repositories.listed(paths)
        else SANDBOX_HOME
    )
    arguments = openshell.shell_arguments(gateway, name, directory)
    replace_process(arguments[0], arguments)


def ssh_config(name: SandboxName) -> str:
    gateway = openshell_gateway.ensure_running()
    _require(gateway, name)
    return _write_ssh_config(gateway, _paths(name), name)


def denials(name: SandboxName, *, follow: bool) -> Iterator[str]:
    gateway = openshell_gateway.ensure_running()
    _require(gateway, name)
    return openshell.denials(gateway, name, follow=follow)


def destroy(name: SandboxName, *, discard: bool, progress: Progress) -> None:
    """Unlink every repository, unless discard, then delete the Sandbox and its operational directory.

    The first failed unlink stops it, so nothing in the Sandbox is lost.
    """
    gateway = openshell_gateway.ensure_running()
    sandbox = _require(gateway, name)
    paths = _paths(name)
    linked = [] if discard else repositories.listed(paths)
    if linked:
        if sandbox.phase != "Ready":
            raise ZepDevError(
                f"Sandbox {name} is {sandbox.phase}, not Ready; start it to fetch its"
                " repositories, or delete it without fetching:"
                f" zep-dev sandbox destroy {name} --discard"
            )
        _write_ssh_config(gateway, paths, name)
    for common_dir in linked:
        # A skipped repository has nowhere to fetch into: its copy goes with the Sandbox.
        if not common_dir.exists():
            progress(f"  skipping {common_dir}: it no longer exists")
        elif not repositories.has_remote(common_dir, name):
            progress(f"  skipping {common_dir}: it has no remote {name}")
        else:
            progress(f"  fetching and unlinking {common_dir}")
            repositories.unlink(paths, name, common_dir)
    progress(f"Deleting Sandbox {name}")
    openshell.delete_sandbox(gateway, name)
    if paths.directory.exists():
        shutil.rmtree(paths.directory)
