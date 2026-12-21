from pathlib import Path

import pytest
from click.testing import CliRunner

from tests.support.openshell import FakeOpenShell
from zep_dev.agent_sandboxes import lifecycle
from zep_dev.agent_sandboxes.cli import sandbox
from zep_dev.agent_sandboxes.openshell import OpenShellSandbox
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
            "create",
            "hcs",
            "--clone",
            "/a",
            "--clone",
            "--bind",
            "--bind",
            "/b",
            "--worktree",
            "../c",
            "--worktree",
            "--mount",
            "~/a",
            "--enter",
            "--vm-memory",
            "12Gi",
        ],
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        {
            "name": "hcs",
            "paths": (Path("/a"), Path(".")),
            "bind_paths": (Path("."), Path("/b")),
            "worktree_paths": (Path("../c"), Path(".")),
            "mounts": ("~/a",),
            "vm_memory": VmMemory(gib=12),
            "image": "localhost/zep-dev-sandbox:3",
            "enter": True,
        }
    ]


@pytest.mark.parametrize(
    ("arguments", "paths"),
    [
        (["create", "hcs", "--clone"], (Path("."),)),
        (
            ["create", "hcs", "--clone", "--clone", "../ewb"],
            (Path("."), Path("../ewb")),
        ),
        (["create", "hcs"], ()),
    ],
    ids=["bare", "bare-then-path", "none"],
)
def test_a_bare_clone_means_the_current_repository(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], paths: tuple[Path, ...]
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        lifecycle, "create", lambda name, paths, **options: calls.append(paths)
    )

    result = CliRunner().invoke(sandbox, arguments)

    assert result.exit_code == 0, result.output
    assert calls == [paths]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["create", "Bad_Name"], "must be 1 to 19 lowercase letters"),
        (["create", "hcs", "--vm-memory", "8G"], "must be whole GiB"),
        (["create", "hcs", "--link"], "No such option"),
        (["link", "hcs"], "No such command"),
        (["unlink", "hcs"], "No such command"),
        (["describe", "-a"], "No such option"),
        (["endpoints", "allow", "foo.example:abc"], "must be HOST or HOST:PORT"),
        (["endpoints", "allow"], "Missing argument"),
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


@pytest.mark.parametrize(
    ("arguments", "stdout"),
    [
        (["list"], "hcs\n"),
        (["ssh-config", "hcs"], "Host openshell-hcs.default\n    User sandbox\n"),
    ],
    ids=["list", "ssh-config"],
)
def test_gateway_startup_is_reported_on_stderr_so_stdout_stays_parseable(
    fake_openshell: FakeOpenShell, arguments: list[str], stdout: str
) -> None:
    fake_openshell.sandboxes["hcs"] = OpenShellSandbox(name="hcs", phase="Ready")
    fake_openshell.gateway_messages = ("Starting the OpenShell gateway zep-dev",)

    result = CliRunner().invoke(sandbox, arguments)

    assert result.exit_code == 0, result.output
    assert result.stdout == stdout
    assert result.stderr == "Starting the OpenShell gateway zep-dev\n"


def test_endpoints_list_prints_one_per_line_and_nothing_when_empty(
    fake_openshell: FakeOpenShell,
) -> None:
    assert CliRunner().invoke(sandbox, ["endpoints", "list"]).stdout == ""

    allowed = CliRunner().invoke(
        sandbox, ["endpoints", "allow", "foo.example", "bar.example:8443"]
    )
    result = CliRunner().invoke(sandbox, ["endpoints", "list"])

    assert allowed.exit_code == 0, allowed.output
    assert allowed.stdout == ""
    assert result.stdout == "bar.example:8443\nfoo.example:443\n"
