import os
import socket
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.support.clock import FakeClock
from tests.support.execution import FakeExecute, FakeExecuteFactory, option_value
from tests.support.replace import replace
from zep_dev.agent_sandboxes import openshell, openshell_gateway
from zep_dev.agent_sandboxes.openshell import Gateway, GatewayStatus
from zep_dev.agent_sandboxes.openshell_gateway import gateway_environment, gateway_paths
from zep_dev.agent_sandboxes.providers import GITHUB, NEXUS
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure import tool_installation


def test_gateway_paths_follow_home_and_xdg() -> None:
    paths = gateway_paths(
        {"HOME": "/home/u", "XDG_STATE_HOME": "/s", "XDG_CONFIG_HOME": "/c"}
    )
    assert paths.bin_dir == Path("/home/u/.local/share/zep-dev/openshell/0.1.12/bin")
    assert paths.state_dir == Path("/s/zep-dev/openshell")
    assert paths.registration_dir == Path("/c/openshell/gateways/zep-dev")
    assert gateway_paths({"HOME": "/home/u"}).state_dir == Path(
        "/home/u/.local/state/zep-dev/openshell"
    )


def test_home_too_long_for_the_driver_socket_is_refused() -> None:
    gateway_paths({"HOME": "/" + "h" * 35})
    with pytest.raises(ZepDevError, match="longer than the 107 bytes a Unix socket"):
        gateway_paths({"HOME": "/" + "h" * 36})


def test_gateway_environment_keeps_the_callers_openshell_settings_out() -> None:
    paths = gateway_paths({"HOME": "/home/u"})
    environment = gateway_environment(
        paths,
        {
            "HOME": "/home/u",
            "CONTAINER_HOST": "unix:///run/podman.sock",
            "PATH": "/home/u/bin:/usr/bin",
            "OPENSHELL_GATEWAY": "spike",
            "XDG_CONFIG_HOME": "/spike/config",
        },
    )
    assert environment["PATH"] == "/usr/bin:/bin"
    assert environment["CONTAINER_HOST"] == "unix:///run/podman.sock"
    assert environment["XDG_CONFIG_HOME"] == str(paths.state_dir / "config")
    assert "OPENSHELL_GATEWAY" not in environment


@dataclass
class FakeProcess:
    pid: int = 4242
    returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode


@dataclass
class GatewayHost:
    """The host as ensure_running sees it: whether a gateway answers, and what it runs."""

    answering: bool = False
    version: str = openshell.VERSION
    refusal: str = ""
    profiles: set[str] = field(default_factory=set)
    process: FakeProcess = field(default_factory=FakeProcess)
    spawned: list[dict[str, object]] = field(default_factory=list)
    imported: list[str] = field(default_factory=list)
    commands: FakeExecute = field(default_factory=FakeExecute)

    def answers(self) -> bool:
        return self.answering

    def spawn(self, args: list[str], **kwargs: object) -> FakeProcess:
        self.spawned.append({"args": args, **kwargs})
        self.answering = self.process.returncode is None
        return self.process

    def status(self, gateway: Gateway) -> GatewayStatus:
        if self.refusal:
            raise ZepDevError(self.refusal.strip())
        return GatewayStatus(version=self.version)

    def profile_ids(self, gateway: Gateway) -> set[str]:
        return self.profiles

    def import_profile(self, gateway: Gateway, path: Path) -> None:
        self.imported.append(path.read_text())


@pytest.fixture
def host(
    monkeypatch: pytest.MonkeyPatch, fake_execute: FakeExecuteFactory
) -> GatewayHost:
    host = GatewayHost(commands=fake_execute(openshell))
    replace(monkeypatch, tool_installation.install_tools)(
        lambda tools, bin_dir, record_dir, progress=tool_installation.no_progress: None
    )
    monkeypatch.setattr(openshell_gateway, "spawn", host.spawn)
    monkeypatch.setattr(openshell_gateway, "time", FakeClock())
    replace(monkeypatch, openshell_gateway.answers)(host.answers)
    replace(monkeypatch, openshell.status)(host.status)
    replace(monkeypatch, openshell.profile_ids)(host.profile_ids)
    replace(monkeypatch, openshell.import_profile)(host.import_profile)
    return host


def ignore(message: str) -> None:
    pass


def generate_certs(args: tuple[str, ...], kwargs: dict[str, object]) -> None:
    tls = Path(option_value(args, "--output-dir"))
    (tls / "client").mkdir(parents=True)
    for name in ("ca.crt", "client/tls.crt", "client/tls.key"):
        (tls / name).write_text(name)


def test_stopped_gateway_is_configured_registered_and_started_detached_quietly(
    host: GatewayHost,
) -> None:
    paths = gateway_paths(os.environ)
    host.commands.on(
        str(paths.bin_dir / "openshell-gateway"), "generate-certs", hook=generate_certs
    ).on(
        str(paths.bin_dir / "openshell"),
        "gateway",
        "add",
        "https://127.0.0.1:17680",
        "--local",
        "--name",
        "zep-dev",
    )

    gateway = openshell_gateway.ensure_running(ignore)

    [certs] = host.commands.calls_for(str(paths.bin_dir / "openshell-gateway"))
    environment = certs.kwargs["env"]
    assert isinstance(environment, dict)
    assert environment["XDG_CONFIG_HOME"] == str(paths.state_dir / "config")
    assert all(call.kwargs["capture_stdout"] for call in host.commands.calls)
    assert gateway == Gateway("zep-dev", paths.bin_dir)
    [spawned] = host.spawned
    assert spawned["start_new_session"] is True
    assert spawned["stdin"] == subprocess.DEVNULL
    config = tomllib.loads(paths.config.read_text())
    assert config["openshell"]["drivers"]["podman"]["enable_bind_mounts"] is True
    assert (paths.registration_dir / "mtls/tls.key").read_text() == "client/tls.key"
    assert (paths.registration_dir / "mtls").stat().st_mode & 0o777 == 0o700
    assert (paths.registration_dir / "mtls/tls.key").stat().st_mode & 0o777 == 0o600
    assert paths.pid_file.read_text() == "4242\n"


def test_running_gateway_is_used_without_starting_or_registering(
    host: GatewayHost,
) -> None:
    host.answering = True

    openshell_gateway.ensure_running(ignore)

    assert host.spawned == []
    assert host.commands.calls == []
    assert host.imported == []


def test_first_start_reports_registration_and_the_background_gateway_with_its_log(
    host: GatewayHost,
) -> None:
    paths = gateway_paths(os.environ)
    host.commands.on(
        str(paths.bin_dir / "openshell-gateway"), "generate-certs", hook=generate_certs
    ).on(str(paths.bin_dir / "openshell"), "gateway", "add")
    messages: list[str] = []

    openshell_gateway.ensure_running(messages.append)

    assert messages == [
        "Registering the OpenShell gateway zep-dev with the OpenShell CLI,"
        " which makes it the active gateway",
        "Starting the OpenShell gateway zep-dev on https://127.0.0.1:17680;"
        f" it keeps running in the background, log: {paths.log}",
    ]


def test_running_gateway_reports_nothing(host: GatewayHost) -> None:
    host.answering = True
    messages: list[str] = []

    openshell_gateway.ensure_running(messages.append)

    assert messages == []


def test_each_openshell_download_is_reported(
    host: GatewayHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    def install_tools(
        tools: object,
        bin_dir: Path,
        record_dir: Path,
        progress: tool_installation.Progress = tool_installation.no_progress,
    ) -> None:
        for label in ("openshell", "openshell-gateway"):
            with progress(label, 100) as update:
                update(100)

    # Over the host fixture's replacement, which replace() would resolve to this module.
    monkeypatch.setattr(tool_installation, "install_tools", install_tools)
    host.answering = True
    messages: list[str] = []

    openshell_gateway.ensure_running(messages.append)

    assert messages == [
        f"Downloading openshell {openshell.VERSION}",
        f"Downloading openshell-gateway {openshell.VERSION}",
    ]


def test_restarted_gateway_keeps_its_certificates_and_registration(
    host: GatewayHost,
) -> None:
    paths = gateway_paths(os.environ)
    (paths.tls_dir).mkdir(parents=True)
    (paths.tls_dir / "ca.crt").write_text("ca")
    paths.registration_dir.mkdir(parents=True)
    (paths.registration_dir / "metadata.json").write_text("{}")

    openshell_gateway.ensure_running(ignore)

    assert host.commands.calls == []
    assert len(host.spawned) == 1


@pytest.mark.parametrize(
    ("command", "reported"),
    [(b"/opt/bin/openshell-gateway\0--port", "777"), (b"/usr/bin/sleep", "unknown")],
    ids=["running", "stale-pid"],
)
def test_gateway_of_another_version_is_refused_with_its_pid(
    host: GatewayHost,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: bytes,
    reported: str,
) -> None:
    host.answering = True
    host.version = "0.1.11"
    paths = gateway_paths(os.environ)
    paths.state_dir.mkdir(parents=True)
    paths.pid_file.write_text("777\n")
    (tmp_path / "proc/777").mkdir(parents=True)
    (tmp_path / "proc/777/cmdline").write_bytes(command)
    monkeypatch.setattr(openshell_gateway, "PROC", tmp_path / "proc")

    with pytest.raises(
        ZepDevError, match=rf"0\.1\.11 is running .* \(pid {reported}\)"
    ):
        openshell_gateway.ensure_running(ignore)


def test_gateway_this_home_cannot_talk_to_is_reported_as_probably_another_homes(
    host: GatewayHost,
) -> None:
    host.answering = True
    host.refusal = "invalid peer certificate: BadSignature\n"

    with pytest.raises(
        ZepDevError,
        match=r"(?s)started from another HOME holds port 17680.*BadSignature$",
    ):
        openshell_gateway.ensure_running(ignore)


def test_provider_profiles_are_imported_only_when_absent(host: GatewayHost) -> None:
    host.answering = True
    host.profiles.add(GITHUB.profile()[0])

    gateway = openshell_gateway.ensure_running(ignore)
    assert host.imported == []
    openshell_gateway.ensure_profiles(gateway, [GITHUB, NEXUS])

    assert host.imported == [NEXUS.profile()[1]]


def test_gateway_that_exits_on_start_is_reported_with_its_log(
    host: GatewayHost,
) -> None:
    paths = gateway_paths(os.environ)
    paths.tls_dir.mkdir(parents=True)
    (paths.tls_dir / "ca.crt").write_text("ca")
    paths.registration_dir.mkdir(parents=True)
    (paths.registration_dir / "metadata.json").write_text("{}")
    host.process.returncode = 1

    with pytest.raises(ZepDevError, match=f"see {paths.log}"):
        openshell_gateway.ensure_running(ignore)


def test_a_gateway_probe_timeout_is_not_permission_to_start_another_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def timeout(*args: object, **kwargs: object) -> None:
        raise TimeoutError("timed out")

    monkeypatch.setattr(socket, "create_connection", timeout)
    with pytest.raises(ZepDevError, match="Cannot check the OpenShell gateway"):
        openshell_gateway.answers()
