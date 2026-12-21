import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.git import commit_all, git, init_repository, refs
from tests.support.openshell import (
    IMAGE,
    SANDBOX,
    FakeOpenShell,
    sandbox_repository_for,
)
from tests.support.replace import replace
from zep_dev.agent_sandboxes import lifecycle, repositories
from zep_dev.agent_sandboxes.openshell import (
    Gateway,
    OpenShellSandbox,
    SandboxReport,
    wait_for_vm_startup,
)
from zep_dev.agent_sandboxes.openshell_gateway import Progress
from zep_dev.agent_sandboxes.providers import GITHUB, NEXUS
from zep_dev.agent_sandboxes.spec import (
    AllowedEndpoint,
    Bind,
    RepositorySelection,
    SandboxName,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    VmStartupStatus,
    sandbox_host_paths,
    sandbox_name,
)
from zep_dev.errors import ZepDevError

HCS = sandbox_name("hcs")
GITHUB_PROVIDER = GITHUB.profile()[0]
NEXUS_PROVIDER = NEXUS.profile()[0]
OURS = {GITHUB_PROVIDER, NEXUS_PROVIDER}


def ignore(message: str) -> None:
    pass


def create(
    *clone_paths: Path,
    binds: tuple[Path, ...] = (),
    worktrees: tuple[Path, ...] = (),
    mounts: tuple[str, ...] = (),
    name: SandboxName = HCS,
    enter: bool = False,
    progress: Progress = ignore,
) -> None:
    lifecycle.create(
        name,
        clone_paths,
        bind_paths=binds,
        worktree_paths=worktrees,
        mounts=mounts,
        vm_memory=VmMemory(gib=8),
        image=IMAGE.ref,
        enter=enter,
        progress=progress,
    )


@pytest.fixture
def replaced(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The arguments of each process zep-dev would have replaced itself with."""
    calls: list[list[str]] = []

    def replace_process(path: str, arguments: list[str]) -> None:
        calls.append(arguments)
        raise SystemExit(0)

    monkeypatch.setattr(lifecycle, "replace_process", replace_process)
    return calls


def test_create_runs_its_steps_in_order(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.providers |= OURS

    create()

    assert fake_openshell.created[HCS].agent_directory is None
    assert not sandbox_host_paths(os.environ, HCS).agents.exists()
    assert fake_openshell.operations() == [
        "gateway",
        "find",
        "create",
        "wait-ready",
        "wait-vm",
    ]


def test_create_reports_each_step(
    fake_openshell: FakeOpenShell, maven_settings: Path
) -> None:
    fake_openshell.providers.add(GITHUB_PROVIDER)
    messages: list[str] = []

    create(progress=messages.append)

    assert messages == [
        "Creating Sandbox hcs",
        f"  creating the Nexus OpenShell provider {NEXUS_PROVIDER}",
        "    from ~/.m2/settings.xml (zepben-maven)",
        "  creating the OpenShell sandbox",
        "  waiting for the Sandbox to be ready",
        "  waiting for the VM",
        "Sandbox hcs ready",
    ]


def test_create_reports_credential_variable_names_without_their_values(
    fake_openshell: FakeOpenShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    monkeypatch.setenv("NEXUS_USERNAME", "private-user")
    monkeypatch.setenv("NEXUS_PASSWORD", "private-password")
    messages: list[str] = []

    create(progress=messages.append)

    assert "    from GITHUB_TOKEN" in messages
    assert "    from NEXUS_USERNAME and NEXUS_PASSWORD" in messages
    for secret in ("ghp_secret", "private-user", "private-password"):
        assert secret not in "\n".join(messages)


def test_create_pins_the_sandbox_to_the_image_its_ref_names_now(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS

    create()

    assert fake_openshell.created[HCS].spec.image == IMAGE


def test_create_refuses_an_existing_sandbox_before_changing_anything(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Ready")

    with pytest.raises(ZepDevError, match="destroy it first"):
        create()

    assert fake_openshell.operations() == ["gateway", "find"]


def test_create_reports_all_missing_credentials_before_creating_any_provider(
    fake_openshell: FakeOpenShell,
) -> None:
    with pytest.raises(ZepDevError) as error:
        create()

    message = str(error.value)
    assert "GITHUB_TOKEN" in message and "ghcr.io" in message
    assert "NEXUS_USERNAME and NEXUS_PASSWORD" in message
    assert ".m2/settings.xml" in message and "zepben-maven" in message
    assert fake_openshell.operations() == ["gateway", "find"]


def test_create_does_not_provision_github_when_nexus_credentials_are_missing(
    fake_openshell: FakeOpenShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    with pytest.raises(ZepDevError, match="NEXUS_USERNAME") as error:
        create()

    assert "ghp_secret" not in str(error.value)
    assert fake_openshell.operations() == ["gateway", "find"]


def test_missing_providers_use_the_host_registry_login_and_maven_server_before_creation(
    fake_openshell: FakeOpenShell, podman_auth: Path, maven_settings: Path
) -> None:
    messages: list[str] = []
    create(progress=messages.append)

    assert "    from ~/.config/containers/auth.json (ghcr.io)" in messages
    assert "    from ~/.m2/settings.xml (zepben-maven)" in messages
    assert "secret" not in "\n".join(messages)
    assert fake_openshell.credentials == {
        GITHUB_PROVIDER: {"GITHUB_TOKEN": "ghp_secret"},
        NEXUS_PROVIDER: {"NEXUS_USERNAME": "user", "NEXUS_PASSWORD": "secret"},
    }
    assert fake_openshell.operations() == [
        "gateway",
        "find",
        "profiles",
        "create-provider",
        "create-provider",
        "create",
        "wait-ready",
        "wait-vm",
    ]


def test_existing_providers_ignore_incomplete_environment_and_invalid_files(
    fake_openshell: FakeOpenShell,
    monkeypatch: pytest.MonkeyPatch,
    isolated_home: Path,
) -> None:
    fake_openshell.providers |= OURS
    monkeypatch.setenv("NEXUS_USERNAME", "user")
    auth = isolated_home / ".config/containers/auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text("invalid")

    create()

    assert fake_openshell.credentials == {}


def test_create_attaches_the_current_zep_dev_providers_and_the_developers_own(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS | {"zep-dev-github-00000000", "litellm"}

    create()

    assert fake_openshell.created[HCS].providers == (
        GITHUB_PROVIDER,
        NEXUS_PROVIDER,
        "litellm",
    )


def test_create_attaches_the_allowed_endpoints_only_while_there_are_any(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS
    create(name=sandbox_name("ewb"))
    fake_openshell.providers.add("zep-dev-allowed-endpoints")

    create()

    assert "zep-dev-allowed-endpoints" not in fake_openshell.created["ewb"].providers
    assert fake_openshell.created[HCS].providers == (
        GITHUB_PROVIDER,
        NEXUS_PROVIDER,
        "zep-dev-allowed-endpoints",
    )


def test_endpoint_changes_report_what_changed_and_that_the_gateway_keeps_them(
    fake_openshell: FakeOpenShell,
) -> None:
    messages: list[str] = []
    foo, bar = AllowedEndpoint("foo.example", 443), AllowedEndpoint("bar.example", 443)
    lifecycle.allow_endpoints([foo], ignore)

    lifecycle.allow_endpoints([foo, bar], messages.append)
    lifecycle.remove_endpoints(
        [bar, AllowedEndpoint("typo.example", 443)], messages.append
    )

    assert messages == [
        "Allowed for every Sandbox until the gateway is recreated: bar.example:443",
        "Already allowed: foo.example:443",
        "No longer allowed: bar.example:443",
        "Not listed: typo.example:443",
    ]
    assert lifecycle.list_allowed_endpoints(ignore) == [foo]


def test_create_applies_the_sandbox_policy(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.providers |= OURS

    create()

    assert "/var/lib/zep-dev/vm-memory" in fake_openshell.created[HCS].policy


def test_vm_failure_is_reported_with_the_vm_log(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.providers |= OURS
    fake_openshell.vm_startup_status = VmFailed("podman machine init")

    with pytest.raises(ZepDevError, match=r"podman machine init failed; see .*vm\.log"):
        create()


def test_destroy_after_vm_failure_needs_no_discard_when_no_repositories_were_selected(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS
    fake_openshell.vm_startup_status = VmFailed("podman machine init")
    with pytest.raises(ZepDevError, match="podman machine init failed"):
        create()

    lifecycle.destroy(HCS, discard=False, progress=ignore)
    assert HCS not in fake_openshell.sandboxes


def test_vm_not_ready_in_time_is_reported(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.providers |= OURS
    fake_openshell.vm_startup_status = VmStarting()

    with pytest.raises(ZepDevError, match="not ready after 10 minutes"):
        create()


def test_describe_shows_the_spec_the_vm_and_kind_nodes(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS
    create()
    fake_openshell.report_output = SandboxReport(
        environment={
            "ZEP_DEV_VM_MEMORY_MIB": "8192",
            "ZEP_DEV_IMAGE": "localhost/zep-dev-sandbox:1",
            "ZEP_DEV_IMAGE_ID": IMAGE.id,
            "ZEP_DEV_STATE_DIR": "/home/dev/.local/state/zep-dev",
        },
        vm=VmReady(),
        kind_nodes=["zep-dev-hcs-control-plane Up 2 hours"],
    )

    assert lifecycle.describe(HCS, ignore).splitlines() == [
        "Sandbox:    hcs",
        "Phase:      Ready",
        "Selected:   -",
        "VM memory:  8 GiB",
        "Image:      localhost/zep-dev-sandbox:1 (5a5a5a5a5a5a)",
        "VM:         ready",
        "Kind nodes: zep-dev-hcs-control-plane Up 2 hours",
    ]


def test_describe_of_a_stopped_sandbox_does_not_run_anything_in_it(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS
    create()
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Stopped")

    assert lifecycle.describe(HCS, ignore).splitlines() == [
        "Sandbox:    hcs",
        "Phase:      Stopped",
        "Selected:   -",
    ]
    assert "report" not in fake_openshell.operations()


@pytest.mark.parametrize(
    "command",
    [
        lambda name: lifecycle.describe(name, ignore),
        lambda name: lifecycle.destroy(name, discard=False, progress=ignore),
        lambda name: lifecycle.denials(name, follow=False, progress=ignore),
    ],
    ids=["describe", "destroy", "denials"],
)
def test_commands_on_a_missing_sandbox_are_refused(
    fake_openshell: FakeOpenShell, command: Callable[[SandboxName], object]
) -> None:
    with pytest.raises(ZepDevError, match="No Sandbox hcs"):
        command(HCS)


def test_destroy_deletes_without_confirmation(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.providers |= OURS
    create()

    lifecycle.destroy(HCS, discard=False, progress=ignore)

    assert fake_openshell.sandboxes == {}


# Sandbox repositories, with FakeOpenShell and real git on both sides.


def test_create_checks_the_repositories_before_creating_the_sandbox(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS
    git("switch", "-q", "--detach", cwd=host_repository)

    with pytest.raises(ZepDevError, match="check out a branch first"):
        create(host_repository, name=SANDBOX)

    assert "create" not in fake_openshell.operations()


def _another_repository(path: Path) -> Path:
    repository = init_repository(path)
    git("config", "user.name", "Test", cwd=repository)
    git("config", "user.email", "test@example.org", cwd=repository)
    commit_all(repository, "Initial")
    return repository


@pytest.mark.parametrize(
    "collision", ["same-repository", "second-worktree", "same-name"]
)
def test_create_requires_unique_sandbox_repository_names(
    fake_openshell: FakeOpenShell, host_repository: Path, tmp_path: Path, collision: str
) -> None:
    fake_openshell.providers |= OURS
    other = host_repository
    if collision == "second-worktree":
        other = tmp_path / "hcs-feature"
        git("worktree", "add", "-q", "-b", "feature", str(other), cwd=host_repository)
    elif collision == "same-name":
        other = _another_repository(tmp_path / "other" / host_repository.name)

    with pytest.raises(
        ZepDevError, match="the Sandbox repository name hosting-capacity-service"
    ):
        create(host_repository, other, name=SANDBOX)

    assert "create" not in fake_openshell.operations()


def test_create_clones_each_repository_once_the_vm_is_ready(
    fake_openshell: FakeOpenShell, sandbox_home: Path, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS

    messages: list[str] = []
    create(host_repository, name=SANDBOX, progress=messages.append)

    assert f"  cloning {host_repository.name}" in messages
    assert messages[-1] == f"Sandbox {SANDBOX} ready"
    operations = fake_openshell.operations()
    assert operations.index("wait-vm") < operations.index("ssh-config")
    assert git(
        "rev-parse", "HEAD", cwd=sandbox_repository_for(sandbox_home, host_repository)
    ) == git("rev-parse", "HEAD", cwd=host_repository)
    paths = sandbox_host_paths(os.environ, SANDBOX)
    assert paths.ssh_config.read_text().startswith(f"Host openshell-{SANDBOX}.default")
    assert repositories.recorded(paths).clones == (
        (host_repository / ".git").resolve(),
    )


def test_create_refuses_an_unborn_branch_before_provisioning(
    fake_openshell: FakeOpenShell, tmp_path: Path
) -> None:
    repository = init_repository(tmp_path / "empty")
    with pytest.raises(ZepDevError, match="branch has no commit"):
        create(repository)
    assert "create" not in fake_openshell.operations()


def test_clone_uses_the_branch_selected_before_vm_startup(
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    host_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_openshell.providers |= OURS

    def switch_branch(gateway: Gateway, name: SandboxName) -> VmStartupStatus:
        git("switch", "-q", "-c", "other", cwd=host_repository)
        return fake_openshell.wait_for_vm_startup(gateway, name)

    replace(monkeypatch, wait_for_vm_startup)(switch_branch)
    create(host_repository, name=SANDBOX)
    assert git("branch", "--show-current", cwd=host_repository) == "other"
    tree = sandbox_repository_for(sandbox_home, host_repository)
    assert git("branch", "--show-current", cwd=tree) == "will-auth"


def test_failed_clone_preserves_the_selection_attempts_the_others_and_blocks_destruction(
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    host_repository: Path,
    tmp_path: Path,
    replaced: list[list[str]],
) -> None:
    fake_openshell.providers |= OURS
    other = _another_repository(tmp_path / "energy-workbench-server")
    git("remote", "add", SANDBOX, "https://example.org/ewb.git", cwd=other)

    messages: list[str] = []
    with pytest.raises(
        ZepDevError,
        match="failed to clone energy-workbench-server",
    ):
        create(
            other, host_repository, name=SANDBOX, enter=True, progress=messages.append
        )

    assert f"Sandbox {SANDBOX} ready" not in messages

    assert SANDBOX in fake_openshell.sandboxes
    assert sandbox_repository_for(sandbox_home, host_repository).is_dir()
    assert replaced == []
    paths = sandbox_host_paths(os.environ, SANDBOX)
    assert repositories.recorded(paths).clones == (
        other / ".git",
        host_repository / ".git",
    )
    git("remote", "remove", SANDBOX, cwd=other)
    with pytest.raises(ZepDevError, match="checks before destruction failed"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)
    assert SANDBOX in fake_openshell.sandboxes


def test_create_with_enter_opens_a_shell_in_the_selected_sandbox_repository(
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    host_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    replaced: list[list[str]],
) -> None:
    fake_openshell.providers |= OURS
    monkeypatch.chdir(host_repository)

    with pytest.raises(SystemExit):
        create(Path("."), name=SANDBOX, enter=True)

    assert fake_openshell.operations().count("gateway") == 1
    [arguments] = replaced
    assert arguments[-1] == "/home/dev/git/hosting-capacity-service"


def test_create_removes_a_stale_operational_directory(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS
    stale = sandbox_host_paths(os.environ, HCS).directory / "repositories"
    stale.parent.mkdir(parents=True)
    stale.write_text("/home/u/git/gone/.git\n")

    create()

    assert repositories.recorded(
        sandbox_host_paths(os.environ, HCS)
    ) == RepositorySelection(clones=(), binds=())


def test_create_refuses_a_symlinked_operational_directory(
    fake_openshell: FakeOpenShell, tmp_path: Path
) -> None:
    fake_openshell.providers |= OURS
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep").write_text("keep")
    directory = sandbox_host_paths(os.environ, HCS).directory
    directory.parent.mkdir(parents=True)
    directory.symlink_to(target)

    with pytest.raises(ZepDevError, match="operational directory is a symlink"):
        create()

    assert (target / "keep").exists()
    assert "create" not in fake_openshell.operations()


@pytest.fixture
def cloned(
    fake_openshell: FakeOpenShell, sandbox_home: Path, host_repository: Path
) -> Path:
    """Sandbox hcs-auth, with the Host repository cloned."""
    fake_openshell.providers |= OURS
    create(host_repository, name=SANDBOX)
    return host_repository


def test_destroy_fetches_branches_without_removing_individual_sandbox_repositories(
    fake_openshell: FakeOpenShell, sandbox_home: Path, cloned: Path
) -> None:
    tree = sandbox_repository_for(sandbox_home, cloned)
    (tree / "auth.py").write_text("changed")
    head = commit_all(tree, "Agent work")

    lifecycle.destroy(SANDBOX, discard=False, progress=ignore)

    assert refs(cloned)[f"refs/remotes/{SANDBOX}/will-auth"] == head
    assert tree.exists()  # FakeOpenShell only records deletion of the Sandbox.
    assert fake_openshell.sandboxes == {}
    assert not sandbox_host_paths(os.environ, SANDBOX).directory.exists()
    assert git("remote", cwd=cloned).splitlines() == [SANDBOX, "origin"]


def test_a_failed_fetch_stops_destroy(
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    cloned: Path,
    fail_fetches: Callable[[], None],
) -> None:
    fail_fetches()

    with pytest.raises(ZepDevError, match=f"git fetch {SANDBOX} failed"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)

    assert SANDBOX in fake_openshell.sandboxes
    assert sandbox_repository_for(sandbox_home, cloned).is_dir()


def test_destroy_of_a_stopped_sandbox_with_selected_repositories_points_to_discard(
    fake_openshell: FakeOpenShell, cloned: Path
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")

    with pytest.raises(ZepDevError, match="is Stopped, not Ready; .* --discard"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)

    assert SANDBOX in fake_openshell.sandboxes


def test_destroy_discard_deletes_without_fetching(
    fake_openshell: FakeOpenShell, cloned: Path
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")
    before = refs(cloned)

    lifecycle.destroy(SANDBOX, discard=True, progress=ignore)

    assert fake_openshell.sandboxes == {}
    assert refs(cloned) == before


def test_missing_host_repository_stops_destroy(
    fake_openshell: FakeOpenShell, cloned: Path
) -> None:
    cloned.rename(cloned.with_name("moved"))
    messages: list[str] = []
    with pytest.raises(ZepDevError, match="checks before destruction failed"):
        lifecycle.destroy(SANDBOX, discard=False, progress=messages.append)
    assert "no longer exists" in messages[0]
    assert SANDBOX in fake_openshell.sandboxes


def test_destroy_requires_explicit_discard_when_the_selection_is_unknown(
    fake_openshell: FakeOpenShell, cloned: Path
) -> None:
    sandbox_host_paths(os.environ, SANDBOX).repositories.unlink()
    fake_openshell.report_output = SandboxReport(
        fake_openshell.created[SANDBOX].spec.environment(), VmReady(), []
    )
    assert "unknown (missing repositories file)" in lifecycle.describe(SANDBOX, ignore)
    with pytest.raises(ZepDevError, match="Cannot read recorded repositories"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)
    assert SANDBOX in fake_openshell.sandboxes
    lifecycle.destroy(SANDBOX, discard=True, progress=ignore)
    assert SANDBOX not in fake_openshell.sandboxes


@pytest.fixture
def two_repositories(
    fake_openshell: FakeOpenShell, sandbox_home: Path, host_repository: Path
) -> tuple[Path, Path]:
    fake_openshell.providers |= OURS
    other = _another_repository(host_repository.parent / "other")
    create(host_repository, other, name=SANDBOX)
    return host_repository, other


@pytest.mark.parametrize("unfinished", [1, 2], ids=["second-only", "both"])
def test_all_selected_repositories_are_checked_before_any_fetch(
    unfinished: int,
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    two_repositories: tuple[Path, Path],
) -> None:
    host, other = two_repositories
    first = sandbox_repository_for(sandbox_home, host)
    second = sandbox_repository_for(sandbox_home, other)
    commit_all(first, "New commit")
    before = refs(host)
    (second / "unfinished").touch()
    if unfinished == 2:
        (first / "unfinished").touch()
    messages: list[str] = []
    with pytest.raises(ZepDevError, match="The Sandbox was not deleted"):
        lifecycle.destroy(SANDBOX, discard=False, progress=messages.append)
    assert len(messages) == unfinished
    assert all("uncommitted changes" in message for message in messages)
    assert refs(host) == before
    assert first.exists() and second.exists()
    assert SANDBOX in fake_openshell.sandboxes
    assert (
        len(repositories.recorded(sandbox_host_paths(os.environ, SANDBOX)).clones) == 2
    )


def test_shell_explains_how_to_start_a_stopped_sandbox(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")

    with pytest.raises(
        ZepDevError,
        match=f"is Stopped, not Ready; .* -g zep-dev --workspace default sandbox start {SANDBOX}$",
    ):
        lifecycle.shell(SANDBOX, ignore)


def test_describe_shows_both_repository_paths_for_each_selected_repository(
    fake_openshell: FakeOpenShell, cloned: Path
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")

    assert lifecycle.describe(SANDBOX, ignore).splitlines()[2] == (
        "Selected:   clone /home/dev/git/hosting-capacity-service"
        f" from {(cloned / '.git').resolve()}"
    )


@pytest.mark.parametrize(
    ("inside", "start"),
    [(True, "/home/dev/git/hosting-capacity-service"), (False, "/home/dev")],
    ids=["selected-repository", "elsewhere"],
)
def test_shell_starts_in_the_selected_sandbox_repository_or_home(
    fake_openshell: FakeOpenShell,
    cloned: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replaced: list[list[str]],
    inside: bool,
    start: str,
) -> None:
    (cloned / "src").mkdir()
    monkeypatch.chdir(cloned / "src" if inside else tmp_path)

    with pytest.raises(SystemExit):
        lifecycle.shell(SANDBOX, ignore)

    [arguments] = replaced
    assert arguments[:3] == ["/fake/openshell/bin/openshell", "-g", "zep-dev"]
    assert arguments[-1] == start


def test_a_later_fetch_failure_preserves_all_sandbox_repositories_and_the_selection(
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    two_repositories: tuple[Path, Path],
) -> None:
    host, other = two_repositories
    first = sandbox_repository_for(sandbox_home, host)
    second = sandbox_repository_for(sandbox_home, other)
    head = commit_all(first, "New work")
    # Both repositories pass the checks but Git refuses the second fetch.
    git("config", "protocol.file.allow", "never", cwd=other)
    with pytest.raises(ZepDevError, match="git fetch hcs-auth failed"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)
    assert refs(host)[f"refs/remotes/{SANDBOX}/will-auth"] == head
    assert first.exists() and second.exists()
    assert SANDBOX in fake_openshell.sandboxes
    assert repositories.recorded(sandbox_host_paths(os.environ, SANDBOX)).clones == (
        host / ".git",
        other / ".git",
    )
    git("config", "--unset", "protocol.file.allow", cwd=other)
    lifecycle.destroy(SANDBOX, discard=False, progress=ignore)
    assert SANDBOX not in fake_openshell.sandboxes


def test_unavailable_podman_is_not_a_ready_vm_with_no_nodes(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS
    create()
    env = fake_openshell.created[HCS].spec.environment()
    fake_openshell.report_output = SandboxReport(env, VmReady(), None)
    assert lifecycle.describe(HCS, ignore).splitlines()[-2:] == [
        "VM:         Podman unavailable",
        "Kind nodes: unknown",
    ]
    fake_openshell.report_output = SandboxReport(env, VmReady(), [])
    assert lifecycle.describe(HCS, ignore).splitlines()[-2:] == [
        "VM:         ready",
        "Kind nodes: -",
    ]


def test_bind_only_needs_no_clone_or_fetch_even_when_stopped(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS
    config = host_repository / ".git/config"
    before = config.read_bytes()
    create(binds=(host_repository,))

    assert fake_openshell.created[HCS].binds == (Bind(host_repository),)
    assert config.read_bytes() == before
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Stopped")
    assert (
        f"Selected:   bind {host_repository}"
        in lifecycle.describe(HCS, ignore).splitlines()
    )
    lifecycle.destroy(HCS, discard=False, progress=ignore)
    assert "ssh-config" not in fake_openshell.operations()
    assert HCS not in fake_openshell.sandboxes
    assert config.read_bytes() == before


def test_mixed_selection_recovers_only_clones(
    fake_openshell: FakeOpenShell, host_repository: Path, sandbox_home: Path
) -> None:
    fake_openshell.providers |= OURS
    bound = init_repository(host_repository.parent / "bound")
    create(host_repository, binds=(bound,), name=SANDBOX)
    assert repositories.recorded(
        sandbox_host_paths(os.environ, SANDBOX)
    ) == RepositorySelection(clones=(host_repository / ".git",), binds=(bound,))
    head = commit_all(
        sandbox_repository_for(sandbox_home, host_repository), "Agent change"
    )
    lifecycle.destroy(SANDBOX, discard=False, progress=ignore)
    assert refs(host_repository)[f"refs/remotes/{SANDBOX}/will-auth"] == head
    assert git("remote", cwd=bound) == ""


def test_shell_preserves_the_current_directory_inside_each_bind(
    fake_openshell: FakeOpenShell,
    host_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replaced: list[list[str]],
) -> None:
    fake_openshell.providers |= OURS
    projects = host_repository.parent
    worktmp = tmp_path / "worktmp"
    worktmp.mkdir()
    create(binds=(host_repository, projects, worktmp))
    assert fake_openshell.created[HCS].binds == (Bind(projects), Bind(worktmp))

    experiment = worktmp / "experiment"
    experiment.mkdir()
    for directory in (projects, host_repository, experiment, tmp_path):
        monkeypatch.chdir(directory)
        with pytest.raises(SystemExit):
            lifecycle.shell(HCS, ignore)
    assert [args[-1] for args in replaced] == [
        str(projects),
        str(host_repository),
        str(experiment),
        "/home/dev",
    ]
    lifecycle.destroy(HCS, discard=False, progress=ignore)
    assert experiment.is_dir() and host_repository.is_dir()


def test_bind_may_share_a_name_with_a_clone(
    fake_openshell: FakeOpenShell,
    host_repository: Path,
    tmp_path: Path,
    sandbox_home: Path,
) -> None:
    fake_openshell.providers |= OURS
    other = init_repository(tmp_path / "other" / host_repository.name)
    create(host_repository, binds=(other,))
    assert fake_openshell.created[HCS].binds == (Bind(other),)


def test_bind_cannot_share_its_git_directory_with_a_worktree(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    with pytest.raises(ZepDevError, match="overlaps"):
        create(binds=(host_repository,), worktrees=(host_repository,))
    assert "refs/heads/hcs" not in refs(host_repository)
    assert "create" not in fake_openshell.operations()


def test_creating_a_worktree_does_not_require_a_git_identity(
    fake_openshell: FakeOpenShell, tmp_path: Path
) -> None:
    repository = init_repository(tmp_path / "project")
    head = commit_all(repository, "Initial")
    fake_openshell.providers |= OURS

    create(worktrees=(repository,))

    [tree] = fake_openshell.created[HCS].worktrees
    assert git("branch", "--show-current", cwd=tree.directory) == HCS
    assert git("rev-parse", "HEAD", cwd=tree.directory) == head


def test_worktree_is_recorded_before_provisioning_and_cleanup_can_resume(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS
    fake_openshell.fail_at = "create"
    with pytest.raises(RuntimeError, match="create failed"):
        create(worktrees=(host_repository,))
    paths = sandbox_host_paths(os.environ, HCS)
    [tree] = repositories.recorded(paths).worktrees
    assert tree.directory.is_dir()
    with pytest.raises(ZepDevError, match="outstanding Worktree cleanup"):
        create()
    lifecycle.destroy(HCS, discard=False, progress=ignore)
    assert not tree.directory.exists() and not paths.directory.exists()
    assert "refs/heads/hcs" in refs(host_repository)


def test_preflight_does_not_create_the_first_worktree_when_a_later_input_is_invalid(
    fake_openshell: FakeOpenShell, host_repository: Path, tmp_path: Path
) -> None:
    with pytest.raises(ZepDevError, match="not a git working tree"):
        create(worktrees=(host_repository, tmp_path / "absent"))
    assert "refs/heads/hcs" not in refs(host_repository)
    assert not (host_repository.parent / "worktrees").exists()
    assert "create" not in fake_openshell.operations()


@pytest.mark.parametrize("mode", ["clone", "worktree"])
def test_worktrees_share_the_repository_namespace(
    fake_openshell: FakeOpenShell, host_repository: Path, mode: str
) -> None:
    with pytest.raises(ZepDevError, match="more than once"):
        create(
            *((host_repository,) if mode == "clone" else ()),
            worktrees=(host_repository,) * (2 if mode == "worktree" else 1),
        )
    assert "refs/heads/hcs" not in refs(host_repository)


def test_shell_and_describe_use_the_managed_worktree_for_the_selected_host_repository(
    fake_openshell: FakeOpenShell,
    host_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    replaced: list[list[str]],
) -> None:
    fake_openshell.providers |= OURS
    create(worktrees=(host_repository,))
    created = fake_openshell.created[HCS]
    [tree] = created.worktrees
    assert str(tree.common_dir) in created.policy
    assert str(host_repository / "README.md") not in created.policy
    for directory in (host_repository, tree.directory):
        monkeypatch.chdir(directory)
        with pytest.raises(SystemExit):
            lifecycle.shell(HCS, ignore)
        assert replaced[-1][-1] == f"/home/dev/git/{host_repository.name}"
    monkeypatch.chdir(host_repository)
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Stopped")
    assert (
        f"worktree /home/dev/git/{host_repository.name} from {tree.directory}"
        in lifecycle.describe(HCS, ignore)
    )
    lifecycle.destroy(HCS, discard=False, progress=ignore)
    assert not tree.directory.exists()


def test_dirty_worktree_blocks_clone_fetch_and_sandbox_deletion(
    fake_openshell: FakeOpenShell, host_repository: Path, sandbox_home: Path
) -> None:
    fake_openshell.providers |= OURS
    other = _another_repository(host_repository.parent / "other")
    bound = init_repository(host_repository.parent / "bound")
    create(host_repository, binds=(bound,), worktrees=(other,), name=SANDBOX)
    [tree] = fake_openshell.created[SANDBOX].worktrees
    commit_all(sandbox_repository_for(sandbox_home, host_repository), "Agent change")
    before = refs(host_repository)
    (tree.directory / "dirty").touch()
    with pytest.raises(ZepDevError, match="uncommitted"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)
    assert refs(host_repository) == before
    assert "delete" not in fake_openshell.operations()
    lifecycle.destroy(SANDBOX, discard=True, progress=ignore)
    assert not tree.directory.exists()
    assert bound.is_dir() and refs(host_repository) == before


def test_failed_sandbox_deletion_keeps_managed_worktrees(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS
    create(worktrees=(host_repository,))
    [tree] = fake_openshell.created[HCS].worktrees
    fake_openshell.fail_at = "delete"
    with pytest.raises(RuntimeError, match="delete failed"):
        lifecycle.destroy(HCS, discard=True, progress=ignore)
    assert tree.directory.exists()
    assert tree.lock_reason in git(
        "worktree", "list", "--porcelain", cwd=host_repository
    )


def test_destroy_retries_partial_worktree_cleanup_after_sandbox_deletion(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS
    other = _another_repository(host_repository.parent / "other")
    create(worktrees=(host_repository, other))
    first, second = fake_openshell.created[HCS].worktrees

    def edit_before_removal(message: str) -> None:
        if "delete" in fake_openshell.operations():
            (second.directory / "late-edit").touch()

    with pytest.raises(ZepDevError, match="uncommitted"):
        lifecycle.destroy(HCS, discard=False, progress=edit_before_removal)
    assert HCS not in fake_openshell.sandboxes
    assert not first.directory.exists() and second.directory.is_dir()
    lifecycle.destroy(HCS, discard=True, progress=ignore)
    assert fake_openshell.operations().count("delete") == 1
    assert not second.directory.exists()


def test_create_mounts_the_standard_and_ad_hoc_mounts_read_only(
    fake_openshell: FakeOpenShell, isolated_home: Path, sandboxes_config: Path
) -> None:
    fake_openshell.providers |= OURS
    for name in ("scripts", "notes"):
        (isolated_home / name).mkdir()
    sandboxes_config.write_text("mounts: [~/scripts]\n")
    messages: list[str] = []

    create(mounts=("~/notes",), progress=messages.append)

    assert {
        (mount.source, str(mount.target))
        for mount in fake_openshell.created[HCS].mounts
    } == {
        (isolated_home / "scripts", "/home/dev/scripts"),
        (isolated_home / "notes", "/home/dev/notes"),
    }
    assert (
        f"    mounting {isolated_home / 'notes'} read-only at /home/dev/notes"
        in messages
    )


def test_create_refuses_a_bad_mount_before_creating_anything(
    fake_openshell: FakeOpenShell, sandboxes_config: Path
) -> None:
    sandboxes_config.write_text("mounts: [~/missing]\n")
    with pytest.raises(ZepDevError, match="Cannot mount"):
        create()
    assert "create" not in fake_openshell.operations()


def test_create_mounts_the_snapshots_and_destroy_preserves_the_host_agents(
    fake_openshell: FakeOpenShell, isolated_home: Path, sandboxes_config: Path
) -> None:
    fake_openshell.providers |= OURS
    source = isolated_home / "client"
    source.write_bytes(b"original")
    source.chmod(0o755)
    (isolated_home / "notes").mkdir()
    sandboxes_config.write_text(
        "agents: {first: ~/client, second: ~/client}\nmounts: [~/notes]\n"
    )
    create()
    sandbox = fake_openshell.created[HCS]
    assert len(sandbox.mounts) == 1
    directory = sandbox.agent_directory
    assert directory == sandbox_host_paths(os.environ, HCS).agents
    assert {p.name for p in directory.iterdir()} == {"first", "second"}
    sandboxes_config.write_text("agents: {missing: ~/gone}\n")
    lifecycle.destroy(HCS, discard=False, progress=ignore)
    assert not directory.exists()
    assert source.read_bytes() == b"original"


def test_an_unavailable_agent_fails_preflight_before_provisioning(
    fake_openshell: FakeOpenShell, sandboxes_config: Path
) -> None:
    sandboxes_config.write_text("agents: {claude: ~/missing}\n")
    with pytest.raises(ZepDevError, match="claude.*missing.*sandboxes.yaml"):
        create()
    assert not sandbox_host_paths(os.environ, HCS).directory.exists()
    assert fake_openshell.operations() == ["gateway", "find"]


def test_failed_agent_copy_does_not_record_or_create_worktrees(
    fake_openshell: FakeOpenShell,
    sandboxes_config: Path,
    host_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_openshell.providers |= OURS
    sandboxes_config.write_text("agents: {client: /usr/bin/true}\n")

    def fail_copy(*args: object) -> None:
        raise ZepDevError("copy failed")

    monkeypatch.setattr(lifecycle, "snapshot_agents", fail_copy)
    with pytest.raises(ZepDevError, match="copy failed"):
        create(worktrees=(host_repository,))
    assert not sandbox_host_paths(os.environ, HCS).repositories.exists()
    assert not (host_repository.parent / "worktrees").exists()
    assert "create" not in fake_openshell.operations()
