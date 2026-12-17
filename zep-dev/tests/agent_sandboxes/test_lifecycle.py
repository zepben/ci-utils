import io
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.openshell import IMAGE, FakeOpenShell
from zep_dev.agent_sandboxes import lifecycle
from zep_dev.agent_sandboxes.openshell import OpenShellSandbox, SandboxReport
from zep_dev.agent_sandboxes.providers import GITHUB, NEXUS
from zep_dev.agent_sandboxes.spec import (
    SandboxName,
    VmFailed,
    VmMemory,
    VmReady,
    VmStarting,
    sandbox_name,
)
from zep_dev.errors import ZepDevError

HCS = sandbox_name("hcs")
GITHUB_PROVIDER = GITHUB.profile()[0]
NEXUS_PROVIDER = NEXUS.profile()[0]
OURS = {GITHUB_PROVIDER, NEXUS_PROVIDER}


def create(
    checkout: Path,
    github_token_file: Path | None = None,
    nexus_credentials_file: Path | None = None,
    progress: lifecycle.Progress = lambda message: None,
) -> None:
    lifecycle.create(
        HCS,
        [checkout],
        vm_memory=VmMemory(gib=8),
        image="localhost/zep-dev-sandbox:1",
        credential_files={GITHUB: github_token_file, NEXUS: nexus_credentials_file},
        progress=progress,
    )


def test_create_runs_its_steps_in_order(
    fake_openshell: FakeOpenShell, checkout: Path
) -> None:
    fake_openshell.providers |= OURS

    create(checkout)

    assert fake_openshell.operations() == [
        "gateway",
        "find",
        "create",
        "wait-ready",
        "wait-vm",
    ]


def test_create_reports_each_step(
    fake_openshell: FakeOpenShell, checkout: Path, tmp_path: Path
) -> None:
    fake_openshell.providers.add(GITHUB_PROVIDER)
    nexus = tmp_path / "nexus"
    nexus.write_text("will:secret\n")
    messages: list[str] = []

    create(checkout, nexus_credentials_file=nexus, progress=messages.append)

    assert messages == [
        "Creating Sandbox hcs",
        f"  creating the Nexus OpenShell provider {NEXUS_PROVIDER}",
        "  creating the OpenShell sandbox",
        "  waiting for the Sandbox to be ready",
        "  waiting for the VM",
        "Sandbox hcs ready",
    ]


def test_create_pins_the_sandbox_to_the_image_its_ref_names_now(
    fake_openshell: FakeOpenShell, checkout: Path
) -> None:
    fake_openshell.providers |= OURS

    create(checkout)

    assert fake_openshell.created[HCS].spec.image == IMAGE


def test_create_refuses_an_existing_sandbox_before_changing_anything(
    fake_openshell: FakeOpenShell, checkout: Path
) -> None:
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Ready")

    with pytest.raises(ZepDevError, match="destroy it first"):
        create(checkout)

    assert fake_openshell.operations() == ["gateway", "find"]


@pytest.mark.parametrize(
    ("present", "option"),
    [
        (NEXUS_PROVIDER, "--github-token-file"),
        (GITHUB_PROVIDER, "--nexus-credentials-file"),
    ],
)
def test_missing_provider_without_its_credential_file_is_refused_before_any_change(
    fake_openshell: FakeOpenShell, checkout: Path, present: str, option: str
) -> None:
    fake_openshell.providers.add(present)

    with pytest.raises(ZepDevError, match=option):
        create(checkout)

    assert fake_openshell.operations() == ["gateway", "find"]


def test_missing_providers_are_created_from_their_credential_files_before_the_sandbox(
    fake_openshell: FakeOpenShell, checkout: Path, tmp_path: Path
) -> None:
    token, nexus = tmp_path / "token", tmp_path / "nexus"
    token.write_text("ghp_secret\n")
    nexus.write_text("will:secret\n")

    create(checkout, token, nexus)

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
    fake_openshell: FakeOpenShell, checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("ghp_stdin\n"))

    with pytest.raises(ZepDevError, match="can read standard input"):
        create(checkout, Path("-"), Path("-"))

    assert fake_openshell.operations() == ["gateway", "find"]


def test_credential_files_are_not_read_when_the_providers_exist(
    fake_openshell: FakeOpenShell, checkout: Path, tmp_path: Path
) -> None:
    fake_openshell.providers |= OURS

    create(checkout, tmp_path / "never-written", tmp_path / "never-written-either")

    assert fake_openshell.credentials == {}


def test_create_attaches_the_current_zep_dev_providers_and_the_developers_own(
    fake_openshell: FakeOpenShell, checkout: Path
) -> None:
    fake_openshell.providers |= OURS | {"zep-dev-github-00000000", "litellm"}

    create(checkout)

    assert fake_openshell.created[HCS].providers == (
        GITHUB_PROVIDER,
        NEXUS_PROVIDER,
        "litellm",
    )


def test_create_applies_the_sandbox_policy_and_records_the_resolved_checkout(
    fake_openshell: FakeOpenShell, checkout: Path, isolated_home: Path
) -> None:
    fake_openshell.providers |= OURS
    link = isolated_home / "hcs-link"
    link.symlink_to(checkout)

    create(link)

    created = fake_openshell.created[HCS]
    assert created.spec.checkouts == (checkout,)
    assert "/var/lib/zep-dev/vm-memory" in created.policy
    assert f"- {checkout}\n" in created.policy


def test_vm_failure_is_reported_with_the_vm_log(
    fake_openshell: FakeOpenShell, checkout: Path
) -> None:
    fake_openshell.providers |= OURS
    fake_openshell.vm_status = VmFailed("podman machine init")

    with pytest.raises(ZepDevError, match=r"podman machine init failed; see .*vm\.log"):
        create(checkout)


def test_vm_not_ready_in_time_is_reported(
    fake_openshell: FakeOpenShell, checkout: Path
) -> None:
    fake_openshell.providers |= OURS
    fake_openshell.vm_status = VmStarting()

    with pytest.raises(ZepDevError, match="not ready after 10 minutes"):
        create(checkout)


def test_describe_shows_the_spec_the_vm_and_kind_nodes(
    fake_openshell: FakeOpenShell,
) -> None:
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Ready")
    fake_openshell.report_output = SandboxReport(
        environment={
            "ZEP_DEV_CHECKOUTS": "/home/u/git/hcs:/home/u/git/ewb",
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
        "Checkouts:  /home/u/git/hcs, /home/u/git/ewb",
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
    ]
    assert "report" not in fake_openshell.operations()


@pytest.mark.parametrize(
    "command",
    [
        lifecycle.describe,
        lifecycle.destroy,
        lambda name: lifecycle.denials(name, follow=False),
    ],
    ids=["describe", "destroy", "denials"],
)
def test_commands_on_a_missing_sandbox_are_refused(
    fake_openshell: FakeOpenShell, command: Callable[[SandboxName], object]
) -> None:
    with pytest.raises(ZepDevError, match="No Sandbox hcs"):
        command(HCS)


def test_destroy_deletes_without_confirmation(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Ready")

    lifecycle.destroy(HCS)

    assert fake_openshell.sandboxes == {}


def test_shell_replaces_zep_dev_with_a_shell_in_the_current_directory(
    fake_openshell: FakeOpenShell,
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_openshell.sandboxes[HCS] = OpenShellSandbox(name=HCS, phase="Ready")
    monkeypatch.chdir(checkout)
    replaced: list[list[str]] = []

    def replace_process(path: str, arguments: list[str]) -> None:
        replaced.append(arguments)
        raise SystemExit(0)

    monkeypatch.setattr(lifecycle, "replace_process", replace_process)

    with pytest.raises(SystemExit):
        lifecycle.shell(HCS)

    [arguments] = replaced
    assert arguments[:3] == ["/fake/openshell/bin/openshell", "-g", "zep-dev"]
    assert arguments[-1] == str(checkout)
