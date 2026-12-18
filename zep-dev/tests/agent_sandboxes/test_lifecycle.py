import io
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.git import git, refs
from tests.support.openshell import IMAGE, SANDBOX, FakeOpenShell, copy_of
from zep_dev.agent_sandboxes import lifecycle, repositories
from zep_dev.agent_sandboxes.openshell import OpenShellSandbox, SandboxReport
from zep_dev.agent_sandboxes.providers import GITHUB, NEXUS
from zep_dev.agent_sandboxes.spec import (
    SandboxName,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    sandbox_name,
    sandbox_paths,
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
    github_token_file: Path | None = None,
    nexus_credentials_file: Path | None = None,
    name: SandboxName = HCS,
    enter: bool = False,
    progress: lifecycle.Progress = ignore,
) -> None:
    lifecycle.create(
        name,
        link_paths,
        vm_memory=VmMemory(gib=8),
        image="localhost/zep-dev-sandbox:1",
        credential_files={GITHUB: github_token_file, NEXUS: nexus_credentials_file},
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
    fake_openshell: FakeOpenShell, tmp_path: Path
) -> None:
    fake_openshell.providers.add(GITHUB_PROVIDER)
    nexus = tmp_path / "nexus"
    nexus.write_text("will:secret\n")
    messages: list[str] = []

    create(nexus_credentials_file=nexus, progress=messages.append)

    assert messages == [
        "Creating Sandbox hcs",
        f"  creating the Nexus OpenShell provider {NEXUS_PROVIDER}",
        "  creating the OpenShell sandbox",
        "  waiting for the Sandbox to be ready",
        "  waiting for the VM",
        "Sandbox hcs ready",
    ]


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


@pytest.mark.parametrize(
    ("present", "option"),
    [
        (NEXUS_PROVIDER, "--github-token-file"),
        (GITHUB_PROVIDER, "--nexus-credentials-file"),
    ],
)
def test_missing_provider_without_its_credential_file_is_refused_before_any_change(
    fake_openshell: FakeOpenShell, present: str, option: str
) -> None:
    fake_openshell.providers.add(present)

    with pytest.raises(ZepDevError, match=option):
        create()

    assert fake_openshell.operations() == ["gateway", "find"]


def test_missing_providers_are_created_from_their_credential_files_before_the_sandbox(
    fake_openshell: FakeOpenShell, tmp_path: Path
) -> None:
    token, nexus = tmp_path / "token", tmp_path / "nexus"
    token.write_text("ghp_secret\n")
    nexus.write_text("will:secret\n")

    create(github_token_file=token, nexus_credentials_file=nexus)

    assert fake_openshell.credentials == {
        GITHUB_PROVIDER: {"GITHUB_TOKEN": "ghp_secret"},
        NEXUS_PROVIDER: {"NEXUS_USERNAME": "will", "NEXUS_PASSWORD": "secret"},
    }
    assert fake_openshell.operations()[2:5] == [
        "create-provider",
        "create-provider",
        "create",
    ]


def test_only_one_credential_file_can_come_from_stdin(
    fake_openshell: FakeOpenShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("ghp_stdin\n"))

    with pytest.raises(ZepDevError, match="can read standard input"):
        create(github_token_file=Path("-"), nexus_credentials_file=Path("-"))

    assert fake_openshell.operations() == ["gateway", "find"]


def test_credential_files_are_not_read_when_the_providers_exist(
    fake_openshell: FakeOpenShell, tmp_path: Path
) -> None:
    fake_openshell.providers |= OURS

    create(
        github_token_file=tmp_path / "never-written",
        nexus_credentials_file=tmp_path / "never-written-either",
    )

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
    fake_openshell.vm_status = VmFailed("podman machine init")

    with pytest.raises(ZepDevError, match=r"podman machine init failed; see .*vm\.log"):
        create()


def test_vm_not_ready_in_time_is_reported(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.providers |= OURS
    fake_openshell.vm_status = VmStarting()

    with pytest.raises(ZepDevError, match="not ready after 10 minutes"):
        create()


def test_describe_shows_the_spec_the_vm_and_kind_nodes(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Ready")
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
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Ready")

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


def test_create_refuses_two_links_with_one_sandbox_name(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS

    with pytest.raises(ZepDevError, match="the Sandbox name hosting-capacity-service"):
        create(host_repository, host_repository / ".", name=SANDBOX)

    assert "create" not in fake_openshell.operations()


def test_create_links_each_repository_once_the_vm_is_ready(
    fake_openshell: FakeOpenShell, sandbox_home: Path, host_repository: Path
) -> None:
    fake_openshell.providers |= OURS

    create(host_repository, name=SANDBOX)

    operations = fake_openshell.operations()
    assert operations.index("wait-vm") < operations.index("ssh-config")
    assert git("rev-parse", "HEAD", cwd=copy_of(sandbox_home, host_repository)) == git(
        "rev-parse", "HEAD", cwd=host_repository
    )
    paths = sandbox_paths(os.environ, SANDBOX)
    assert paths.ssh_config.read_text().startswith(f"Host openshell-{SANDBOX}.default")
    assert repositories.listed(paths) == [(host_repository / ".git").resolve()]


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
        ZepDevError, match=f"failed for {other}; rerun: zep-dev sandbox link"
    ):
        create(other, host_repository, name=SANDBOX, enter=True)

    assert SANDBOX in fake_openshell.sandboxes
    assert copy_of(sandbox_home, host_repository).is_dir()
    assert replaced == []


def test_create_with_enter_opens_a_shell_in_the_current_repositorys_copy(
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

    [arguments] = replaced
    assert arguments[-1] == "/home/dev/git/hosting-capacity-service"


def test_create_removes_a_stale_operational_directory(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.providers |= OURS
    stale = sandbox_paths(os.environ, HCS).directory / "repositories"
    stale.parent.mkdir(parents=True)
    stale.write_text("/home/u/git/gone/.git\n")

    create()

    assert not stale.exists()


def test_create_refuses_a_symlinked_operational_directory(
    fake_openshell: FakeOpenShell, tmp_path: Path
) -> None:
    fake_openshell.providers |= OURS
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep").write_text("keep")
    directory = sandbox_paths(os.environ, HCS).directory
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


def test_destroy_fetches_and_unlinks_every_repository_before_deleting(
    fake_openshell: FakeOpenShell, sandbox_home: Path, linked: Path
) -> None:
    (copy_of(sandbox_home, linked) / "auth.py").write_text("token = 'agent'\n")

    lifecycle.destroy(SANDBOX, discard=False, progress=ignore)

    assert git("show", f"{SANDBOX}/zep-dev/uncommitted:auth.py", cwd=linked) == (
        "token = 'agent'"
    )
    assert fake_openshell.sandboxes == {}
    assert not sandbox_paths(os.environ, SANDBOX).directory.exists()
    assert git("remote", cwd=linked).splitlines() == [SANDBOX, "origin"]


def test_a_failed_unlink_stops_destroy(
    fake_openshell: FakeOpenShell,
    sandbox_home: Path,
    linked: Path,
    fail_fetches: Callable[[], None],
) -> None:
    fail_fetches()

    with pytest.raises(ZepDevError, match=f"git fetch {SANDBOX} failed"):
        lifecycle.destroy(SANDBOX, discard=False, progress=ignore)

    assert SANDBOX in fake_openshell.sandboxes
    assert copy_of(sandbox_home, linked).is_dir()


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


def test_destroy_skips_a_repository_that_no_longer_exists(
    fake_openshell: FakeOpenShell, sandbox_home: Path, linked: Path
) -> None:
    paths = sandbox_paths(os.environ, SANDBOX)
    gone = Path("/home/u/git/gone/.git")
    paths.repositories.write_text(paths.repositories.read_text() + f"{gone}\n")
    messages: list[str] = []

    lifecycle.destroy(SANDBOX, discard=False, progress=messages.append)

    assert f"  skipping {gone}: it no longer exists" in messages
    assert fake_openshell.sandboxes == {}


def test_link_refuses_a_sandbox_that_is_not_ready(
    fake_openshell: FakeOpenShell, host_repository: Path
) -> None:
    fake_openshell.sandboxes[SANDBOX] = OpenShellSandbox(name=SANDBOX, phase="Stopped")

    with pytest.raises(ZepDevError, match="is Stopped, not Ready"):
        lifecycle.link(SANDBOX, [host_repository], ignore)


def test_unlink_then_link_moves_a_repository_out_of_and_back_into_the_sandbox(
    fake_openshell: FakeOpenShell, sandbox_home: Path, linked: Path
) -> None:
    lifecycle.unlink(SANDBOX, [linked], ignore)
    assert not copy_of(sandbox_home, linked).exists()

    lifecycle.link(SANDBOX, [linked], ignore)

    assert copy_of(sandbox_home, linked).is_dir()


def test_describe_lists_each_linked_repository_with_its_copy(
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
def test_shell_starts_in_the_current_repositorys_copy_otherwise_in_home(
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
