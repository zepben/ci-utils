from pathlib import Path

import pytest
from click.testing import CliRunner

from tests.support.openshell import FakeOpenShell
from zep_dev.agent_sandboxes import lifecycle
from zep_dev.agent_sandboxes.cli import sandbox
from zep_dev.agent_sandboxes.openshell import OpenShellSandbox
from zep_dev.agent_sandboxes.providers import GITHUB, NEXUS
from zep_dev.agent_sandboxes.spec import VmMemory


def test_sandbox_list_prints_only_sorted_names(fake_openshell: FakeOpenShell) -> None:
    for name in ("hcs", "ewb"):
        fake_openshell.sandboxes[name] = OpenShellSandbox(name=name, phase="Ready")

    result = CliRunner().invoke(sandbox, ["list"])

    assert result.exit_code == 0, result.output
    assert result.output == "ewb\nhcs\n"
    assert ("gateway", "zep-dev") in fake_openshell.events


def test_create_passes_parsed_options(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        lifecycle,
        "create",
        lambda name, paths, progress, **options: calls.append(
            {"name": name, "paths": paths, **options}
        ),
    )

    result = CliRunner().invoke(
        sandbox,
        [
            *("create", "hcs", "--link", "/a", "--link", "--enter"),
            *("--vm-memory", "12Gi", "--github-token-file", "-"),
            *("--nexus-credentials-file", "/n"),
        ],
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        {
            "name": "hcs",
            "paths": (Path("/a"), Path(".")),
            "vm_memory": VmMemory(gib=12),
            "image": "localhost/zep-dev-sandbox:1",
            "credential_files": {GITHUB: Path("-"), NEXUS: Path("/n")},
            "enter": True,
        }
    ]


@pytest.mark.parametrize(
    ("arguments", "paths"),
    [
        (["create", "hcs", "--link"], (Path("."),)),
        (["create", "hcs", "--link", "--link", "../ewb"], (Path("."), Path("../ewb"))),
        (["create", "hcs"], ()),
    ],
    ids=["bare", "bare-then-path", "none"],
)
def test_a_bare_link_means_the_current_repository(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], paths: tuple[Path, ...]
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        lifecycle, "create", lambda name, paths, **options: calls.append(paths)
    )

    result = CliRunner().invoke(sandbox, arguments)

    assert result.exit_code == 0, result.output
    assert calls == [paths]


@pytest.mark.parametrize("command", ["link", "unlink"])
def test_link_and_unlink_default_to_the_current_repository(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        lifecycle, command, lambda name, paths, progress, **options: calls.append(paths)
    )

    result = CliRunner().invoke(sandbox, [command, "hcs"])

    assert result.exit_code == 0, result.output
    assert calls == [(Path("."),)]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["create", "Bad_Name"], "must be 1 to 19 lowercase letters"),
        (["create", "hcs", "--vm-memory", "8G"], "must be whole GiB"),
        (["describe", "-a"], "No such option"),
    ],
)
def test_invalid_arguments_are_refused_before_anything_runs(
    fake_openshell: FakeOpenShell, arguments: list[str], message: str
) -> None:
    result = CliRunner().invoke(sandbox, arguments)

    assert result.exit_code == 2
    assert message in result.output
    assert fake_openshell.events == []


def test_ssh_config_prints_only_the_host_block(fake_openshell: FakeOpenShell) -> None:
    fake_openshell.sandboxes["hcs"] = OpenShellSandbox(name="hcs", phase="Ready")

    result = CliRunner().invoke(sandbox, ["ssh-config", "hcs"])

    assert result.output == "Host openshell-hcs.default\n    User sandbox\n"


def test_unlink_discard_applies_to_the_requested_repositories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        lifecycle,
        "unlink",
        lambda name, paths, progress, discard: calls.append((paths, discard)),
    )
    result = CliRunner().invoke(sandbox, ["unlink", "hcs", "one", "two", "--discard"])
    assert result.exit_code == 0
    assert calls == [((Path("one"), Path("two")), True)]
