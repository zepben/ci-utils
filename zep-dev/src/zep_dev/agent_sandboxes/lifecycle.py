"""Workflows for Sandboxes."""

import os
import shlex
import shutil
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NoReturn, assert_never

from zep_dev.agent_sandboxes import (
    allowed_endpoints,
    openshell,
    openshell_gateway,
    providers,
    repositories,
    sandbox_image,
    sandbox_policy,
    worktrees,
)
from zep_dev.agent_sandboxes.agents import Agent, select_agents, snapshot_agents
from zep_dev.agent_sandboxes.config import read_config
from zep_dev.agent_sandboxes.host_files import write_private_file
from zep_dev.agent_sandboxes.mounts import select_mounts
from zep_dev.agent_sandboxes.openshell import Gateway, OpenShellSandbox, SandboxReport
from zep_dev.agent_sandboxes.openshell_gateway import Progress
from zep_dev.agent_sandboxes.providers import PROVIDER_KINDS, NewProvider
from zep_dev.agent_sandboxes.repositories import HostRepository
from zep_dev.agent_sandboxes.spec import (
    REPOSITORIES_DIR,
    SANDBOX_HOME,
    VM_LOG,
    AllowedEndpoint,
    Bind,
    Mount,
    RepositorySelection,
    SandboxHostPaths,
    SandboxName,
    SandboxPath,
    SandboxSpec,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    VmStartupStatus,
    Worktree,
    sandbox_host_paths,
    sandbox_name,
)
from zep_dev.errors import ZepDevError

RESERVED_PREFIX = "zep-dev-"

# Replaced by tests: shell replaces the zep-dev process with OpenShell's.
replace_process = os.execv


@dataclass(frozen=True)
class CreationPlan:
    """The result of Preflight. Creation only consumes it."""

    spec: SandboxSpec
    clones: tuple[HostRepository, ...]
    binds: tuple[Bind, ...]
    worktree_plans: tuple[worktrees.WorktreePlan, ...]
    mounts: tuple[Mount, ...]
    agents: tuple[Agent, ...]
    providers: tuple[str, ...]
    missing_providers: tuple[NewProvider, ...]
    paths: SandboxHostPaths

    @property
    def worktrees(self) -> tuple[Worktree, ...]:
        return tuple(item.worktree for item in self.worktree_plans)


def list_sandboxes(progress: Progress) -> list[str]:
    """Every OpenShell sandbox on zep-dev's OpenShell gateway is a Sandbox."""
    gateway = openshell_gateway.ensure_running(progress)
    return sorted(sandbox.name for sandbox in openshell.list_sandboxes(gateway))


def create(
    name: SandboxName,
    clone_paths: Sequence[Path],
    *,
    bind_paths: Sequence[Path] = (),
    worktree_paths: Sequence[Path] = (),
    mounts: Sequence[str] = (),
    vm_memory: VmMemory,
    image: str,
    enter: bool,
    progress: Progress,
) -> None:
    """Create Worktrees before mounting them; provision Clones once the VM is ready."""
    gateway = openshell_gateway.ensure_running(progress)
    plan = preflight(
        gateway,
        name,
        clone_paths,
        bind_paths=bind_paths,
        worktree_paths=worktree_paths,
        mounts=mounts,
        vm_memory=vm_memory,
        image=image,
    )
    if plan.paths.directory.exists():
        progress(f"Removing the stale operational directory {plan.paths.directory}")
        shutil.rmtree(plan.paths.directory)
    # A failed copy must not leave a record of Worktrees we have not created.
    if plan.agents:
        progress(
            "Snapshotting Agents: " + ", ".join(agent.name for agent in plan.agents)
        )
        snapshot_agents(plan.agents, plan.paths.agents)
    # Even failed startup must leave a known selection, including when it is empty.
    repositories.record(plan.paths, plan.clones, plan.binds, plan.worktrees)
    for item in plan.worktree_plans:
        action = "creating" if item.start_commit else "reusing"
        progress(f"Worktree {item.worktree.directory}: {action} branch {name}")
        worktrees.create(item)
    create_sandbox(gateway, plan, progress)
    if plan.clones:
        _clone_repositories(gateway, plan, progress)
    progress(f"Sandbox {name} ready")
    if enter:
        _shell(gateway, name)


def preflight(
    gateway: Gateway,
    name: SandboxName,
    clone_paths: Sequence[Path],
    *,
    bind_paths: Sequence[Path] = (),
    worktree_paths: Sequence[Path] = (),
    mounts: Sequence[str] = (),
    vm_memory: VmMemory,
    image: str,
) -> CreationPlan:
    """Resolve creation inputs after gateway startup; read credentials only for missing providers."""
    paths = _paths(name)
    if openshell.find_sandbox(gateway, name) is not None:
        raise ZepDevError(
            f"Sandbox {name} exists; destroy it first with: zep-dev sandbox destroy {name}"
        )
    if paths.repositories.is_file() and repositories.recorded(paths).worktrees:
        raise ZepDevError(
            f"Sandbox {name} has outstanding Worktree cleanup; run: zep-dev sandbox destroy {name}"
        )
    plans = tuple(worktrees.plan(path, name) for path in worktree_paths)
    clones, binds = repositories.resolve_selection(
        paths, clone_paths, bind_paths, tuple(item.worktree for item in plans)
    )
    config = read_config(os.environ)
    selected_mounts = select_mounts(paths, config, mounts, Path.cwd())
    selected_agents = select_agents(paths, config)
    spec = SandboxSpec(
        name=name,
        vm_memory=vm_memory,
        image=sandbox_image.resolve(image),
    )
    existing = openshell.provider_names(gateway)
    ours = {kind: kind.profile()[0] for kind in PROVIDER_KINDS}
    missing = {kind: name for kind, name in ours.items() if name not in existing}
    return CreationPlan(
        spec,
        clones,
        binds,
        plans,
        selected_mounts,
        selected_agents,
        (*ours.values(), *(p for p in existing if _attached_at_creation(p))),
        providers.new_providers(missing),
        paths,
    )


def _attached_at_creation(provider: str) -> bool:
    """The Developer's own providers, and the allowed endpoints' while there are any."""
    return provider == allowed_endpoints.PROFILE or not provider.startswith(
        RESERVED_PREFIX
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
        progress(f"    from {provider.source}")
        openshell.create_provider(gateway, provider.name, provider.credentials)
    with tempfile.TemporaryDirectory(prefix="zep-dev-policy-") as directory:
        policy = Path(directory) / "policy.yaml"
        policy.write_text(sandbox_policy.render(plan.binds, plan.worktrees))
        progress("  creating the OpenShell sandbox")
        for mount in plan.mounts:
            progress(f"    mounting {mount.source} read-only at {mount.target}")
        openshell.create_sandbox(
            gateway,
            plan.spec,
            binds=plan.binds,
            worktrees=plan.worktrees,
            mounts=plan.mounts,
            agent_directory=plan.paths.agents if plan.agents else None,
            policy=policy,
            providers=plan.providers,
            cpus=os.cpu_count() or 1,
        )
    progress("  waiting for the Sandbox to be ready")
    openshell.wait_until_ready(gateway, name)
    progress("  waiting for the VM")
    match openshell.wait_for_vm_startup(gateway, name):
        case VmReady():
            return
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


def _clone_repositories(
    gateway: Gateway, plan: CreationPlan, progress: Progress
) -> None:
    name = plan.spec.name
    _write_ssh_config(gateway, plan.paths, name)
    failed = []
    for repository in plan.clones:
        progress(f"  cloning {repository.sandbox_repository_name}")
        try:
            repositories.clone(plan.paths, name, repository)
        except ZepDevError as error:
            progress(f"  {error}")
            failed.append(repository.sandbox_repository_name)
    if hint := repositories.include_hint(Path.home(), plan.paths):
        progress(hint)
    if failed:
        raise ZepDevError(
            f"Sandbox {name}: failed to clone {', '.join(failed)}."
            f" Inspect it with: zep-dev sandbox shell {name}."
            " Incomplete clones can prevent destroy from fetching any branches."
            " Recover your work before recreating the Sandbox."
        )


def _fetch_before_destruction(
    paths: SandboxHostPaths,
    name: SandboxName,
    selected: Sequence[Path],
    progress: Progress,
) -> None:
    # Report every unfinished repository before the first fetch.
    failed = []
    for common_dir in selected:
        try:
            repositories.check_before_destruction(paths, name, common_dir)
        except ZepDevError as error:
            progress(f"  {error}")
            failed.append(str(common_dir))
    if failed:
        raise ZepDevError(
            f"Sandbox {name}: checks before destruction failed for {', '.join(failed)}."
            " The Sandbox was not deleted."
        )
    for common_dir in selected:
        progress(f"  fetching {common_dir}")
        repositories.fetch_branches(paths, name, common_dir)


def describe(name: SandboxName, progress: Progress) -> str:
    gateway = openshell_gateway.ensure_running(progress)
    sandbox = _require(gateway, name)
    paths = _paths(name)
    selected = repositories.recorded(paths) if paths.repositories.is_file() else None
    # Only when Ready: whether ssh-config answers for a stopped Sandbox is unconfirmed, and
    # describe must work there.
    if sandbox.phase != "Ready":
        return format_description(sandbox, None, selected)
    _write_ssh_config(gateway, paths, name)
    return format_description(sandbox, openshell.report(gateway, name), selected)


def format_description(
    sandbox: OpenShellSandbox,
    report: SandboxReport | None,
    selected: RepositorySelection | None,
) -> str:
    lines = [f"Sandbox:    {sandbox.name}", f"Phase:      {sandbox.phase}"]
    entries: list[str] = []
    if selected is not None:
        entries.extend(
            f"clone {_sandbox_repository_path(path)} from {path}"
            for path in selected.clones
        )
        entries.extend(f"bind {path}" for path in selected.binds)
        entries.extend(
            f"worktree {tree.target} from {tree.directory}"
            for tree in selected.worktrees
        )
    first, *rest = entries or [
        "unknown (missing repositories file)" if selected is None else "-"
    ]
    lines += [f"Selected:   {first}", *(f"            {entry}" for entry in rest)]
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


def shell(name: SandboxName, progress: Progress) -> NoReturn:
    gateway = openshell_gateway.ensure_running(progress)
    _require_ready(gateway, name)
    _shell(gateway, name)


def _shell(gateway: Gateway, name: SandboxName) -> NoReturn:
    paths = _paths(name)
    _write_ssh_config(gateway, paths, name)
    directory = _shell_directory(paths, Path.cwd())
    arguments = openshell.shell_arguments(gateway, name, directory)
    replace_process(arguments[0], arguments)


def _shell_directory(paths: SandboxHostPaths, cwd: Path) -> SandboxPath:
    """Choose the preferred shell directory from Host state, never from the Sandbox."""
    if not paths.repositories.is_file():
        return SANDBOX_HOME
    selected = repositories.recorded(paths)
    if any(cwd.is_relative_to(root) for root in selected.binds):
        return SandboxPath(PurePosixPath(cwd))
    if selected.clones or selected.worktrees:
        common_dir = repositories.find_common_dir(cwd)
        if common_dir is not None and (
            common_dir in selected.clones
            or any(tree.common_dir == common_dir for tree in selected.worktrees)
        ):
            return _sandbox_repository_path(common_dir)
    return SANDBOX_HOME


def ssh_config(name: SandboxName, progress: Progress) -> str:
    gateway = openshell_gateway.ensure_running(progress)
    _require(gateway, name)
    return _write_ssh_config(gateway, _paths(name), name)


def denials(name: SandboxName, *, follow: bool, progress: Progress) -> Iterator[str]:
    gateway = openshell_gateway.ensure_running(progress)
    _require(gateway, name)
    return openshell.denials(gateway, name, follow=follow)


def allow_endpoints(endpoints: Sequence[AllowedEndpoint], progress: Progress) -> None:
    gateway = openshell_gateway.ensure_running(progress)
    before = allowed_endpoints.change(gateway, add=endpoints)
    if allowed := _joined(e for e in endpoints if e not in before):
        progress(f"Allowed for every Sandbox until the gateway is recreated: {allowed}")
    if already := _joined(e for e in endpoints if e in before):
        progress(f"Already allowed: {already}")


def remove_endpoints(endpoints: Sequence[AllowedEndpoint], progress: Progress) -> None:
    gateway = openshell_gateway.ensure_running(progress)
    before = allowed_endpoints.change(gateway, drop=endpoints)
    if removed := _joined(e for e in endpoints if e in before):
        progress(f"No longer allowed: {removed}")
    if unlisted := _joined(e for e in endpoints if e not in before):
        progress(f"Not listed: {unlisted}")


def list_allowed_endpoints(progress: Progress) -> list[AllowedEndpoint]:
    gateway = openshell_gateway.ensure_running(progress)
    return sorted(allowed_endpoints.listed(gateway))


def _joined(endpoints: Iterable[AllowedEndpoint]) -> str:
    return ", ".join(str(e) for e in sorted(set(endpoints)))


def destroy(name: SandboxName, *, discard: bool, progress: Progress) -> None:
    """Check all owned work before fetching or deleting. Never remove a mounted Worktree."""
    gateway = openshell_gateway.ensure_running(progress)
    sandbox = openshell.find_sandbox(gateway, name)
    paths = _paths(name)
    selection = repositories.recorded(paths) if paths.repositories.is_file() else None
    owned = selection.worktrees if selection else ()
    if sandbox is None and not owned:
        raise ZepDevError(f"No Sandbox {name}")
    if not discard and selection is None:
        raise ZepDevError(
            f"Cannot read recorded repositories: missing {paths.repositories}"
        )
    for tree in owned:
        worktrees.check_before_destruction(tree, discard=discard)
    # The Sandbox may already be absent after a failed creation or partial cleanup.
    if sandbox is not None:
        if not discard and selection and selection.clones:
            if sandbox.phase != "Ready":
                raise ZepDevError(
                    f"Sandbox {name} is {sandbox.phase}, not Ready; start it with: "
                    f"{shlex.join(gateway.command('sandbox', 'start', name))}"
                    f" or delete without fetching: zep-dev sandbox destroy {name} --discard"
                )
            _write_ssh_config(gateway, paths, name)
            _fetch_before_destruction(paths, name, selection.clones, progress)
        progress(f"Deleting Sandbox {name}")
        openshell.delete_sandbox(gateway, name)
    for tree in owned:
        progress(f"Cleaning up Worktree {tree.directory}")
        worktrees.remove(tree, discard=discard)
    if paths.directory.exists():
        shutil.rmtree(paths.directory)
