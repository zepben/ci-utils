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
from zep_dev.agent_sandboxes import lifecycle, repositories
from zep_dev.agent_sandboxes.openshell import OpenShellSandbox, SandboxReport
from zep_dev.agent_sandboxes.providers import GITHUB, NEXUS
from zep_dev.agent_sandboxes.spec import (
    SandboxName,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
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
    *link_paths: Path,
    name: SandboxName = HCS,
    enter: bool = False,
    progress: lifecycle.Progress = ignore,
) -> None:
    lifecycle.create(
        name,
        link_paths,
        vm_memory=VmMemory(gib=8),
        image="localhost/zep-dev-sandbox:1",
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


def test_create_applies_the_sandbox_policy(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.providers |= OURS

    create()

    assert "/var/lib/zep-dev/vm-memory" in fake_openshell.created[HCS].policy


def test_vm_failure_is_reported_with_the_vm_log(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.providers |= OURS
    fake_openshell.vm_startup_status = VmFailed("podman machine init")

    with pytest.raises(ZepDevError, match=r"podman machine init failed; see .*vm\.log"):
        create()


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

    assert lifecycle.describe(HCS).splitlines() == [
        "Sandbox:    hcs",
        "Phase:      Ready",
        "Linked:     -",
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

    assert lifecycle.describe(HCS).splitlines() == [
        "Sandbox:    hcs",
        "Phase:      Stopped",
        "Linked:     -",
    ]
    assert "report" not in fake_openshell.operations()


@pytest.mark.parametrize(
    "command",
    [
        lifecycle.describe,
        lambda name: lifecycle.destroy(name, discard=False, progress=ignore),
        lambda name: lifecycle.denials(name, follow=False),
        lambda name: lifecycle.link(name, [Path(".")], ignore),
        lambda name: lifecycle.unlink(name, [Path(".")], ignore),
    ],
    ids=["describe", "destroy", "denials", "link", "unlink"],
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


# Linked repositories, with FakeOpenShell and real git on both sides.


def test_create_checks_the_repositories_before_creating_the_sandbox(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS
    git("switch", "-q", "--detach", cwd=host_repository)

    with pytest.raises(ZepDevError, match="check out a branch first"):
        create(host_repository, name=SANDBOX)

    assert "create" not in fake_openshell.operations()


def test_create_refuses_the_same_host_repository_twice(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS

    with pytest.raises(
        ZepDevError, match="the Sandbox repository name hosting-capacity-service"
    ):
        create(host_repository, host_repository / ".", name=SANDBOX)

    assert "create" not in fake_openshell.operations()


def test_create_links_each_repository_once_the_vm_is_ready(
    fake_openshell: FakeOpenShell, sandbox_home: Path, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS

    create(host_repository, name=SANDBOX)

    operations = fake_openshell.operations()
    assert operations.index("wait-vm") < operations.index("ssh-config")
    assert git(
        "rev-parse", "HEAD", cwd=sandbox_repository_for(sandbox_home, host_repository)
    ) == git("rev-parse", "HEAD", cwd=host_repository)
    paths = sandbox_host_paths(os.environ, SANDBOX)
    assert paths.ssh_config.read_text().startswith(f"Host openshell-{SANDBOX}.default")
    assert repositories.linked(paths) == [(host_repository / ".git").resolve()]


def test_a_failed_link_keeps_the_sandbox_links_the_others_and_does_not_enter(
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    host_repository: Path,
    tmp_path: Path,
    replaced: list[list[str]],
) -> None:
    fake_openshell.providers |= OURS
    other = tmp_path / "other" / "energy-workbench-server"
    git("clone", "-q", str(host_repository), str(other))
    git("config", "user.name", "Will", cwd=other)
    git("config", "user.email", "will@example.org", cwd=other)
    git("remote", "add", SANDBOX, "https://example.org/ewb.git", cwd=other)

    with pytest.raises(
        ZepDevError,
        match=f"not linked: {other}. Link a repository with: zep-dev sandbox link",
    ):
        create(other, host_repository, name=SANDBOX, enter=True)

    assert SANDBOX in fake_openshell.sandboxes
    assert sandbox_repository_for(sandbox_home, host_repository).is_dir()
    assert replaced == []


def test_create_with_enter_opens_a_shell_in_the_linked_sandbox_repository(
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

    assert stale.read_text() == ""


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
def linked(
    fake_openshell: FakeOpenShell, sandbox_home: Path, host_repository: Path
) -> Path:
    """Sandbox hcs-auth, with the host repository linked."""
    fake_openshell.providers |= OURS
    create(host_repository, name=SANDBOX)
    return host_repository


def test_destroy_fetches_branches_without_removing_individual_sandbox_repositories(
    fake_openshell: FakeOpenShell, sandbox_home: Path, linked: Path
) -> None:
    tree = sandbox_repository_for(sandbox_home, linked)
    (tree / "auth.py").write_text("changed")
    head = commit_all(tree, "Agent work")

    lifecycle.destroy(SANDBOX, discard=False, progress=ignore)

    assert refs(linked)[f"refs/remotes/{SANDBOX}/will-auth"] == head
    assert tree.exists()  # FakeOpenShell only records deletion of the Sandbox.
    assert fake_openshell.sandboxes == {}
    assert not sandbox_host_paths(os.environ, SANDBOX).directory.exists()
    assert git("remote", cwd=linked).splitlines() == [SANDBOX, "origin"]


def test_a_failed_fetch_stops_destroy(
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    linked: Path,
    fail_fetches: Callable[[], None],
) -> None:
    fail_fetches()

    with pytest.raises(ZepDevError, match=f"git fetch {SANDBOX} failed"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)

    assert SANDBOX in fake_openshell.sandboxes
    assert sandbox_repository_for(sandbox_home, linked).is_dir()


def test_destroy_of_a_stopped_sandbox_with_linked_repositories_points_to_discard(
    fake_openshell: FakeOpenShell, linked: Path
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")

    with pytest.raises(ZepDevError, match="is Stopped, not Ready; .* --discard"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)

    assert SANDBOX in fake_openshell.sandboxes


def test_destroy_discard_deletes_without_fetching(
    fake_openshell: FakeOpenShell, linked: Path
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")
    before = refs(linked)

    lifecycle.destroy(SANDBOX, discard=True, progress=ignore)

    assert fake_openshell.sandboxes == {}
    assert refs(linked) == before


def test_missing_host_repository_stops_destroy(
    fake_openshell: FakeOpenShell, linked: Path
) -> None:
    common_dir = linked / ".git"
    linked.rename(linked.with_name("moved"))
    messages: list[str] = []
    with pytest.raises(ZepDevError, match="checks before removal failed"):
        lifecycle.destroy(SANDBOX, discard=False, progress=messages.append)
    assert "no longer exists" in messages[0]
    assert SANDBOX in fake_openshell.sandboxes
    lifecycle.unlink(SANDBOX, [common_dir], ignore, discard=True)
    assert repositories.linked(sandbox_host_paths(os.environ, SANDBOX)) == []


def test_destroy_requires_explicit_discard_when_links_are_unknown(
    fake_openshell: FakeOpenShell, linked: Path
) -> None:
    sandbox_host_paths(os.environ, SANDBOX).repositories.unlink()
    fake_openshell.report_output = SandboxReport(
        fake_openshell.created[SANDBOX].spec.environment(), VmReady(), []
    )
    assert "unknown (missing repositories file)" in lifecycle.describe(SANDBOX)
    with pytest.raises(ZepDevError, match="Cannot read linked repositories"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)
    assert SANDBOX in fake_openshell.sandboxes
    lifecycle.destroy(SANDBOX, discard=True, progress=ignore)
    assert SANDBOX not in fake_openshell.sandboxes


@pytest.fixture
def other(linked: Path) -> Path:
    other = init_repository(linked.parent / "other")
    git("config", "user.name", "Test", cwd=other)
    git("config", "user.email", "test@example.org", cwd=other)
    commit_all(other, "Initial")
    lifecycle.link(SANDBOX, [other], ignore)
    return other


@pytest.mark.parametrize("command", ["unlink", "destroy"])
@pytest.mark.parametrize("unfinished", [1, 2], ids=["second-only", "both"])
def test_all_selected_repositories_are_checked_before_any_fetch(
    command: str,
    unfinished: int,
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    linked: Path,
    other: Path,
) -> None:
    first = sandbox_repository_for(sandbox_home, linked)
    second = sandbox_repository_for(sandbox_home, other)
    commit_all(first, "New commit")
    before = refs(linked)
    (second / "unfinished").touch()
    if unfinished == 2:
        (first / "unfinished").touch()
    messages: list[str] = []
    with pytest.raises(ZepDevError, match="No Sandbox repositories removed"):
        if command == "unlink":
            lifecycle.unlink(SANDBOX, [linked, other], messages.append)
        else:
            lifecycle.destroy(SANDBOX, discard=False, progress=messages.append)
    assert len(messages) == unfinished
    assert all("uncommitted changes" in message for message in messages)
    assert refs(linked) == before
    assert first.exists() and second.exists()
    assert SANDBOX in fake_openshell.sandboxes
    assert len(repositories.linked(sandbox_host_paths(os.environ, SANDBOX))) == 2


def test_unlink_discard_requires_links_and_removes_only_the_selection(
    linked: Path, other: Path, sandbox_home: Path
) -> None:
    tree = sandbox_repository_for(sandbox_home, linked)
    (tree / "unfinished").touch()
    before = refs(linked)
    unlinked = init_repository(linked.parent / "unlinked")
    with pytest.raises(ZepDevError, match="cannot unlink"):
        lifecycle.unlink(SANDBOX, [linked, unlinked], ignore, discard=True)
    assert tree.exists()
    lifecycle.unlink(SANDBOX, [linked], ignore, discard=True)
    assert refs(linked) == before
    assert not tree.exists()
    assert sandbox_repository_for(sandbox_home, other).exists()
    assert repositories.linked(sandbox_host_paths(os.environ, SANDBOX)) == [
        other / ".git"
    ]


def test_shell_explains_how_to_start_a_stopped_sandbox(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")

    with pytest.raises(
        ZepDevError,
        match=f"is Stopped, not Ready; .* -g zep-dev sandbox start {SANDBOX}$",
    ):
        lifecycle.shell(SANDBOX)


def test_link_refuses_a_sandbox_that_is_not_ready(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")

    with pytest.raises(ZepDevError, match="is Stopped, not Ready"):
        lifecycle.link(SANDBOX, [host_repository], ignore)


def test_a_host_repository_can_be_linked_again_after_unlink(
    fake_openshell: FakeOpenShell, sandbox_home: Path, linked: Path
) -> None:
    lifecycle.unlink(SANDBOX, [linked], ignore)
    assert not sandbox_repository_for(sandbox_home, linked).exists()

    lifecycle.link(SANDBOX, [linked], ignore)

    assert sandbox_repository_for(sandbox_home, linked).is_dir()


def test_describe_shows_both_repository_paths_for_each_link(
    fake_openshell: FakeOpenShell, linked: Path
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")

    assert lifecycle.describe(SANDBOX).splitlines()[2] == (
        "Linked:     /home/dev/git/hosting-capacity-service"
        f" from {(linked / '.git').resolve()}"
    )


@pytest.mark.parametrize(
    ("inside", "start"),
    [(True, "/home/dev/git/hosting-capacity-service"), (False, "/home/dev")],
    ids=["linked-repository", "elsewhere"],
)
def test_shell_starts_in_the_linked_sandbox_repository_or_home(
    fake_openshell: FakeOpenShell,
    linked: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replaced: list[list[str]],
    inside: bool,
    start: str,
) -> None:
    (linked / "src").mkdir()
    monkeypatch.chdir(linked / "src" if inside else tmp_path)

    with pytest.raises(SystemExit):
        lifecycle.shell(SANDBOX)

    [arguments] = replaced
    assert arguments[:3] == ["/fake/openshell/bin/openshell", "-g", "zep-dev"]
    assert arguments[-1] == start


@pytest.mark.parametrize("command", ["unlink", "destroy"])
def test_a_later_fetch_failure_preserves_all_sandbox_repositories_and_links(
    command: str,
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    linked: Path,
    other: Path,
) -> None:
    first = sandbox_repository_for(sandbox_home, linked)
    second = sandbox_repository_for(sandbox_home, other)
    head = commit_all(first, "New work")
    # Both repositories pass the checks but Git refuses the second fetch.
    git("config", "protocol.file.allow", "never", cwd=other)
    with pytest.raises(ZepDevError, match="git fetch hcs-auth failed"):
        if command == "unlink":
            lifecycle.unlink(SANDBOX, [linked, other], ignore)
        else:
            lifecycle.destroy(SANDBOX, discard=False, progress=ignore)
    assert refs(linked)[f"refs/remotes/{SANDBOX}/will-auth"] == head
    assert first.exists() and second.exists()
    assert SANDBOX in fake_openshell.sandboxes
    assert repositories.linked(sandbox_host_paths(os.environ, SANDBOX)) == [
        linked / ".git",
        other / ".git",
    ]
    git("config", "--unset", "protocol.file.allow", cwd=other)
    lifecycle.unlink(SANDBOX, [linked, other], ignore)
    assert not first.exists() and not second.exists()
    assert repositories.linked(sandbox_host_paths(os.environ, SANDBOX)) == []


def test_unavailable_podman_is_not_a_ready_vm_with_no_nodes(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS
    create()
    env = fake_openshell.created[HCS].spec.environment()
    fake_openshell.report_output = SandboxReport(env, VmReady(), None)
    assert lifecycle.describe(HCS).splitlines()[-2:] == [
        "VM:         Podman unavailable",
        "Kind nodes: unknown",
    ]
    fake_openshell.report_output = SandboxReport(env, VmReady(), [])
    assert lifecycle.describe(HCS).splitlines()[-2:] == [
        "VM:         ready",
        "Kind nodes: -",
    ]
