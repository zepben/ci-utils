"""Workflows for Sandboxes."""

import os
import shlex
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
from zep_dev.agent_sandboxes.host_files import write_private_file
from zep_dev.agent_sandboxes.openshell import Gateway, OpenShellSandbox, SandboxReport
from zep_dev.agent_sandboxes.providers import PROVIDER_KINDS, NewProvider, ProviderKind
from zep_dev.agent_sandboxes.spec import (
    REPOSITORIES_DIR,
    SANDBOX_HOME,
    VM_LOG,
    SandboxHostPaths,
    SandboxName,
    SandboxPath,
    SandboxSpec,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    VmStartupStatus,
    sandbox_host_paths,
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
    paths: SandboxHostPaths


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
    repositories.initialise(plan.paths)
    create_sandbox(gateway, plan, progress)
    if link_paths:
        # Resolved again: link checks each repository as it is when the VM is ready.
        _link(gateway, name, link_paths, progress)
    if enter:
        _shell(gateway, name)


def preflight(
    gateway: Gateway,
    name: SandboxName,
    link_paths: Sequence[Path],
    *,
    vm_memory: VmMemory,
    image: str,
    credential_files: Mapping[ProviderKind, Path | None],
) -> CreationPlan:
    """Resolve creation inputs after gateway startup; read credentials only for missing providers."""
    paths = _paths(name)
    # Selecting the same Host repository twice also gives a duplicate Sandbox repository name.
    names = [repositories.resolve(path).sandbox_repository_name for path in link_paths]
    repeated = next((n for n in names if names.count(n) > 1), None)
    if repeated is not None:
        raise ZepDevError(
            f"--link gives the Sandbox repository name {repeated} more than once"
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
    if plan.missing_providers:
        openshell_gateway.ensure_profiles(
            gateway, (p.kind for p in plan.missing_providers)
        )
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
    match openshell.wait_for_vm_startup(gateway, name):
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
        message = f"Sandbox {name} is {phase}, not Ready"
        if phase == "Stopped":
            message += f"; start it with: {shlex.join(gateway.command('sandbox', 'start', name))}"
        raise ZepDevError(message)


def _paths(name: SandboxName) -> SandboxHostPaths:
    """The Sandbox's operational directory, which zep-dev writes and deletes: never a symlink."""
    paths = sandbox_host_paths(os.environ, name)
    if paths.directory.is_symlink():
        raise ZepDevError(
            f"Sandbox operational directory is a symlink: {paths.directory}"
        )
    return paths


def _write_ssh_config(
    gateway: Gateway, paths: SandboxHostPaths, name: SandboxName
) -> str:
    """Rewritten before each use, so a block made stale by an OpenShell upgrade is replaced."""
    block = openshell.ssh_config(gateway, name)
    paths.directory.mkdir(parents=True, exist_ok=True)
    write_private_file(paths.ssh_config, block.encode())
    return block


def _include_hint(paths: SandboxHostPaths, progress: Progress) -> None:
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
    _link(gateway, name, paths, progress)


def _link(
    gateway: Gateway, name: SandboxName, paths: Sequence[Path], progress: Progress
) -> None:
    host_paths = _paths(name)
    _write_ssh_config(gateway, host_paths, name)
    failed = _each(
        progress,
        paths,
        lambda path: repositories.link(host_paths, name, repositories.resolve(path)),
    )
    _include_hint(host_paths, progress)
    if failed:
        raise ZepDevError(
            f"Sandbox {name} is ready; not linked: {failed}."
            f" Link a repository with: zep-dev sandbox link {name} <path>"
        )


def _fetch_before_removal(
    paths: SandboxHostPaths,
    name: SandboxName,
    selected: Sequence[Path],
    progress: Progress,
) -> None:
    # Report every unfinished repository before the first fetch. Never remove a repository here:
    # a later fetch may fail, and destroy only needs to delete the Sandbox itself.
    failed = _each(
        progress,
        selected,
        lambda common_dir: repositories.check_before_removal(paths, name, common_dir),
    )
    if failed:
        raise ZepDevError(
            f"Sandbox {name}: checks before removal failed for {failed}. No Sandbox repositories removed"
        )
    for common_dir in selected:
        progress(f"  fetching {common_dir}")
        repositories.fetch_branches(paths, name, common_dir)


def unlink(
    name: SandboxName,
    paths: Sequence[Path],
    progress: Progress,
    *,
    discard: bool = False,
) -> None:
    gateway = openshell_gateway.ensure_running()
    _require_ready(gateway, name)
    host_paths = _paths(name)
    linked = repositories.linked(host_paths)
    selected: list[Path] = []

    def select(path: Path) -> None:
        # A moved repository can still be discarded by its exact, recorded common dir.
        common_dir = (
            path if discard and path in linked else repositories.find_common_dir(path)
        )
        if common_dir is None:
            raise ZepDevError(f"Repository {path}: it is not a git repository")
        if common_dir not in linked:
            raise ZepDevError(
                f"Repository {common_dir}: it is not linked to Sandbox {name}"
            )
        if common_dir not in selected:
            selected.append(common_dir)

    failed = _each(progress, paths, select)
    if failed:
        raise ZepDevError(
            f"Sandbox {name}: cannot unlink {failed}. No Sandbox repositories removed"
        )
    _write_ssh_config(gateway, host_paths, name)
    if not discard:
        _fetch_before_removal(host_paths, name, selected, progress)
    for common_dir in selected:
        repositories.remove_sandbox_repository(host_paths, common_dir)


def describe(name: SandboxName) -> str:
    gateway = openshell_gateway.ensure_running()
    sandbox = _require(gateway, name)
    paths = _paths(name)
    linked = repositories.linked(paths) if paths.repositories.is_file() else None
    # Only when Ready: whether ssh-config answers for a stopped Sandbox is unconfirmed, and
    # describe must work there.
    if sandbox.phase != "Ready":
        return format_description(sandbox, None, linked)
    _write_ssh_config(gateway, paths, name)
    return format_description(sandbox, openshell.report(gateway, name), linked)


def format_description(
    sandbox: OpenShellSandbox,
    report: SandboxReport | None,
    linked: Sequence[Path] | None,
) -> str:
    lines = [f"Sandbox:    {sandbox.name}", f"Phase:      {sandbox.phase}"]
    links = [f"{_sandbox_repository_path(path)} from {path}" for path in linked or ()]
    first, *rest = links or [
        "unknown (missing repositories file)" if linked is None else "-"
    ]
    lines += [f"Linked:     {first}", *(f"            {link}" for link in rest)]
    if report is not None:
        spec = SandboxSpec.from_environment(
            sandbox_name(sandbox.name), report.environment
        )
        vm = _vm_text(report.vm)
        if isinstance(report.vm, VmReady) and report.kind_nodes is None:
            vm = "Podman unavailable"
        nodes = (
            "unknown"
            if report.kind_nodes is None
            else ", ".join(report.kind_nodes) or "-"
        )
        lines += [
            f"VM memory:  {spec.vm_memory.gib} GiB",
            f"Image:      {spec.image.ref} ({spec.image.id.removeprefix('sha256:')[:12]})",
            f"VM:         {vm}",
            f"Kind nodes: {nodes}",
        ]
    return "\n".join(lines)


def _sandbox_repository_path(common_dir: Path) -> SandboxPath:
    return SandboxPath(
        REPOSITORIES_DIR / repositories.sandbox_repository_name(common_dir)
    )


def _vm_text(status: VmStartupStatus) -> str:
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
    """If the current Host repository is linked, open a shell in its Sandbox repository.
    Otherwise start in HOME. Decide from Host state, never read back from the Sandbox."""
    gateway = openshell_gateway.ensure_running()
    _require_ready(gateway, name)
    _shell(gateway, name)


def _shell(gateway: Gateway, name: SandboxName) -> NoReturn:
    paths = _paths(name)
    _write_ssh_config(gateway, paths, name)
    common_dir = repositories.find_common_dir(Path.cwd())
    directory = (
        _sandbox_repository_path(common_dir)
        if common_dir is not None
        and paths.repositories.is_file()
        and common_dir in repositories.linked(paths)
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
    """Fetch from every linked repository before deleting the Sandbox, unless explicitly discarded."""
    gateway = openshell_gateway.ensure_running()
    sandbox = _require(gateway, name)
    paths = _paths(name)
    if not discard and (linked := repositories.linked(paths)):
        if sandbox.phase != "Ready":
            raise ZepDevError(
                f"Sandbox {name} is {sandbox.phase}, not Ready; start it with: "
                f"{shlex.join(gateway.command('sandbox', 'start', name))}"
                f" or delete without fetching: zep-dev sandbox destroy {name} --discard"
            )
        _write_ssh_config(gateway, paths, name)
        _fetch_before_removal(paths, name, linked, progress)
    progress(f"Deleting Sandbox {name}")
    openshell.delete_sandbox(gateway, name)
    if paths.directory.exists():
        shutil.rmtree(paths.directory)
